//go:build linux

// Package appstore is the host side of `frostline app add`: it unpacks a caller's app into a private staging folder, checks the
// bundle, and files it in STATE/apps with its sidecar records. Every step is frostline_human's (unpack_source, check_build,
// check_signatures, add_app) and frostline_users' (extract_app_archive), kept to the same limits and the same words.
package appstore

import (
	"archive/tar"
	"archive/zip"
	"bufio"
	"bytes"
	"compress/bzip2"
	"compress/gzip"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"time"
	"unicode"

	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
	"frostline/ports"
)

// usage refuses an app the caller gave. advice says what to do to it, as no command does that ("": why says it all, and the verb names its help).
func usage(what, why, advice string) *ports.AppError {
	return &ports.AppError{Class: "usage", What: what, Why: why, Step: nextstep.Words(advice)}
}

// stageFailure is core_io's refusal of an archive that is not one the client makes.
func stageFailure() *ports.AppError {
	return &ports.AppError{Class: "stage", What: "could not stage app: invalid app input archive", Why: "The frostline command makes the archive: add the app with it."}
}

const (
	treeCap       = 50000 // frostline_users.INPUT_TREE_CAP
	treeDepth     = 32
	linkHops      = 40
	pathBytes     = 4096
	nameBytes     = 255
	headerBytes   = 1 << 20
	dirMode       = 0o755
	scratchPrefix = "add-"
)

// extractTree expands the tar a client made of one app folder into dst (frostline_users._extract_input_archive with links
// allowed): regular files, folders and links only, no sparse or global-header entry, every path inside the tree, at most
// size bytes and treeCap entries, and nothing but zero padding after the end. Names are checked as
// bundlePaths checks them.
func extractTree(r io.ReaderAt, size int64, dst string) error {
	section := io.NewSectionReader(r, 0, size)
	counter := &countingReader{r: section}
	archive := tar.NewReader(counter)
	paths := newBundlePaths(treeDepth)
	links := map[string]string{}
	var total, written int64
	count := 0
	for {
		head, err := archive.Next()
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			return fmt.Errorf("read the archive: %w", err)
		}
		count++
		total += head.Size
		parts := strings.Split(strings.TrimSuffix(head.Name, "/"), "/")
		link := head.Typeflag == tar.TypeSymlink
		dir := head.Typeflag == tar.TypeDir
		reg := head.Typeflag == tar.TypeReg
		if head.Typeflag == tar.TypeGNUSparse || head.Typeflag == tar.TypeXGlobalHeader || len(head.PAXRecords) > 0 && hasSparseRecord(head.PAXRecords) ||
			head.Size < 0 || count > treeCap || total > size || len(parts) > treeDepth || (!dir && !reg && !link) || ((link || dir) && head.Size != 0) {
			return errors.New("unsafe or excessive snapshot entry")
		}
		for _, p := range parts {
			if p == "" || p == "." || p == ".." {
				return errors.New("unsafe or excessive snapshot entry")
			}
		}
		if _, err := paths.add(strings.Join(parts, "/"), dir, head.Linkname, link); err != nil {
			return err
		}
		target := filepath.Join(append([]string{dst}, parts...)...)
		if err := os.MkdirAll(filepath.Dir(target), dirMode); err != nil {
			return fmt.Errorf("make folder: %w", err)
		}
		switch {
		case link:
			if head.Linkname == "" || filepath.IsAbs(head.Linkname) {
				return errors.New("invalid snapshot link")
			}
			key := strings.Join(parts, "/")
			if _, dup := links[key]; dup {
				return errors.New("duplicate snapshot link")
			}
			links[key] = head.Linkname
		case dir:
			if err := os.Mkdir(target, dirMode); err != nil && !errors.Is(err, os.ErrExist) {
				return fmt.Errorf("make folder: %w", err)
			}
		default:
			n, err := writeEntry(target, archive, head, size-written)
			if err != nil {
				return err
			}
			written += n
			if err := dateFile(target, head.ModTime); err != nil {
				return err
			}
		}
	}
	// The reader treats an invalid header as the end: require two zero blocks where the entries stopped, then only zeros.
	rest := io.NewSectionReader(r, counter.offsetAfterLast(), size-counter.offsetAfterLast())
	return finishArchive(rest, paths, links, dst)
}

// countTree is how many files, folders and links extractTree makes of the archive: every path it names and every folder those
// paths imply, each once. It reads the headers only, under extractTree's own caps on entries, depth and names.
func countTree(r io.ReaderAt, size int64) (int, error) {
	archive := tar.NewReader(io.NewSectionReader(r, 0, size))
	paths := newBundlePaths(treeDepth)
	for count := 1; ; count++ {
		head, err := archive.Next()
		if errors.Is(err, io.EOF) {
			return len(paths.prefixes), nil
		}
		if err != nil {
			return 0, fmt.Errorf("read the archive: %w", err)
		}
		if count > treeCap {
			return 0, errors.New("unsafe or excessive snapshot entry")
		}
		name := strings.TrimSuffix(head.Name, "/")
		if _, err := paths.add(name, head.Typeflag == tar.TypeDir, head.Linkname, head.Typeflag == tar.TypeSymlink); err != nil {
			return 0, err
		}
	}
}

func hasSparseRecord(records map[string]string) bool {
	for k := range records {
		if strings.HasPrefix(k, "GNU.sparse.") {
			return true
		}
	}
	return false
}

func writeEntry(target string, archive io.Reader, head *tar.Header, room int64) (int64, error) {
	mode := os.FileMode(0o600)
	if head.Mode&0o111 != 0 {
		mode = 0o700
	}
	out, err := os.OpenFile(target, os.O_WRONLY|os.O_CREATE|os.O_EXCL|syscallNoFollow, mode) //nolint:gosec // below a private staging folder
	if err != nil {
		return 0, fmt.Errorf("create %s: %w", filepath.Base(target), err)
	}
	n, copyErr := io.Copy(out, io.LimitReader(archive, room+1))
	if closeErr := out.Close(); copyErr != nil || closeErr != nil || n > room {
		return n, errors.Join(copyErr, closeErr, errOverrun(n > room))
	}
	return n, chmodFile(target, mode)
}

func errOverrun(over bool) error {
	if over {
		return errors.New("snapshot output exceeds archive size")
	}
	return nil
}

func finishArchive(rest *io.SectionReader, paths *bundlePaths, links map[string]string, dst string) error {
	zero := make([]byte, 1024)
	got := make([]byte, 1024)
	if _, err := io.ReadFull(rest, got); err != nil || !bytes.Equal(got, zero) {
		return errors.New("snapshot has no clean end-of-archive")
	}
	buf := make([]byte, 1<<20)
	for {
		n, err := rest.Read(buf)
		if len(bytes.Trim(buf[:n], "\x00")) > 0 {
			return errors.New("snapshot has data after end-of-archive")
		}
		if err != nil {
			break
		}
	}
	if err := paths.finish(); err != nil {
		return err
	}
	for path, target := range links {
		if err := os.Symlink(target, filepath.Join(dst, filepath.FromSlash(path))); err != nil {
			return fmt.Errorf("make link: %w", err)
		}
	}
	return nil
}

// countingReader reports how far the tar reader has consumed its input: the end of the last entry it returned, padded to
// a block, is where the end-of-archive marker must start.
type countingReader struct {
	r io.Reader
	n int64
}

func (c *countingReader) Read(p []byte) (int, error) {
	n, err := c.r.Read(p)
	c.n += int64(n)
	if err != nil {
		return n, err //nolint:wrapcheck // io.EOF must reach archive/tar as it is
	}
	return n, nil
}

// dateFile gives an unpacked file the date that its archive says: an app shows the date of its own files as the day it was built. An
// archive that says none (1970 in a tar, 1979 or 1980 in a zip), or one in the future, leaves the hour of the copy. Folders are not dated: a registry app's own date is
// the hour it was filed.
func dateFile(path string, date time.Time) error {
	if date.Year() <= 1980 || date.After(time.Now()) {
		return nil
	}
	if err := os.Chtimes(path, date, date); err != nil {
		return fmt.Errorf("set the date of %s: %w", filepath.Base(path), err)
	}
	return nil
}

// chmodFile sets exactly mode, whatever the umask made of it.
func chmodFile(path string, mode os.FileMode) error {
	if err := os.Chmod(path, mode); err != nil { //nolint:gosec // the umask must not decide it
		return fmt.Errorf("set the mode of %s: %w", filepath.Base(path), err)
	}
	return nil
}

// offsetAfterLast is the input offset the next header would be read from. archive/tar reads a header block at a time and
// skips an entry's data and padding when asked for the next one, so after io.EOF the count is the first end-of-archive block.
func (c *countingReader) offsetAfterLast() int64 { return max(0, c.n-1024) }

// unpackFile expands a caller's archive file (.zip, or a tar that may be gzip or bzip2 compressed) into work and returns
// the .app folder inside it (frostline_human.unpack_source for a file). space.shown is the name the caller gave it. Every
// entry is counted at its unpacked size against space before it is written, as stock reserved it.
func unpackFile(f io.ReaderAt, size int64, work string, space *room) (string, error) {
	shown := space.shown
	head := make([]byte, 4)
	if _, err := f.ReadAt(head, 0); err != nil && !errors.Is(err, io.EOF) {
		return "", usage("Cannot read "+shown, "", "")
	}
	switch {
	case bytes.HasPrefix(head, []byte("PK\x03\x04")) || strings.HasSuffix(strings.ToLower(shown), ".zip"):
		if err := unzip(f, size, work, space); err != nil {
			return "", err
		}
	default:
		if err := untar(io.NewSectionReader(f, 0, size), work, shown, space); err != nil {
			return "", err
		}
	}
	return findApp(work, shown)
}

// room is the unpacking budget of one add: what the box granted for its expanded size so far, and what the entries written so
// far need (and, for a device build, what its conversion writes: convertDevice). Asking is not free (the box looks at every installed app and the disk each time), so a request is for
// what is missing plus a quarter of what is already used, which keeps the number of requests logarithmic.
type room struct {
	grow      func(bytes int64) error
	shown     string
	got, used int64
}

const (
	roomStep   = 1 << 20
	entryBlock = 4096
)

// entryCost is what an entry of size bytes takes on disk: whole blocks, and at least one, for a file, a folder or a link
// alike, so an archive of many empty entries is counted as the space and inodes it takes.
func entryCost(size int64) int64 { return max(size+entryBlock-1, entryBlock) / entryBlock * entryBlock }

// take counts bytes about to be written and asks for room when the grant does not cover them. The refusal says what
// happened in the caller's words; a failure of the service is returned as it is.
func (r *room) take(bytes int64) error {
	if r == nil || r.grow == nil {
		return nil
	}
	r.used += bytes
	if r.used <= r.got {
		return nil
	}
	ask := max(r.used-r.got, r.used/4+roomStep)
	if err := r.grow(ask); err != nil {
		if errors.Is(err, ports.ErrNoRoom) {
			why := "An archive counts at its unpacked size against your share of the box's archive space and its free-disk floor, not at the size of the file."
			what := fmt.Sprintf("%s unpacks to more than this box has room for (%d bytes unpacked before it stopped)", r.shown, r.used-bytes)
			var full *ports.RoomError
			if !errors.As(err, &full) {
				return usage(what, why, "unpack it yourself and add the .app folder")
			}
			refused := usage(what, why+" "+full.What+".", "")
			refused.Step = full.Step.Hint("or unpack it yourself and add the .app folder")
			return refused
		}
		return fmt.Errorf("make room to unpack the archive: %w", err)
	}
	r.got += ask
	return nil
}

// give takes back bytes that are no longer on disk (a file the conversion replaced). The grant stays.
func (r *room) give(bytes int64) {
	if r != nil {
		r.used -= bytes
	}
}

func skipName(name string) bool {
	base := filepath.Base(name)
	return strings.HasPrefix(base, "._") || base == ".DS_Store"
}

// zipEntry is one entry of the zip that will be written: its name as the archive's own paths know it.
type zipEntry struct {
	file *zip.File
	name string
	dir  bool
}

// unzip expands a zip into work. Every name goes through the same checks as a tar's (the entry and depth caps, the name rules,
// duplicates, case collisions, a file with children), and what each entry and each folder it needs will take on disk is
// counted against the budget before a single byte is written, so a bomb of entries or of folders is refused with nothing on
// disk. An entry that then expands to more than it said is refused as it is read.
func unzip(f io.ReaderAt, size int64, work string, space *room) error {
	z, err := zip.NewReader(f, size)
	if err != nil {
		return usage("Cannot read the ZIP directory", "", "")
	}
	if len(z.File) > lifecycle.AppArchiveEntries {
		return usage(fmt.Sprintf("The app exceeds the archive entry limit (%d)", lifecycle.AppArchiveEntries), "", "")
	}
	var total int64
	for i, entry := range z.File {
		// Every entry's declared size counts, a skipped one too. One over the limit is over it alone: clamping it keeps a
		// size with the top bit set (a negative int64) from lowering the total.
		total += int64(min(entry.UncompressedSize64, uint64(lifecycle.AppArchiveBytes)+1)) //nolint:gosec // clamped to the limit plus one
		if msg := lifecycle.ArchiveEntryError(entry.Name, i+1, total); msg != "" {
			return usage(msg, unsafePathWhy(msg), "")
		}
	}
	paths := newBundlePaths(lifecycle.AppArchiveDepth)
	writes := make([]zipEntry, 0, len(z.File))
	for _, entry := range z.File {
		if skipName(entry.Name) || strings.Contains("/"+entry.Name, "/__MACOSX/") {
			continue
		}
		name := archiveName(entry.Name)
		if name == "" {
			continue
		}
		dir := entry.FileInfo().IsDir()
		folders, pathErr := paths.add(name, dir, "", false)
		if pathErr != nil {
			return refuseEntry(entry.Name, "cannot be unpacked: "+pathWords(pathErr))
		}
		cost := int64(folders) * entryCost(0)
		if !dir {
			cost += entryCost(int64(entry.UncompressedSize64)) //nolint:gosec // within the limit, checked above
		}
		if takeErr := space.take(cost); takeErr != nil {
			return takeErr
		}
		writes = append(writes, zipEntry{file: entry, name: name, dir: dir})
	}
	if err = paths.finish(); err != nil {
		return refuseEntry("the archive", "has paths that disagree: "+pathWords(err))
	}
	for _, w := range writes {
		if err := extractZipEntry(w, work); err != nil {
			return err
		}
	}
	return nil
}

func unsafePathWhy(msg string) string {
	if strings.HasPrefix(msg, "The archive has an unsafe path") {
		return "Use a path inside the unpacked app."
	}
	return ""
}

// extractZipEntry writes one entry as a regular file or a folder: a zip never makes a link here, so no path below work leads
// anywhere else. The entry is read to what it declared and no further.
func extractZipEntry(w zipEntry, work string) error {
	entry := w.file
	target := filepath.Join(work, filepath.FromSlash(w.name))
	if w.dir {
		return mkdirAll(target)
	}
	if err := mkdirAll(filepath.Dir(target)); err != nil {
		return err
	}
	in, err := entry.Open()
	if err != nil {
		return usage("Cannot unpack the app archive: "+err.Error(), "", "")
	}
	defer func() { _ = in.Close() }()
	mode := os.FileMode(0o600)
	if entry.Mode()&0o111 != 0 {
		mode = 0o700
	}
	out, err := os.OpenFile(target, os.O_WRONLY|os.O_CREATE|os.O_EXCL|syscallNoFollow, mode) //nolint:gosec // below a private staging folder
	if err != nil {
		return usage("Cannot unpack the app archive: "+err.Error(), "", "")
	}
	declared := int64(entry.UncompressedSize64) //nolint:gosec // bounded by the entry check
	n, copyErr := io.Copy(out, io.LimitReader(in, declared+1))
	if closeErr := errors.Join(copyErr, out.Close()); closeErr != nil {
		return usage("Cannot unpack the app archive: "+closeErr.Error(), "", "")
	}
	if n > declared {
		return usage("Cannot unpack the app archive: "+entry.Name+" is longer than the archive says", "", "")
	}
	return errors.Join(chmodFile(target, mode), dateFile(target, entry.Modified))
}

func mkdirAll(p string) error {
	if err := os.MkdirAll(p, dirMode); err != nil {
		return usage("Cannot unpack the app archive: "+err.Error(), "", "")
	}
	return nil
}

// untar expands a tar archive file into work as tarfile's `data` filter does, and more strictly. Only folders and regular
// files are written while it reads: every link is a record until the whole archive is read and has been checked to resolve
// inside work, and only then are the links made, so nothing the archive made can lead a later entry out of work, whatever
// the names. Hard links are copies of an earlier file of the archive. Devices and FIFOs are refused.
func untar(src io.Reader, work, shown string, space *room) error {
	buffered := bufio.NewReader(src)
	magic, _ := buffered.Peek(3)
	var stream io.Reader = buffered
	switch {
	case bytes.HasPrefix(magic, []byte{0x1f, 0x8b}):
		gz, err := gzip.NewReader(buffered)
		if err != nil {
			return unreadable(shown)
		}
		stream = gz
	case bytes.HasPrefix(magic, []byte("BZh")):
		stream = bzip2.NewReader(buffered)
	}
	archive := tar.NewReader(stream)
	paths := newBundlePaths(lifecycle.AppArchiveDepth)
	links := map[string]string{}
	files := map[string]bool{}
	var total, metadata int64
	for index := 1; ; index++ {
		head, err := archive.Next()
		if errors.Is(err, io.EOF) {
			return makeLinks(paths, links, work)
		}
		if err != nil {
			if index == 1 {
				return unreadable(shown)
			}
			return usage("Cannot unpack the app archive: "+err.Error(), "", "")
		}
		if head.Size < 0 || head.Typeflag == tar.TypeGNUSparse || hasSparseRecord(head.PAXRecords) {
			return usage("Sparse entries are not supported in app archives", "", "")
		}
		total += min(head.Size, lifecycle.AppArchiveBytes+1) // an entry over the limit is over it alone, and nothing overflows
		if msg := lifecycle.ArchiveEntryError(head.Name, index, total); msg != "" {
			return usage(msg, unsafePathWhy(msg), "")
		}
		for _, v := range head.PAXRecords {
			if metadata += int64(len(v)); metadata > lifecycle.AppArchiveMetadataBytes {
				return usage("The app exceeds the archive metadata limit", "", "")
			}
		}
		if skipName(head.Name) || head.Typeflag == tar.TypeXGlobalHeader {
			continue
		}
		if err := extractTarEntry(archive, head, work, entryBook{paths: paths, links: links, files: files, space: space}); err != nil {
			return err
		}
	}
}

func unreadable(shown string) *ports.AppError {
	return usage(shown+" isn't an app Frostline can read.", "Give it MyApp.app, or a .zip / .tar.gz with one .app inside (an iOS simulator build).", "")
}

// entryBook is what untar has seen so far: every path of the archive, the links still to make, and the regular files
// written (the only things a hard link may name).
type entryBook struct {
	paths *bundlePaths
	links map[string]string
	files map[string]bool
	space *room
}

// archiveName is an entry's path in the archive without a leading "./" or a trailing slash. "" is the archive's own top
// folder. A path with an empty or "." part inside is cleaned the way tarfile does; ".." and absolute paths never get here.
func archiveName(name string) string {
	var out []string
	for _, p := range strings.Split(name, "/") {
		if p != "" && p != "." {
			out = append(out, p)
		}
	}
	return strings.Join(out, "/")
}

func refuseEntry(name, why string) *ports.AppError {
	return usage("Cannot unpack the app archive: "+name+" "+why, "", "")
}

// extractTarEntry writes one entry that stays inside work: a folder, a regular file or a copy of an earlier file of the
// archive. A link is only recorded. Modes lose their group and other write bits.
func extractTarEntry(archive io.Reader, head *tar.Header, work string, book entryBook) error {
	name := archiveName(head.Name)
	if name == "" {
		return nil
	}
	target := filepath.Join(work, filepath.FromSlash(name))
	if rel, err := filepath.Rel(work, target); err != nil || rel == ".." || strings.HasPrefix(rel, "../") {
		return refuseEntry(head.Name, "would be extracted outside the destination")
	}
	dir := head.Typeflag == tar.TypeDir
	link := head.Typeflag == tar.TypeSymlink
	hard := head.Typeflag == tar.TypeLink
	if !dir && !link && !hard && head.Typeflag != tar.TypeReg && head.Typeflag != tar.TypeCont {
		return refuseEntry(head.Name, "is a device, a pipe or another kind of entry an app does not hold")
	}
	if link && (head.Linkname == "" || filepath.IsAbs(head.Linkname)) { // ahead of paths.add, which refuses both too, in words of its own
		return refuseEntry(head.Name, "is a link to "+strconv.Quote(head.Linkname)+", which is not a path inside the app")
	}
	folders, pathErr := book.paths.add(name, dir, head.Linkname, link)
	if pathErr != nil {
		return refuseEntry(head.Name, "cannot be unpacked: "+pathWords(pathErr))
	}
	// Every folder this entry makes, its own or one it needs, is a block and an inode.
	if takeErr := book.space.take(int64(folders) * entryCost(0)); takeErr != nil {
		return takeErr
	}
	mode := os.FileMode(head.Mode&0o755) | 0o600 //nolint:gosec // permission bits only
	switch {
	case dir:
		return mkdirAll(target)
	case link:
		if err := book.space.take(entryCost(0)); err != nil {
			return err
		}
		book.links[name] = head.Linkname
		return nil
	case hard:
		return copyEarlier(book, work, name, head, target)
	}
	if err := book.space.take(entryCost(head.Size)); err != nil {
		return err
	}
	if err := mkdirAll(filepath.Dir(target)); err != nil {
		return err
	}
	out, err := os.OpenFile(target, os.O_WRONLY|os.O_CREATE|os.O_EXCL|syscallNoFollow, mode) //nolint:gosec // below a private staging folder
	if err != nil {
		return usage("Cannot unpack the app archive: "+err.Error(), "", "")
	}
	_, copyErr := io.Copy(out, io.LimitReader(archive, head.Size))
	if closeErr := errors.Join(copyErr, out.Close()); closeErr != nil {
		return usage("Cannot unpack the app archive: "+closeErr.Error(), "", "")
	}
	book.files[name] = true
	return errors.Join(chmodFile(target, mode), dateFile(target, head.ModTime))
}

// copyEarlier makes a hard link of the archive a copy of the file it names, which must be a regular file the archive wrote
// before: a name outside the archive, an absolute one or a folder is refused. A copy shares nothing with its original.
func copyEarlier(book entryBook, work, name string, head *tar.Header, target string) error {
	from := archiveName(head.Linkname)
	if strings.HasPrefix(head.Linkname, "/") || !book.files[from] {
		return refuseEntry(head.Name, "is a hard link to "+head.Linkname+", which is not a file of the archive")
	}
	src, err := os.OpenFile(filepath.Join(work, filepath.FromSlash(from)), os.O_RDONLY|syscallNoFollow, 0) //nolint:gosec // a file this unpack wrote
	if err != nil {
		return usage("Cannot unpack the app archive: "+err.Error(), "", "")
	}
	defer func() { _ = src.Close() }()
	st, err := src.Stat()
	if err != nil || !st.Mode().IsRegular() {
		return refuseEntry(head.Name, "is a hard link to "+head.Linkname+", which is not a file of the archive")
	}
	if takeErr := book.space.take(entryCost(st.Size())); takeErr != nil {
		return takeErr
	}
	if dirErr := mkdirAll(filepath.Dir(target)); dirErr != nil {
		return dirErr
	}
	mode := st.Mode().Perm()
	out, err := os.OpenFile(target, os.O_WRONLY|os.O_CREATE|os.O_EXCL|syscallNoFollow, mode) //nolint:gosec // below a private staging folder
	if err != nil {
		return usage("Cannot unpack the app archive: "+err.Error(), "", "")
	}
	_, copyErr := io.Copy(out, io.LimitReader(src, st.Size()))
	if closeErr := errors.Join(copyErr, out.Close()); closeErr != nil {
		return usage("Cannot unpack the app archive: "+closeErr.Error(), "", "")
	}
	book.files[name] = true
	return errors.Join(chmodFile(target, mode), dateFile(target, head.ModTime))
}

// makeLinks makes the archive's links once every file and folder is written. Each one is first resolved inside the
// archive's own paths, through the other links, the way the system would: a link whose target leaves work, goes through
// a link that does, or loops is refused, and so is any other disagreement of the archive's paths. Nothing is made until all
// of them pass.
func makeLinks(paths *bundlePaths, links map[string]string, work string) error {
	names := make([]string, 0, len(links))
	for name := range links {
		names = append(names, name)
	}
	slices.Sort(names)
	for _, name := range names {
		if err := validateLink(name, paths.links, false); err != nil {
			if strings.Contains(err.Error(), "hops") {
				return refuseEntry(name, "is a link in a loop or a chain of more than "+strconv.Itoa(linkHops)+" links")
			}
			return refuseEntry(name, "is a link to "+links[name]+", which leaves the app")
		}
	}
	if err := paths.finish(); err != nil {
		return refuseEntry("the archive", "has paths that disagree: "+pathWords(err))
	}
	for _, name := range names {
		at := filepath.Join(work, filepath.FromSlash(name))
		if err := mkdirAll(filepath.Dir(at)); err != nil {
			return err
		}
		if err := os.Symlink(links[name], at); err != nil {
			return usage("Cannot unpack the app archive: "+err.Error(), "", "")
		}
	}
	return nil
}

// pathWords is what bundlePaths' refusal says, in the words of an archive.
func pathWords(err error) string {
	switch err.Error() {
	case errManifestPath.Error():
		return "a path an app does not use (a control character, a backslash, an empty part or a name that is too long)"
	case "duplicate app manifest path":
		return "a path is in it twice"
	case "case-colliding app manifest paths":
		return "two paths differ only in case"
	case "app manifest has a non-directory parent":
		return "a file or a link stands where a folder should"
	case "app tree exceeds its entry limit":
		return "it has more entries than an app may"
	default:
		return err.Error()
	}
}

// findApp is the end of unpack_source: the one .app folder (with an Info.plist) nearest the top of work. Only the path
// inside work counts when it asks whether a folder sits inside another app: the state folder above work may hold ".app"
// in its own name (#2651).
func findApp(work, shown string) (string, error) {
	var found []string
	err := filepath.WalkDir(work, func(p string, d os.DirEntry, walkErr error) error {
		if walkErr != nil {
			return walkErr
		}
		rel := strings.TrimPrefix(p, work) // WalkDir's paths all start with work
		if d.IsDir() && strings.HasSuffix(rel, ".app") && !strings.Contains(filepath.Dir(rel), ".app") {
			if st, err := os.Stat(filepath.Join(p, "Info.plist")); err == nil && st.Mode().IsRegular() {
				found = append(found, p)
			}
		}
		return nil
	})
	if err != nil {
		return "", usage("Cannot unpack the app archive: "+err.Error(), "", "")
	}
	if len(found) == 0 {
		return "", usage("No .app inside "+shown+".", "It needs an iOS simulator build (a folder ending in .app).", "")
	}
	depth := func(p string) int { return strings.Count(strings.TrimPrefix(p, work), string(filepath.Separator)) }
	least := depth(found[0])
	for _, p := range found {
		least = min(least, depth(p))
	}
	var top []string
	for _, p := range found {
		if depth(p) == least {
			top = append(top, p)
		}
	}
	if len(top) != 1 {
		rel := make([]string, 0, 4)
		for i, p := range top {
			if i < 4 {
				rel = append(rel, strings.TrimPrefix(p, work+string(filepath.Separator)))
			}
		}
		return "", usage(fmt.Sprintf("%s holds %d apps: %s.", shown, len(top), strings.Join(rel, ", ")), "Frostline adds one app at a time.",
			"Unpack it and add the one .app.")
	}
	return top[0], nil
}

// innerApp is unpack_source for a folder that is not itself an .app: the one .app folder directly inside it, or for an Xcode
// archive (a folder named *.xcarchive) the one in its Products/Applications. Neither folder on the way may be a link.
func innerApp(dir, shown string) (string, error) {
	if strings.EqualFold(filepath.Ext(dir), ".xcarchive") {
		for _, part := range []string{"Products", "Applications"} {
			dir = filepath.Join(dir, part)
			if st, err := os.Lstat(dir); err != nil || !st.IsDir() {
				return "", usage(shown+" holds no app in Products/Applications.", "An Xcode archive of an app keeps the app there.",
					"Archive the app target in Xcode (Product > Archive), or add the .app itself.")
			}
		}
	}
	entries, err := os.ReadDir(dir)
	if err != nil {
		return "", stageFailure()
	}
	var inner []string
	for _, e := range entries {
		if strings.HasSuffix(e.Name(), ".app") && e.IsDir() {
			inner = append(inner, filepath.Join(dir, e.Name()))
		}
	}
	if len(inner) != 1 {
		return "", usage(shown+" is not an .app folder.", "Point at the simulator build itself, for example MyApp.app.", "")
	}
	return inner[0], nil
}

// folded is the case-collision key of a path: simple case folding, as the core's blob manifest uses.
func folded(s string) string {
	return strings.Map(func(r rune) rune {
		low := r
		for f := unicode.SimpleFold(r); f != r; f = unicode.SimpleFold(f) {
			low = min(low, f)
		}
		return low
	}, s)
}

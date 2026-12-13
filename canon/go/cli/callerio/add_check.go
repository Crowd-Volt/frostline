package callerio

import (
	"archive/tar"
	"archive/zip"
	"bytes"
	"compress/bzip2"
	"compress/gzip"
	"context"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path"
	"path/filepath"
	"slices"
	"strings"
	"syscall"

	"frostline/codemode"
)

// The check of a build an add sends, run by the upload itself on what it sends: a .app folder is walked once below its opened
// root (prepareRoot, with a buildTree), and an archive is scanned through the descriptor that is then sent. Every rule refuses
// the whole add before a byte goes. The app tool's add runs it with the session's folders (FoldersEnv): the path rule
// again, here, and the build opened below its folder's own root, so a link swapped in after the session's check cannot lead
// the upload out.

const (
	maxLinkHops   = 40   // links one link may go through (Linux's own limit)
	maxLinkTarget = 4096 // the longest zip link target read
	copyBuild     = "copy the build (ditto MyApp.app Copy.app, or cp -R) and add the copy"
)

// addLimits are the caps of an archive an add scans, callerio's own tree caps: a test makes them small.
var addLimits = struct {
	entries, depth int
	bytes          int64
}{MaxTreeEntries, MaxTreeDepth, MaxTreeBytes}

// AgentBuild checks the path of the app tool's add as folders allow (codemode.Folders.Resolve) and that it names a build: a
// .app folder, or a .zip or .tar.gz file. The session runs it to word its refusal, and the upload runs it again before it
// opens the build.
func AgentBuild(folders *codemode.Folders, given string) (resolved, root string, bundle bool, refusal *codemode.FolderRefusal) {
	resolved, root, refusal = folders.Resolve(given)
	if refusal != nil {
		return "", "", false, refusal
	}
	info, err := os.Lstat(resolved)
	switch {
	case err != nil:
		return "", "", false, folders.Refuse("nothing is there: the path names no file or folder")
	case strings.HasSuffix(resolved, ".app") && info.IsDir():
		return resolved, root, true, nil
	case (strings.HasSuffix(resolved, ".zip") || strings.HasSuffix(resolved, ".tar.gz")) && info.Mode().IsRegular():
		return resolved, root, false, nil
	}
	return "", "", false, folders.Refuse("a build is a .app folder, or a .zip or .tar.gz file")
}

// agentSource opens the build of the app tool's add: AgentBuild again, then the build below its folder's own root, checked
// through what is sent.
func agentSource(ctx context.Context, folders *codemode.Folders, given string) (*Bundle, *os.File, error) {
	resolved, root, bundle, refusal := AgentBuild(folders, given)
	if refusal != nil {
		return nil, nil, &InputRefusal{Message: "app add refused: " + refusal.Message}
	}
	afterResolve(resolved)
	changed := buildChanged()
	if bundle {
		opened, err := codemode.OpenRoot(root, resolved)
		if err != nil {
			return nil, nil, changed
		}
		b, err := prepareRoot(ctx, opened)
		return b, nil, err
	}
	file, err := codemode.OpenFile(root, resolved, syscall.O_NONBLOCK)
	switch {
	case errors.Is(err, codemode.ErrHardLinked):
		return nil, nil, archiveLinked()
	case err != nil:
		return nil, nil, changed
	}
	if scanErr := scanArchive(ctx, file, resolved); scanErr != nil {
		_ = file.Close()
		return nil, nil, scanErr
	}
	return nil, file, nil
}

// afterResolve runs between the path check and the open: a test swaps the build there.
var afterResolve = func(string) {}

func buildChanged() *InputRefusal {
	return &InputRefusal{Message: "app add refused: the build changed while it was read; add it again"}
}

func archiveLinked() *InputRefusal {
	return &InputRefusal{Message: "app add refused: the archive has other hard links, so it may be another of your files; copy it (cp) and add the copy"}
}

func hardLinkRefusal(ctx context.Context, name string) *InputRefusal {
	return &InputRefusal{Message: fmt.Sprintf("app add refused: the bundle file %s has other hard links, so another of your files would travel as part of the build; %s",
		addShown(ctx, name), copyBuild)}
}

// addShown is an entry of the add's bundle as its refusals name it: the bundle's own name and the entry below it.
func addShown(ctx context.Context, name string) string {
	top, _ := ctx.Value(privateRefusalKey{}).(string)
	return top + "/" + clipName(name)
}

func clipName(name string) string {
	if len(name) > 200 {
		return name[:200] + "..."
	}
	return name
}

// entryKind is what a name in a build tree is.
type entryKind int

const (
	fileEntry entryKind = iota + 1
	dirEntry
	linkEntry
)

// buildTree is a build's entries by slash-separated name below its top, and its links' targets.
type buildTree struct {
	kinds map[string]entryKind
	links map[string]string
}

func newBuildTree() *buildTree {
	return &buildTree{kinds: map[string]entryKind{}, links: map[string]string{}}
}

// add records an entry of the bundle walk (the walk records a link's target), refusing a name through a denied folder and an
// entry that is not a file, folder or link.
func (t *buildTree) add(ctx context.Context, name string, entry fs.DirEntry) error {
	if d, found := codemode.DeniedIn(name, true); found {
		return &InputRefusal{Message: fmt.Sprintf("app add refused: the bundle holds a %s (%s at %s); a build holds no project or credential folders; take it out of the build and add the build again",
			d.Kind, d.Name, addShown(ctx, name))}
	}
	switch kind := entry.Type(); {
	case kind&fs.ModeSymlink != 0:
		t.kinds[name] = linkEntry
	case kind.IsDir():
		t.kinds[name] = dirEntry
	case kind.IsRegular():
		t.kinds[name] = fileEntry
	default:
		return &InputRefusal{Message: fmt.Sprintf("app add refused: the bundle entry %s is a fifo, socket or device; a build holds only files, folders and links",
			addShown(ctx, name))}
	}
	return nil
}

var (
	errLinkEscapes = errors.New("leads outside the build")
	errLinkDangles = errors.New("points at nothing in the build")
	errLinkLoops   = fmt.Errorf("goes through more than %d links", maxLinkHops)
)

// resolveLink follows the link at name inside the tree, as the system would once the tree is unpacked, without touching any
// file: relative targets only, one component at a time, through the links of the tree, `..` past the top is an escape. A
// per-link check misses compositions (x/y/l2 -> ../l1/.. with x/l1 -> ..); this follows the whole path.
func (t *buildTree) resolveLink(name string) error {
	var current []string
	if dir := path.Dir(name); dir != "." {
		current = strings.Split(dir, "/")
	}
	target := t.links[name]
	if target == "" || path.IsAbs(target) {
		return errLinkEscapes
	}
	pending := strings.Split(target, "/")
	hops := 1
	for len(pending) > 0 {
		part := pending[0]
		pending = pending[1:]
		switch part {
		case "", ".":
			continue
		case "..":
			if len(current) == 0 {
				return errLinkEscapes
			}
			current = current[:len(current)-1]
			continue
		}
		at := strings.Join(append(slices.Clone(current), part), "/")
		switch t.kinds[at] {
		case linkEntry:
			hops++
			if hops > maxLinkHops {
				return errLinkLoops
			}
			next := t.links[at]
			if next == "" || path.IsAbs(next) {
				return errLinkEscapes
			}
			pending = append(strings.Split(next, "/"), pending...)
		case dirEntry:
			current = append(current, part)
		case fileEntry:
			if len(pending) > 0 {
				return errLinkDangles // a file is not a folder: file/x, file/. and file/ name nothing
			}
			current = append(current, part)
		default:
			return errLinkDangles
		}
	}
	return nil
}

// checkLinks follows every link of the tree; what refuses names the link, never its target.
func (t *buildTree) checkLinks(ctx context.Context) error {
	names := make([]string, 0, len(t.links))
	for name := range t.links {
		names = append(names, name)
	}
	slices.Sort(names)
	for _, name := range names {
		if err := t.resolveLink(name); err != nil {
			return &InputRefusal{Message: fmt.Sprintf("app add refused: the build's link %s %v; every link of a build stays inside it and names an entry of it; remove or fix that link and add the build again",
				addShown(ctx, name), err)}
		}
	}
	return nil
}

// scannedEntry is one entry of an archive as scanned.
type scannedEntry struct {
	name, target string
	kind         entryKind
}

// archiveName checks an entry name and answers it cleaned, without the slash that marks a folder.
func archiveName(raw string) (string, string) {
	switch {
	case strings.ContainsRune(raw, 0):
		return "", "a name with a NUL"
	case strings.Contains(raw, `\`):
		return "", "a name with a backslash"
	case strings.HasPrefix(raw, "/"):
		return "", "an absolute name"
	}
	trimmed := strings.TrimSuffix(raw, "/")
	if slices.Contains(strings.Split(trimmed, "/"), "..") {
		return "", "a name with a .. component"
	}
	if trimmed == "" || !filepath.IsLocal(trimmed) {
		return "", "a name that is not inside the archive"
	}
	clean := path.Clean(trimmed)
	if clean == "." {
		return "", "a name that is not inside the archive"
	}
	return clean, ""
}

// scanArchive scans an add's archive through the descriptor that is then sent (ReadAt only: its offset stays at the start):
// one name, every name inside the archive's own tree, no duplicate, nothing below a link or a file, only files, folders and
// links that resolve inside it, within the caps. It reads the format as the box does: a zip by its magic or its .zip name,
// else a tar, plain or gzip or bzip2 compressed.
func scanArchive(ctx context.Context, file *os.File, name string) error {
	if err := codemode.SingleFile(file); err != nil {
		if errors.Is(err, codemode.ErrHardLinked) {
			return archiveLinked()
		}
		return &InputRefusal{Message: "app add refused: the archive is not a regular file"}
	}
	info, err := file.Stat()
	if err != nil {
		return &InputRefusal{Message: "app add refused: the archive cannot be read"}
	}
	head := make([]byte, 4)
	if _, readErr := file.ReadAt(head, 0); readErr != nil && !errors.Is(readErr, io.EOF) {
		return &InputRefusal{Message: "app add refused: the archive cannot be read"}
	}
	var entries []scannedEntry
	var refusal *InputRefusal
	if bytes.HasPrefix(head, []byte("PK\x03\x04")) || strings.HasSuffix(strings.ToLower(name), ".zip") {
		entries, refusal = scanZip(ctx, file, info.Size())
	} else {
		entries, refusal = scanTar(ctx, io.NewSectionReader(file, 0, info.Size()), head)
	}
	if refusal != nil {
		return refusal
	}
	if refusal := buildArchiveTree(entries); refusal != nil {
		return refusal
	}
	return nil
}

func archiveRefusal(index int, problem string) *InputRefusal {
	return &InputRefusal{Message: fmt.Sprintf("app add refused: entry %d of the archive is %s; pack the build again (ditto -c -k --keepParent MyApp.app MyApp.zip)", index, problem)}
}

func overCap(what string, limit int64) *InputRefusal {
	return &InputRefusal{Message: fmt.Sprintf("app add refused: the archive %s %d", what, limit)}
}

// countEntry applies the entry and byte caps to the entry at index.
func countEntry(index int, total *int64, size int64) *InputRefusal {
	if index > addLimits.entries {
		return overCap("has more entries than", int64(addLimits.entries))
	}
	if size < 0 || size > addLimits.bytes-*total {
		return overCap("unpacks to more bytes than", addLimits.bytes)
	}
	*total += size
	return nil
}

func ended() *InputRefusal { return &InputRefusal{Message: "app add refused: the call ended"} }

func scanZip(ctx context.Context, file io.ReaderAt, size int64) ([]scannedEntry, *InputRefusal) {
	reader, err := zip.NewReader(file, size)
	if err != nil {
		return nil, &InputRefusal{Message: "app add refused: the file cannot be read as a zip archive"}
	}
	entries := make([]scannedEntry, 0, len(reader.File))
	total := int64(0)
	for i, f := range reader.File {
		if ctx.Err() != nil {
			return nil, ended()
		}
		index := i + 1
		if addLimits.bytes < 0 || f.UncompressedSize64 > uint64(addLimits.bytes) {
			return nil, overCap("unpacks to more bytes than", addLimits.bytes)
		}
		if r := countEntry(index, &total, int64(f.UncompressedSize64)); r != nil { //nolint:gosec // bounded just above
			return nil, r
		}
		name, problem := archiveName(f.Name)
		if problem != "" {
			return nil, archiveRefusal(index, problem)
		}
		mode := f.Mode()
		entry := scannedEntry{name: name}
		switch {
		case mode&fs.ModeSymlink != 0:
			if strings.HasSuffix(f.Name, "/") || f.UncompressedSize64 > maxLinkTarget {
				return nil, archiveRefusal(index, "a link the build cannot hold")
			}
			target, readErr := zipLinkTarget(f)
			if readErr != nil {
				return nil, archiveRefusal(index, "a link that cannot be read")
			}
			entry.kind, entry.target = linkEntry, target
		case mode.IsDir():
			entry.kind = dirEntry
		case mode.IsRegular() && !strings.HasSuffix(f.Name, "/"):
			entry.kind = fileEntry
		default:
			return nil, archiveRefusal(index, "a fifo, socket, device or other entry that is not a file, folder or link")
		}
		entries = append(entries, entry)
	}
	return entries, nil
}

func zipLinkTarget(f *zip.File) (string, error) {
	opened, err := f.Open()
	if err != nil {
		return "", err //nolint:wrapcheck // refused as unreadable
	}
	defer func() { _ = opened.Close() }()
	data, err := io.ReadAll(io.LimitReader(opened, maxLinkTarget+1))
	if err != nil {
		return "", err //nolint:wrapcheck // refused as unreadable
	}
	if len(data) > maxLinkTarget {
		return "", errors.New("link target too long")
	}
	return string(data), nil
}

// scanTar scans a tar, plain or gzip or bzip2 compressed as head (its first bytes) says.
func scanTar(ctx context.Context, file io.Reader, head []byte) ([]scannedEntry, *InputRefusal) {
	unreadable := &InputRefusal{Message: "app add refused: the file cannot be read as a tar archive"}
	stream := file
	switch {
	case bytes.HasPrefix(head, []byte{0x1f, 0x8b}):
		gz, err := gzip.NewReader(file)
		if err != nil {
			return nil, unreadable
		}
		defer func() { _ = gz.Close() }()
		stream = gz
	case bytes.HasPrefix(head, []byte("BZh")):
		stream = bzip2.NewReader(file)
	}
	reader := tar.NewReader(stream)
	var entries []scannedEntry
	total := int64(0)
	for index := 1; ; index++ {
		if ctx.Err() != nil {
			return nil, ended()
		}
		header, nextErr := reader.Next()
		if errors.Is(nextErr, io.EOF) {
			return entries, nil
		}
		if nextErr != nil {
			return nil, unreadable
		}
		if r := countEntry(index, &total, header.Size); r != nil {
			return nil, r
		}
		name, problem := archiveName(header.Name)
		if problem != "" {
			return nil, archiveRefusal(index, problem)
		}
		entry := scannedEntry{name: name}
		switch header.Typeflag {
		case tar.TypeReg:
			if strings.HasSuffix(header.Name, "/") {
				return nil, archiveRefusal(index, "a file named as a folder")
			}
			entry.kind = fileEntry
		case tar.TypeDir:
			entry.kind = dirEntry
		case tar.TypeSymlink:
			if len(header.Linkname) > maxLinkTarget {
				return nil, archiveRefusal(index, "a link the build cannot hold")
			}
			entry.kind, entry.target = linkEntry, header.Linkname
		case tar.TypeLink:
			return nil, archiveRefusal(index, "a hard link")
		case tar.TypeXGlobalHeader:
			continue // the metadata `git archive` puts first, no entry of the build: the box skips it too
		default:
			return nil, archiveRefusal(index, "a fifo, device or other entry that is not a file, folder or link")
		}
		entries = append(entries, entry)
	}
}

// buildArchiveTree builds the tree the entries make, refusing a duplicate name, a name through a denied folder, an entry below a
// link or a file, a tree deeper than the cap, and a link that does not resolve inside it. A folder only implied by the names
// below it is a folder.
func buildArchiveTree(entries []scannedEntry) *InputRefusal {
	tree := newBuildTree()
	for i, e := range entries {
		if _, dup := tree.kinds[e.name]; dup {
			return archiveRefusal(i+1, "a duplicate name")
		}
		if d, found := codemode.DeniedIn(e.name, true); found {
			return archiveRefusal(i+1, fmt.Sprintf("in a %s (%s); a build holds no project or credential folders", d.Kind, d.Name))
		}
		if strings.Count(e.name, "/")+1 > addLimits.depth {
			return overCap("is deeper, in folders, than", int64(addLimits.depth))
		}
		tree.kinds[e.name] = e.kind
		if e.kind == linkEntry {
			tree.links[e.name] = e.target
		}
	}
	for i, e := range entries {
		for dir := path.Dir(e.name); dir != "."; dir = path.Dir(dir) {
			switch tree.kinds[dir] {
			case linkEntry:
				return archiveRefusal(i+1, "below a link")
			case fileEntry:
				return archiveRefusal(i+1, "below a file")
			case dirEntry:
			default:
				tree.kinds[dir] = dirEntry
			}
		}
	}
	names := make([]string, 0, len(tree.links))
	for name := range tree.links {
		names = append(names, name)
	}
	slices.Sort(names)
	for _, name := range names {
		if err := tree.resolveLink(name); err != nil {
			return &InputRefusal{Message: fmt.Sprintf("app add refused: the archive's link %s %v; every link of a build stays inside it and names an entry of it",
				clipName(name), err)}
		}
	}
	return nil
}

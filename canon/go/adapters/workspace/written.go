package workspace

// What a run wrote in the folders staged for it (test --same-path-rw). The device writes these folders, so they are read
// through an os.Root that no link leads out of, plain files of one name only.

import (
	"archive/tar"
	"context"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"unicode/utf8"

	"frostline/ports"
)

// The bounds of what comes back: below the test verb's evidence bound (256 MiB), which the summary, JUnit file and log share
// the archive with, and the names the caller's side takes (callerio checkRelative: one it refused would lose the whole of
// the archive).
const (
	maxWrittenBytes = 224 << 20
	maxWrittenFiles = 4096
	maxWrittenDepth = 24
	maxWrittenName  = 4096   // bytes of one entry's whole name (callerio validArchiveName)
	maxWrittenNames = 20_000 // files and the folders on their way: well under the caller side's 50,000 entries of an archive
	maxSkippedNamed = 20
	// maxWrittenSeen bounds what is looked at: the device decides how many entries there are, and the core serves everyone.
	maxWrittenSeen = 50_000
)

// fileStamp is what tells a file the run changed from one it left alone.
type fileStamp struct {
	size  int64
	mtime int64
}

func stampOf(info fs.FileInfo) fileStamp { return fileStamp{info.Size(), info.ModTime().UnixNano()} }

type writtenFolder struct {
	before map[string]fileStamp
	dir    string
}

type writtenFolders struct{ list []writtenFolder }

// Stamp records the files and links of each folder as they are before the run.
func (s *Space) Stamp(dirs []string) (ports.Written, error) {
	w := &writtenFolders{}
	for _, dir := range dirs {
		f := writtenFolder{dir: dir, before: map[string]fileStamp{}}
		err := fs.WalkDir(os.DirFS(dir), ".", func(path string, e fs.DirEntry, err error) error {
			if err != nil || e.IsDir() {
				return err
			}
			info, err := e.Info()
			if err != nil {
				return fmt.Errorf("read %s: %w", path, err)
			}
			f.before[path] = stampOf(info)
			return nil
		})
		if err != nil {
			return nil, fmt.Errorf("list the folder: %w", err)
		}
		w.list = append(w.list, f)
	}
	return w, nil
}

// Add writes the files the run added or changed into out as prefix/N/....
func (w *writtenFolders) Add(ctx context.Context, out *tar.Writer, prefix string) (int, []string, error) {
	taken := &taking{out: out, folded: map[string]string{}, left: maxWrittenSeen}
	for i, f := range w.list {
		root, err := os.OpenRoot(f.dir)
		if err != nil {
			return 0, nil, fmt.Errorf("open a writable folder: %w", err)
		}
		walkErr := taken.walk(ctx, root, ".", 0, strconv.Itoa(i), prefix, f.before)
		_ = root.Close()
		if walkErr != nil {
			return 0, nil, walkErr
		}
	}
	return taken.files, taken.skipped, nil
}

// entries is dir's entries in name order, at most as many as are still to be looked at.
func (t *taking) entries(root *os.Root, dir string) ([]fs.DirEntry, error) {
	// not blocking and no link: what was a folder a moment ago may not be one now
	f, err := root.OpenFile(dir, os.O_RDONLY|syscall.O_DIRECTORY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return nil, fmt.Errorf("open the folder: %w", err)
	}
	defer func() { _ = f.Close() }()
	var out []fs.DirEntry
	for len(out) <= t.left {
		batch, err := f.ReadDir(256)
		out = append(out, batch...)
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			return nil, fmt.Errorf("read the folder: %w", err)
		}
	}
	slices.SortFunc(out, func(a, b fs.DirEntry) int { return strings.Compare(a.Name(), b.Name()) })
	return out, nil
}

// walk takes what the run wrote below dir of folder number n.
func (t *taking) walk(ctx context.Context, root *os.Root, dir string, depth int, n, prefix string, before map[string]fileStamp) error {
	list, err := t.entries(root, dir)
	if err != nil { // a folder the test closed
		t.skip(path.Join(n, dir), "could not be read")
		return nil //nolint:nilerr // one unreadable folder is named in the answer, the rest still comes back
	}
	for _, e := range list {
		if ctxErr := ctx.Err(); ctxErr != nil {
			return fmt.Errorf("hand the written files over: %w", ctxErr)
		}
		rel := path.Join(dir, e.Name())
		name := n + "/" + rel
		if t.left == 0 {
			t.skip(name, fmt.Sprintf("and everything after it: only %d entries are looked at", maxWrittenSeen))
			t.left = -1
		}
		if t.left < 0 {
			return nil
		}
		t.left--
		switch {
		case e.IsDir() && depth >= maxWrittenDepth:
			t.skip(name, "too deep to hand back")
		case e.IsDir():
			if err := t.walk(ctx, root, rel, depth+1, n, prefix, before); err != nil {
				return err
			}
		case e.Type()&fs.ModeSymlink != 0:
			if info, infoErr := e.Info(); infoErr != nil || before[rel] != stampOf(info) {
				t.skip(name, "a link")
			}
		default:
			if err := t.add(root, rel, name, prefix+"/"+name, before); err != nil {
				return err
			}
		}
	}
	return nil
}

// taking is one archive's share of the written files: what is in it so far, and what was left out.
type taking struct {
	out     *tar.Writer
	folded  map[string]string
	skipped []string
	total   int64
	files   int
	left    int // entries still to be looked at; -1 once the walk gave up
}

func (t *taking) skip(name, why string) {
	if len(t.skipped) < maxSkippedNamed {
		t.skipped = append(t.skipped, strconv.QuoteToGraphic(name)+": "+why)
	}
}

func (t *taking) add(root *os.Root, path, name, entry string, before map[string]fileStamp) error {
	was, existed := before[path]
	src, err := root.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		t.skip(name, "could not be read")
		return nil //nolint:nilerr // named in the answer
	}
	defer func() { _ = src.Close() }()
	info, err := src.Stat()
	if err != nil {
		t.skip(name, "could not be read")
		return nil //nolint:nilerr // named in the answer
	}
	if st, ok := info.Sys().(*syscall.Stat_t); !ok || !info.Mode().IsRegular() || st.Nlink != 1 {
		t.skip(name, "not a plain file of one name")
		return nil
	}
	if existed && was == stampOf(info) {
		return nil
	}
	switch {
	case !handable(entry):
		t.skip(name, "its name cannot be handed back")
	case len(t.folded)+strings.Count(entry, "/")+1 > maxWrittenNames:
		t.skip(name, "too many files and folders to hand back")
	case collides(t.folded, entry):
		t.skip(name, "differs only in letter case from another file")
	case t.files == maxWrittenFiles || info.Size() > maxWrittenBytes-t.total:
		t.skip(name, fmt.Sprintf("over the %d MiB or %d files that come back", maxWrittenBytes>>20, maxWrittenFiles))
	default:
		if err := t.out.WriteHeader(&tar.Header{Name: entry, Mode: 0o600, Size: info.Size(), Typeflag: tar.TypeReg, ModTime: info.ModTime()}); err != nil {
			return fmt.Errorf("write the archive: %w", err)
		}
		if _, err := io.CopyN(t.out, src, info.Size()); err != nil {
			return fmt.Errorf("write the archive: %w", err)
		}
		t.files++
		t.total += info.Size()
	}
	return nil
}

// handable is whether the caller's side writes a file of this name.
func handable(entry string) bool {
	parts := strings.Split(entry, "/")
	return utf8.ValidString(entry) && len(entry) <= maxWrittenName && len(parts) <= maxWrittenDepth &&
		!strings.ContainsFunc(entry, func(c rune) bool { return c < 32 || c == 127 || c == '\\' }) &&
		!slices.ContainsFunc(parts, func(p string) bool { return len(p) > 255 })
}

// collides is whether entry, or a folder on its way, differs only in letter case from one already taken (the caller's side
// refuses such an archive whole), and takes entry's names when it does not.
func collides(folded map[string]string, entry string) bool {
	var names []string
	for p := entry; p != "."; p = parentOf(p) {
		if had, ok := folded[strings.ToLower(p)]; ok && had != p {
			return true
		}
		names = append(names, p)
	}
	for _, p := range names {
		folded[strings.ToLower(p)] = p
	}
	return false
}

func parentOf(p string) string {
	if i := strings.LastIndexByte(p, '/'); i > 0 {
		return p[:i]
	}
	return "."
}

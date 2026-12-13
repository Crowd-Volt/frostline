// Package autopsy is the adapter behind `frostline autopsy`: it reads a retained run's folder without following a link out of it and
// asks domain/autopsy what killed the run. The analysis is the domain's; this package is the files.
package autopsy

import (
	"bytes"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"sort"
	"strings"

	"golang.org/x/sys/unix"

	domain "frostline/domain/autopsy"
)

// listMax is how many names of one directory are read: the analysis stops long before it, at the entries it will take.
const listMax = 8192

// Folder is one run folder, or one of the folders its evidence is named in, read relative to its root without following a symbolic
// link, crossing a mount or reading a hard-linked file. Each path is walked one name at a time under the descriptor of the one
// before it, and every descriptor is checked to be the inode and mount that was listed and to lead where the path says.
type Folder struct {
	label, resolved string
	dev, ino        uint64
	uid             uint32
}

var _ domain.Folder = (*Folder)(nil)

// OpenFolder opens a folder as a root: label is what its paths are shown under. A root that is not its own real path (a symbolic
// link, or one behind a link) is refused, and so is one that is not a directory.
func OpenFolder(label, path string) (*Folder, *domain.RootError) {
	raw, err := filepath.Abs(path)
	if err != nil {
		return nil, &domain.RootError{Class: "OSError", Message: err.Error()}
	}
	resolved, err := filepath.EvalSymlinks(raw)
	if err != nil {
		resolved = raw
	}
	if resolved != raw {
		name := filepath.Base(raw)
		return nil, &domain.RootError{Class: "PermissionError", Message: "refused symlinked root directory: " + name, Refused: name}
	}
	var st unix.Stat_t
	if err := unix.Lstat(raw, &st); err != nil {
		return nil, rootErr(raw, err)
	}
	if st.Mode&unix.S_IFMT != unix.S_IFDIR {
		return nil, &domain.RootError{Class: "FileNotFoundError", Message: "not a directory: " + raw}
	}
	return &Folder{label: label, resolved: resolved, dev: uint64(st.Dev), ino: st.Ino, uid: st.Uid}, nil //nolint:unconvert // Dev is not uint64 on every platform
}

func rootErr(path string, err error) *domain.RootError {
	switch {
	case errors.Is(err, unix.ENOENT):
		return &domain.RootError{Class: "FileNotFoundError", Message: "no such file or directory: " + path}
	case errors.Is(err, unix.ENOTDIR):
		return &domain.RootError{Class: "NotADirectoryError", Message: "not a directory: " + path}
	case errors.Is(err, unix.EACCES), errors.Is(err, unix.EPERM):
		return &domain.RootError{Class: "PermissionError", Message: "permission denied: " + path}
	}
	return &domain.RootError{Class: "OSError", Message: err.Error()}
}

// Label is what the folder's paths are shown under.
func (f *Folder) Label() string { return f.label }

// Identity is the folder's real path.
func (f *Folder) Identity() string { return f.resolved }

// rootFD opens the root again and checks it is the folder that was opened: the same inode, at the same path.
func (f *Folder) rootFD() (int, error) {
	fd, err := unix.Open(f.resolved, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return -1, fmt.Errorf("open root: %w", err)
	}
	var st unix.Stat_t
	if err := unix.Fstat(fd, &st); err != nil || uint64(st.Dev) != f.dev || st.Ino != f.ino || !leadsTo(fd, f.resolved) { //nolint:unconvert // see OpenFolder
		_ = unix.Close(fd)
		return -1, errors.New("run root changed")
	}
	return fd, nil
}

// leadsTo says whether the descriptor is the file at path: what /proc says the descriptor is.
func leadsTo(fd int, path string) bool {
	target, err := os.Readlink(fmt.Sprintf("/proc/self/fd/%d", fd))
	return err == nil && target == path
}

// mountID is the mount a descriptor is on (fdinfo's mnt_id line).
func mountID(fd int) (string, error) {
	data, err := os.ReadFile(fmt.Sprintf("/proc/self/fdinfo/%d", fd))
	if err != nil {
		return "", fmt.Errorf("fdinfo: %w", err)
	}
	for _, line := range bytes.Split(data, []byte("\n")) {
		if bytes.HasPrefix(line, []byte("mnt_id:")) {
			return string(line), nil
		}
	}
	return "", errors.New("mount identity unavailable")
}

// refuse says whether an inode is one the folder does not read: on another filesystem, or a regular file with other names or
// another owner than the root's (as the guest door refuses one).
func (f *Folder) refuse(st *unix.Stat_t) bool {
	return uint64(st.Dev) != f.dev || st.Mode&unix.S_IFMT == unix.S_IFREG && (st.Nlink != 1 || st.Uid != f.uid) //nolint:unconvert // see OpenFolder
}

// walk opens rel (a directory when dir is set, else a regular file) beneath the root, one name at a time. fd is -1 when it could not
// be, and refusal says when that was a refusal.
func (f *Folder) walk(rel string, dir bool) (fd int, refusal domain.Refusal) {
	parts := strings.Split(rel, "/")
	for _, part := range parts {
		if part == "" || part == "." || part == ".." {
			return -1, domain.Refusal{}
		}
	}
	cur, err := f.rootFD()
	if err != nil {
		return -1, domain.Refusal{}
	}
	rootMount, err := mountID(cur)
	if err != nil {
		_ = unix.Close(cur)
		return -1, domain.Refusal{}
	}
	for i, part := range parts {
		path := strings.Join(parts[:i+1], "/")
		var st unix.Stat_t
		if err := unix.Fstatat(cur, part, &st, unix.AT_SYMLINK_NOFOLLOW); err != nil {
			_ = unix.Close(cur)
			return -1, domain.Refusal{}
		}
		if st.Mode&unix.S_IFMT == unix.S_IFLNK {
			_ = unix.Close(cur)
			return -1, domain.Refusal{Kind: domain.Symlink, Path: path}
		}
		wantDir := dir || i < len(parts)-1
		want := uint32(unix.S_IFREG)
		flags := unix.O_RDONLY | unix.O_NOFOLLOW | unix.O_NONBLOCK | unix.O_CLOEXEC
		if wantDir {
			want = unix.S_IFDIR
			flags |= unix.O_DIRECTORY
		}
		if f.refuse(&st) {
			_ = unix.Close(cur)
			return -1, domain.Refusal{Kind: domain.Boundary, Path: path}
		}
		if st.Mode&unix.S_IFMT != want {
			_ = unix.Close(cur)
			return -1, domain.Refusal{}
		}
		child, err := unix.Openat(cur, part, flags, 0)
		_ = unix.Close(cur)
		if err != nil {
			return -1, domain.Refusal{}
		}
		cur = child
		var fst unix.Stat_t
		if err := unix.Fstat(cur, &fst); err != nil {
			_ = unix.Close(cur)
			return -1, domain.Refusal{}
		}
		mnt, merr := mountID(cur)
		if fst.Dev != st.Dev || fst.Ino != st.Ino || merr != nil || mnt != rootMount || !leadsTo(cur, filepath.Join(f.resolved, path)) {
			_ = unix.Close(cur)
			return -1, domain.Refusal{Kind: domain.Moved, Path: path}
		}
		if f.refuse(&fst) {
			_ = unix.Close(cur)
			return -1, domain.Refusal{Kind: domain.Boundary, Path: path}
		}
	}
	return cur, domain.Refusal{}
}

// Dir lists a directory of the folder (rel "" is the root), sorted by name.
func (f *Folder) Dir(rel string) ([]domain.Entry, bool) {
	var fd int
	if rel == "" {
		var err error
		if fd, err = f.rootFD(); err != nil {
			return nil, false
		}
	} else if fd, _ = f.walk(rel, true); fd < 0 {
		return nil, false
	}
	dir := os.NewFile(uintptr(fd), f.resolved)
	defer dir.Close() //nolint:errcheck // a read-only directory
	names, err := dir.Readdirnames(listMax)
	if err != nil && !errors.Is(err, io.EOF) {
		return nil, false
	}
	sort.Strings(names)
	entries := make([]domain.Entry, 0, len(names))
	for _, name := range names {
		var st unix.Stat_t
		if unix.Fstatat(fd, name, &st, unix.AT_SYMLINK_NOFOLLOW) != nil {
			continue
		}
		kind := st.Mode & unix.S_IFMT
		entries = append(entries, domain.Entry{Name: name, ModTime: modTime(&st), Dir: kind == unix.S_IFDIR, Symlink: kind == unix.S_IFLNK,
			Regular: kind == unix.S_IFREG, Refused: kind != unix.S_IFLNK && f.refuse(&st)})
	}
	return entries, true
}

func modTime(st *unix.Stat_t) float64 { return float64(st.Mtim.Sec) + float64(st.Mtim.Nsec)*1e-9 }

type file struct {
	*os.File
	size  int64
	mtime float64
}

func (f file) Size() int64      { return f.size }
func (f file) ModTime() float64 { return f.mtime }

// Open opens a regular file of the folder.
func (f *Folder) Open(rel string) (domain.File, domain.Refusal) {
	fd, refusal := f.walk(rel, false)
	if fd < 0 {
		return nil, refusal
	}
	var st unix.Stat_t
	if unix.Fstat(fd, &st) != nil {
		_ = unix.Close(fd)
		return nil, domain.Refusal{}
	}
	return file{File: os.NewFile(uintptr(fd), rel), size: st.Size, mtime: modTime(&st)}, domain.Refusal{}
}

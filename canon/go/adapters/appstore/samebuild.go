//go:build linux

package appstore

import (
	"bytes"
	"errors"
	"io"
	"os"
	"path/filepath"
	"syscall"

	"frostline/internal/apptree"
	"frostline/ports"
)

// SameBuild is the app filed as rel when its files are the staged ones: the same names, permission bits and links, and byte
// for byte the same contents. Else nil. File times are no part of a build here: unpacking an upload gives every file a new
// one, so a signature of the staged tree never matches the one an `add` of the same folder recorded. A build replaced while it was
// compared is no answer.
func (s Store) SameBuild(rel string, staged ports.StagedApp) *ports.AppAdded {
	st, ok := staged.(*Staged)
	if !ok || rel == "" {
		return nil
	}
	dest := filepath.Join(s.apps(), rel+".app")
	build := buildOf(dest)
	if !isDir(dest) || !sameTree(dest, st.app) {
		st.other = build
		return nil
	}
	info, release := readInfo(dest), s.hold(build, dest)
	if info == nil || buildOf(dest) != build { // looked at once more after the hold: replaced from here on, it is moved aside
		if release != nil {
			release()
		}
		return nil
	}
	return &ports.AppAdded{Info: info, Name: rel, Path: dest, Build: build, Release: release}
}

// sameTree says whether two app folders hold the same build. Anything it cannot read makes them different.
func sameTree(a, b string) bool {
	left, err := apptree.Rows(os.DirFS(a))
	if err != nil {
		return false
	}
	right, err := apptree.Rows(os.DirFS(b))
	if err != nil || len(left) != len(right) {
		return false
	}
	for i := range left {
		l, r := &left[i], &right[i]
		if l.Path != r.Path || l.Size != r.Size || l.Mode != r.Mode || (l.Link == nil) != (r.Link == nil) ||
			l.Link != nil && *l.Link != *r.Link {
			return false
		}
	}
	for i := range left {
		path := left[i].Path
		info, err := os.Lstat(filepath.Join(a, path))
		if err != nil {
			return false
		}
		if info.Mode().IsRegular() && !sameBytes(filepath.Join(a, path), filepath.Join(b, path)) {
			return false // a folder or a link was compared by its row
		}
	}
	return true
}

func sameBytes(a, b string) bool {
	// No link is followed and nothing blocks: the rows saw regular files, and a file swapped since then reads as different.
	const flags = os.O_RDONLY | syscall.O_NOFOLLOW | syscall.O_NONBLOCK | syscall.O_CLOEXEC
	left, err := os.OpenFile(a, flags, 0) //nolint:gosec // a file of the registry's own tree
	if err != nil {
		return false
	}
	defer func() { _ = left.Close() }()
	right, err := os.OpenFile(b, flags, 0) //nolint:gosec // a file of the private staging folder
	if err != nil {
		return false
	}
	defer func() { _ = right.Close() }()
	return sameReaders(left, right)
}

// sameReaders says whether two readers give the same bytes to their ends.
func sameReaders(left, right io.Reader) bool {
	x, y := make([]byte, 128<<10), make([]byte, 128<<10)
	for {
		n, errA := io.ReadFull(left, x)
		m, errB := io.ReadFull(right, y)
		if n != m || !bytes.Equal(x[:n], y[:m]) {
			return false
		}
		if errA != nil || errB != nil {
			ended := func(err error) bool { return errors.Is(err, io.EOF) || errors.Is(err, io.ErrUnexpectedEOF) }
			return ended(errA) && ended(errB)
		}
	}
}

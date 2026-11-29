package mcpinstall

import (
	"bytes"
	"crypto/rand"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"syscall"
)

const (
	maxConfigBytes = 64 << 20
	maxLinkHops    = 8
)

// errLeavesFolder is a link that points out of the config folder: it is never followed.
var errLeavesFolder = errors.New("is a link out of its config folder, which is not followed")

// file is one file under an agent's config folder. Every read and write goes through an os.Root on that folder, so no link
// inside it can lead outside, also not one swapped in while the command runs. The folder itself may be a link (dotfiles).
type file struct {
	folder string // absolute
	name   string // relative to folder
}

func (f file) path() string { return filepath.Join(f.folder, f.name) }

// content is what a file held when it was read.
type content struct {
	target   string // the name the bytes were read from, relative to the folder: name, or where its links lead
	data     []byte
	mode     fs.FileMode
	uid, gid uint32 // of the file that exists: the file that replaces it gets them too
	linked   bool   // the file has another name (a hard link)
	exists   bool
}

// editable refuses a file that a replacement would not treat as its owner means: one they made read-only, or one that has
// another name, which would keep the old text.
func (c content) editable() error {
	switch {
	case c.exists && c.mode&0o200 == 0:
		return fmt.Errorf("is read-only (mode %04o), so it is left as it is", c.mode)
	case c.linked:
		return errors.New("has another hard link, which would keep the old text if this one were replaced, so it is left as it is")
	}
	return nil
}

// openFolder opens a config folder. It looks first: os.OpenRoot waits for a writer when the name is a FIFO.
func openFolder(folder string) (*os.Root, error) {
	info, err := os.Stat(folder)
	if err != nil {
		return nil, fmt.Errorf("open %s: %w", folder, err)
	}
	if !info.IsDir() {
		return nil, fmt.Errorf("%s is not a folder", folder)
	}
	root, err := os.OpenRoot(folder)
	if err != nil {
		return nil, fmt.Errorf("open %s: %w", folder, err)
	}
	return root, nil
}

func (f file) read() (content, error) {
	c := content{target: f.name, mode: 0o600}
	root, err := openFolder(f.folder)
	if errors.Is(err, fs.ErrNotExist) {
		return c, nil
	}
	if err != nil {
		return c, err
	}
	defer func() { _ = root.Close() }()
	if c.target, err = follow(root, f.folder, f.name); err != nil {
		return c, fmt.Errorf("%s %w", f.path(), err)
	}
	// A FIFO or a device is refused unopened. The open does not wait and the open file is checked again, so one swapped in
	// after this look cannot hold the command either.
	info, err := root.Lstat(c.target)
	if errors.Is(err, fs.ErrNotExist) {
		return c, nil
	}
	if err != nil {
		return c, fmt.Errorf("read %s: %w", f.path(), err)
	}
	if !info.Mode().IsRegular() {
		return c, fmt.Errorf("%s is not a regular file", f.path())
	}
	in, err := root.OpenFile(c.target, os.O_RDONLY|syscall.O_NONBLOCK, 0)
	if errors.Is(err, fs.ErrNotExist) {
		return c, nil
	}
	if err != nil {
		return c, fmt.Errorf("read %s: %w", f.path(), err)
	}
	defer func() { _ = in.Close() }()
	if info, err = in.Stat(); err != nil {
		return c, fmt.Errorf("read %s: %w", f.path(), err)
	}
	if !info.Mode().IsRegular() {
		return c, fmt.Errorf("%s is not a regular file", f.path())
	}
	stat, ok := info.Sys().(*syscall.Stat_t)
	if !ok {
		return c, fmt.Errorf("%s has no owner this command can read", f.path())
	}
	c.uid, c.gid, c.linked = stat.Uid, stat.Gid, stat.Nlink > 1
	c.data, err = io.ReadAll(io.LimitReader(in, maxConfigBytes+1))
	if err != nil {
		return c, fmt.Errorf("read %s: %w", f.path(), err)
	}
	if len(c.data) > maxConfigBytes {
		return c, fmt.Errorf("%s is larger than %d bytes", f.path(), maxConfigBytes)
	}
	c.mode, c.exists = info.Mode().Perm(), true
	return c, nil
}

// follow resolves the links at name while they stay in the folder, so that a write replaces the file a link names and the
// link stays. os.Root refuses a link on the way there that leaves the folder.
func follow(root *os.Root, folder, name string) (string, error) {
	resolved, err := filepath.EvalSymlinks(folder)
	if err != nil {
		return "", fmt.Errorf("cannot be resolved: %w", err)
	}
	for range maxLinkHops {
		info, err := root.Lstat(name)
		switch {
		case errors.Is(err, fs.ErrNotExist):
			return name, nil
		case err != nil:
			return "", fmt.Errorf("cannot be read inside %s: %w", folder, err)
		case info.Mode()&fs.ModeSymlink == 0:
			return name, nil
		}
		to, err := root.Readlink(name)
		if err != nil {
			return "", fmt.Errorf("cannot be read: %w", err)
		}
		if !filepath.IsAbs(to) {
			name = filepath.Join(filepath.Dir(name), to)
		} else if name = within(to, folder, resolved); name == "" {
			return "", errLeavesFolder
		}
		if !filepath.IsLocal(name) {
			return "", errLeavesFolder
		}
	}
	return "", errors.New("is a chain of too many links")
}

// within is path relative to the first of the folders that holds it, or "".
func within(path string, folders ...string) string {
	for _, folder := range folders {
		if rel, err := filepath.Rel(folder, path); err == nil && filepath.IsLocal(rel) {
			return rel
		}
	}
	return ""
}

// errChanged is a file another program wrote between the read and the write.
var errChanged = errors.New("changed while this command ran; run it again")

// staged is a new file that waits beside the one it will replace. Every file of a run is staged before any is renamed into
// place, so that one that cannot be written leaves all of them as they were.
type staged struct {
	to      file
	root    *os.Root
	temp    string   // relative to the folder
	folders []string // made on the way to the config folder, outermost first
	inner   []string // made inside it, relative to it, outermost first
	old     content
	renamed bool
}

// stage writes data to a new file beside the one old was read from, with the old file's owner, group and mode (0600 for a
// new one: agent configs can hold keys). On an error it leaves nothing behind.
func (f file) stage(old content, data []byte) (*staged, error) {
	s := &staged{to: f, old: old}
	if err := s.write(data); err != nil {
		s.discard()
		return nil, err
	}
	return s, nil
}

func (s *staged) write(data []byte) (err error) {
	if s.folders, err = makeFolders(s.to.folder, os.Stat, os.Mkdir); err != nil {
		return fmt.Errorf("make %s: %w", s.to.folder, err)
	}
	if s.root, err = openFolder(s.to.folder); err != nil {
		return err
	}
	dir := filepath.Dir(s.old.target)
	if s.inner, err = makeFolders(dir, s.root.Stat, s.root.Mkdir); err != nil {
		return fmt.Errorf("make the folder of %s inside %s: %w", s.to.path(), s.to.folder, err)
	}
	temp := filepath.Join(dir, ".frostline-"+rand.Text()+".tmp")
	out, err := s.root.OpenFile(temp, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
	if err != nil {
		return fmt.Errorf("write beside %s: %w", s.to.path(), err)
	}
	s.temp = temp
	_, err = out.Write(data)
	if err = errors.Join(err, keepOwner(out, s.old), out.Chmod(s.old.mode), out.Sync(), out.Close()); err != nil {
		return fmt.Errorf("write beside %s: %w", s.to.path(), err)
	}
	return nil
}

// keepOwner gives the new file the owner and group of the one it will replace. A file that cannot have them does not
// replace it: its owner might no longer be able to read their own config.
func keepOwner(out *os.File, old content) error {
	if !old.exists {
		return nil
	}
	info, err := out.Stat()
	if err != nil {
		return fmt.Errorf("read the new file's owner: %w", err)
	}
	if now, ok := info.Sys().(*syscall.Stat_t); ok && now.Uid == old.uid && now.Gid == old.gid {
		return nil
	}
	if err := out.Chown(int(old.uid), int(old.gid)); err != nil {
		return fmt.Errorf("cannot keep its owner and group (%d:%d): %w", old.uid, old.gid, err)
	}
	return nil
}

// makeFolders makes dir and its missing parents (0700) and returns the ones it made, outermost first, also on an error.
func makeFolders(dir string, stat func(string) (fs.FileInfo, error), mkdir func(string, fs.FileMode) error) ([]string, error) {
	var missing []string
	for at := dir; at != filepath.Dir(at); at = filepath.Dir(at) {
		_, err := stat(at)
		if err == nil {
			break
		}
		if !errors.Is(err, fs.ErrNotExist) {
			return nil, fmt.Errorf("look for %s: %w", at, err)
		}
		missing = append(missing, at)
	}
	var made []string
	for _, at := range slices.Backward(missing) {
		switch err := mkdir(at, 0o700); {
		case err == nil:
			made = append(made, at)
		case !errors.Is(err, fs.ErrExist):
			return made, fmt.Errorf("make %s: %w", at, err)
		}
	}
	return made, nil
}

// unchanged fails when the file no longer holds what the new one was made from.
func (s *staged) unchanged() error {
	now, err := s.to.read()
	if err != nil {
		return err
	}
	if now.exists != s.old.exists || now.target != s.old.target || !bytes.Equal(now.data, s.old.data) {
		return fmt.Errorf("%s %w", s.to.path(), errChanged)
	}
	return nil
}

// commit renames the new file over the old one, unless that changed in the meantime.
func (s *staged) commit() error {
	if err := s.unchanged(); err != nil {
		return err
	}
	if err := s.root.Rename(s.temp, s.old.target); err != nil {
		return fmt.Errorf("replace %s: %w", s.to.path(), err)
	}
	s.renamed = true
	return nil
}

// discard closes the staged file. One that was not renamed is removed, with the folders made for it that are still empty.
func (s *staged) discard() {
	if s.root != nil {
		if !s.renamed {
			if s.temp != "" {
				_ = s.root.Remove(s.temp)
			}
			for _, dir := range slices.Backward(s.inner) {
				_ = s.root.Remove(dir) // fails, as it should, when something is in it
			}
		}
		_ = s.root.Close()
	}
	if !s.renamed {
		for _, dir := range slices.Backward(s.folders) {
			_ = os.Remove(dir)
		}
	}
}

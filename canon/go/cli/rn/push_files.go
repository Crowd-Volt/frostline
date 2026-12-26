package rn

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
)

// treeEntry is one entry under a folder: its path from there, and its own type (a link is a link).
type treeEntry struct {
	info fs.FileInfo
	rel  string
}

// walkTree lists everything under root, parents first, without following links. A root that is a file has nothing under it.
func walkTree(root string) ([]treeEntry, error) {
	var found []treeEntry
	err := hostWalk(root, func(path string, entry fs.DirEntry, err error) error {
		if err != nil || path == root {
			return err
		}
		info, err := entry.Info()
		if err != nil {
			return err //nolint:wrapcheck // wrapped below
		}
		rel, err := filepath.Rel(root, path)
		found = append(found, treeEntry{rel: rel, info: info})
		return err //nolint:wrapcheck // wrapped below
	})
	if err != nil {
		return nil, fmt.Errorf("rn push: %w", err)
	}
	return found, nil
}

// copyTree copies src to dst, which must not exist: links stay links, modes are kept.
func copyTree(src, dst string) error {
	entries, err := walkTree(src)
	if err != nil {
		return err
	}
	if err = os.Mkdir(dst, 0o755); err != nil { //nolint:gosec // app bundles are world-readable
		return fmt.Errorf("rn push: %w", err)
	}
	for _, entry := range entries {
		from, to, mode := filepath.Join(src, entry.rel), filepath.Join(dst, entry.rel), entry.info.Mode()
		switch {
		case mode&fs.ModeSymlink != 0:
			var target string
			if target, err = hostReadlink(from); err == nil {
				err = os.Symlink(target, to)
			}
		case mode.IsDir():
			err = os.Mkdir(to, mode.Perm()|0o700) // ours to fill and to remove
		case mode.IsRegular():
			err = copyFile(from, to, mode.Perm()|0o200)
		default:
			err = fmt.Errorf("%s is neither a file, a folder nor a link", from)
		}
		if err != nil {
			return fmt.Errorf("rn push: %w", err)
		}
	}
	return nil
}

// copyFile writes src's bytes to dst with the given mode; an existing dst keeps its own.
func copyFile(src, dst string, mode fs.FileMode) error {
	in, err := hostOpen(src, os.O_RDONLY, 0)
	if err != nil {
		return err //nolint:wrapcheck // the callers wrap
	}
	defer func() { _ = in.Close() }()
	out, err := hostOpen(dst, os.O_WRONLY|os.O_CREATE|os.O_TRUNC, mode)
	if err != nil {
		return err //nolint:wrapcheck // the callers wrap
	}
	_, err = io.Copy(out, in)
	return errors.Join(err, out.Close())
}

func copyOver(src, dst string) error {
	if err := copyFile(src, dst, 0o644); err != nil {
		return fmt.Errorf("rn push: %w", err)
	}
	return nil
}

func removeTree(path string) error {
	if err := os.RemoveAll(path); err != nil {
		return fmt.Errorf("rn push: %w", err)
	}
	return nil
}

func clearFolder(path string) error {
	if err := removeTree(path); err != nil {
		return err
	}
	if err := os.MkdirAll(path, 0o700); err != nil {
		return fmt.Errorf("rn push: %w", err)
	}
	return nil
}

// replaceTries is how often replaceTree gives way to another push that puts its app at the same path.
const replaceTries = 100

// replaceTree puts a copy of src at dst, whole: a reader sees the old tree or the new one. Another push (of another project, or under
// another name: they share no lock) may write the same dst in the same moment: each puts a whole tree there, and the last one stays.
func replaceTree(src, dst string) error {
	if err := os.MkdirAll(filepath.Dir(dst), 0o755); err != nil { //nolint:gosec // the caller's output folder
		return fmt.Errorf("rn push: %w", err)
	}
	hold, err := os.MkdirTemp(filepath.Dir(dst), ".rn-push-")
	if err != nil {
		return fmt.Errorf("rn push: %w", err)
	}
	defer func() { _ = os.RemoveAll(hold) }()
	fresh := filepath.Join(hold, "new")
	err = copyTree(src, fresh)
	if err != nil {
		return err
	}
	for try := range replaceTries {
		if err = os.Rename(dst, filepath.Join(hold, fmt.Sprintf("old%d", try))); err != nil && !errors.Is(err, fs.ErrNotExist) {
			break
		}
		if err = os.Rename(fresh, dst); err == nil || !errors.Is(err, fs.ErrExist) { // ErrExist: the other push put its own there since
			break
		}
	}
	if err != nil {
		return fmt.Errorf("rn push: %w", err)
	}
	return nil
}

// leading is the first n bytes of a file, or all of a shorter one.
func leading(path string, n int) ([]byte, error) {
	f, err := hostOpen(path, os.O_RDONLY, 0)
	if err != nil {
		return nil, fmt.Errorf("rn push: %w", err)
	}
	defer func() { _ = f.Close() }()
	head := make([]byte, n)
	got, err := io.ReadFull(f, head)
	if err != nil && !errors.Is(err, io.ErrUnexpectedEOF) && !errors.Is(err, io.EOF) {
		return nil, fmt.Errorf("rn push: %s: %w", path, err)
	}
	return head[:got], nil
}

// machoMagics are the first four bytes of a Mach-O image: thin in both byte orders, 32 and 64 bit, and fat.
var machoMagics = [][]byte{
	{0xfe, 0xed, 0xfa, 0xce}, {0xce, 0xfa, 0xed, 0xfe}, {0xfe, 0xed, 0xfa, 0xcf}, {0xcf, 0xfa, 0xed, 0xfe},
	{0xca, 0xfe, 0xba, 0xbe}, {0xbe, 0xba, 0xfe, 0xca}, {0xca, 0xfe, 0xba, 0xbf}, {0xbf, 0xba, 0xfe, 0xca},
}

func isMacho(path string) bool {
	head, err := leading(path, 4)
	if err != nil {
		return false
	}
	for _, magic := range machoMagics {
		if bytes.Equal(head, magic) {
			return true
		}
	}
	return false
}

// restoreModes makes every Mach-O image executable again: an artifact archive may drop the execute bits.
func restoreModes(app string) error {
	entries, err := walkTree(app)
	if err != nil {
		return err
	}
	for _, entry := range entries {
		path := filepath.Join(app, entry.rel)
		if !entry.info.Mode().IsRegular() || entry.info.Mode()&0o111 != 0 || !isMacho(path) {
			continue
		}
		if err = os.Chmod(path, 0o755); err != nil { //nolint:gosec // an app's executable
			return fmt.Errorf("rn push: %w", err)
		}
	}
	return nil
}

// protectedFiles is what a JavaScript change must leave alone, path to digest: Mach-O images, Info.plist files, code
// signatures and links.
func protectedFiles(app string) (map[string]string, error) {
	entries, err := walkTree(app)
	if err != nil {
		return nil, err
	}
	found := map[string]string{}
	for _, entry := range entries {
		path := filepath.Join(app, entry.rel)
		if entry.info.Mode()&fs.ModeSymlink != 0 {
			target, lerr := hostReadlink(path)
			if lerr != nil {
				return nil, fmt.Errorf("rn push: %w", lerr)
			}
			found[entry.rel] = "-> " + target
			continue
		}
		if !entry.info.Mode().IsRegular() || (!isSigned(entry.rel) && !isMacho(path)) {
			continue
		}
		data, rerr := hostReadFile(path)
		if rerr != nil {
			return nil, fmt.Errorf("rn push: %w", rerr)
		}
		sum := sha256.Sum256(data)
		found[entry.rel] = hex.EncodeToString(sum[:])
	}
	return found, nil
}

func isSigned(rel string) bool {
	name := strings.ToLower(filepath.Base(rel))
	return name == "info.plist" || name == "embedded.mobileprovision" || strings.Contains("/"+strings.ToLower(rel), "/_codesignature/")
}

func sameProtected(a, b map[string]string) bool {
	if len(a) != len(b) {
		return false
	}
	for path, sum := range a {
		if other, present := b[path]; !present || other != sum {
			return false
		}
	}
	return true
}

package callerio

import (
	"archive/tar"
	"context"
	"crypto/rand"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
)

var errArtifactSize = errors.New("artifact descriptor does not match its declared size")

// WriteFile installs a complete regular artifact at path as the caller.
func WriteFile(ctx context.Context, path string, source *os.File, size int64, mode os.FileMode) error {
	info, err := source.Stat()
	if err != nil {
		return fmt.Errorf("stat artifact: %w", err)
	}
	if !info.Mode().IsRegular() || info.Size() != size || size > MaxTreeBytes {
		return errArtifactSize
	}
	root, err := openOutputRoot(filepath.Dir(path), false)
	if err != nil {
		return fmt.Errorf("open output parent: %w", err)
	}
	defer func() { _ = root.Close() }()
	return replaceFile(ctx, root, filepath.Base(path), io.NewSectionReader(source, 0, size), size, mode)
}

func replaceFile(ctx context.Context, root *os.Root, name string, source io.Reader, size int64, mode os.FileMode) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	temp := ".frostline-" + rand.Text()
	perm := os.FileMode(0o666)
	if mode&0o111 != 0 {
		perm |= 0o111
	}
	file, err := root.OpenFile(temp, os.O_WRONLY|os.O_CREATE|os.O_EXCL, perm)
	if err != nil {
		return fmt.Errorf("create output temporary file: %w", err)
	}
	defer func() { _ = root.Remove(temp) }()
	_, copyErr := io.CopyN(file, contextReader{ctx: ctx, reader: source}, size)
	if err := errors.Join(copyErr, file.Close(), ctx.Err()); err != nil {
		return fmt.Errorf("write artifact: %w", err)
	}
	if err := root.Rename(temp, name); err != nil {
		return fmt.Errorf("install artifact: %w", err)
	}
	return nil
}

// WriteDir publishes a bounded tar beneath the caller's chosen directory.
func WriteDir(ctx context.Context, path string, source *os.File, size int64) error {
	return writeDir(ctx, path, source, size, true, nil)
}

// writeDir returns with the files written; with disk set, once the disk has them too (syncOutput).
func writeDir(ctx context.Context, path string, source *os.File, size int64, allowLinks bool, disk func(*os.File, bool) error) error {
	info, err := source.Stat()
	if err != nil {
		return fmt.Errorf("stat directory artifact: %w", err)
	}
	if !info.Mode().IsRegular() || info.Size() != size || size > MaxTreeBytes {
		return errArtifactSize
	}
	if framingErr := checkTarFraming(ctx, source, size); framingErr != nil {
		return framingErr
	}
	entries, paths, err := planArchive(ctx, source, size, size, allowLinks)
	if err != nil {
		return err
	}
	there := standing(path)
	root, err := openOutputRoot(path, true)
	if err != nil {
		return fmt.Errorf("open artifact destination: %w", err)
	}
	defer func() { _ = root.Close() }()
	for _, entry := range entries {
		if entry.header.Typeflag == tar.TypeSymlink {
			if err := validateArchiveLink(root, paths, entry); err != nil {
				return err
			}
		}
	}
	var problems []error
	for _, links := range []bool{false, true} {
		for _, entry := range entries {
			if (entry.header.Typeflag == tar.TypeSymlink) != links || (links && len(problems) != 0) {
				continue
			}
			if err := ctx.Err(); err != nil {
				return err
			}
			data := io.NewSectionReader(source, entry.offset, entry.header.Size)
			if err := publishEntry(ctx, root, data, entry.header, entry.name); err != nil {
				problems = append(problems, fmt.Errorf("%s: %w", entry.name, err))
			}
		}
	}
	if len(problems) > 0 {
		return fmt.Errorf("could not copy back %d item(s): %w", len(problems), errors.Join(problems...))
	}
	if disk != nil {
		return syncOutput(ctx, root, path, there, entries, disk)
	}
	return nil
}

var errArtifactPath = errors.New("invalid artifact path")

func checkRelative(name string) error {
	if !validArchiveName(name) || !filepath.IsLocal(name) || name == "." || filepath.Clean(name) != name || strings.Count(name, "/")+1 > MaxTreeDepth {
		return fmt.Errorf("%w: %q", errArtifactPath, name)
	}
	for component := range strings.SplitSeq(name, "/") {
		if len(component) > 255 {
			return fmt.Errorf("%w: overlong component in %q", errArtifactPath, name)
		}
	}
	return nil
}

func publishEntry(ctx context.Context, root *os.Root, reader io.Reader, header *tar.Header, name string) error {
	switch header.Typeflag {
	case tar.TypeDir:
		dir, err := openDirectory(root, name, true)
		if err != nil {
			return fmt.Errorf("create artifact folder: %w", err)
		}
		return dir.Close()
	case tar.TypeSymlink:
		parent, err := openDirectory(root, filepath.Dir(name), true)
		if err != nil {
			return err
		}
		defer func() { _ = parent.Close() }()
		temp := ".frostline-" + rand.Text()
		if linkErr := parent.Symlink(header.Linkname, temp); linkErr != nil {
			return linkErr
		}
		defer func() { _ = parent.Remove(temp) }()
		return parent.Rename(temp, filepath.Base(name))
	case tar.TypeReg:
		parent, err := openDirectory(root, filepath.Dir(name), true)
		if err != nil {
			return err
		}
		defer func() { _ = parent.Close() }()
		mode := os.FileMode(header.Mode & 0o777) // #nosec G115 -- mask limits permission bits
		return replaceFile(ctx, parent, filepath.Base(name), reader, header.Size, mode)
	default:
		return fmt.Errorf("%w: invalid tar entry type for %q", errArtifactPath, name)
	}
}

func openOutputRoot(path string, create bool) (*os.Root, error) {
	absolute, err := filepath.Abs(path)
	if err != nil {
		return nil, err
	}
	root, err := os.OpenRoot("/")
	if err != nil {
		return nil, err
	}
	defer func() { _ = root.Close() }()
	relative, err := filepath.Rel("/", absolute)
	if err != nil {
		return nil, err
	}
	return openDirectory(root, relative, create)
}

// Walk one component at a time. Match the unopened entry against the pinned
// directory before using it, so a symlink substitution during open is refused.
func openDirectory(root *os.Root, path string, create bool) (*os.Root, error) {
	current, err := root.OpenRoot(".")
	if err != nil {
		return nil, err
	}
	if path == "." {
		return current, nil
	}
	for part := range strings.SplitSeq(path, "/") {
		next, openErr := openChild(current, part, create)
		_ = current.Close()
		if openErr != nil {
			return nil, openErr
		}
		current = next
	}
	return current, nil
}

func openChild(parent *os.Root, name string, create bool) (*os.Root, error) {
	entry, err := parent.Lstat(name)
	if create && errors.Is(err, os.ErrNotExist) {
		if mkdirErr := parent.Mkdir(name, 0o777); mkdirErr != nil && !errors.Is(mkdirErr, os.ErrExist) { // #nosec G301 -- caller umask controls publication
			return nil, mkdirErr
		}
		entry, err = parent.Lstat(name)
	}
	if err != nil {
		return nil, err
	}
	if entry == nil || !entry.IsDir() {
		return nil, fmt.Errorf("%w: %q must be a directory", errArtifactPath, name)
	}
	child, err := parent.OpenRoot(name)
	if err != nil {
		return nil, err
	}
	actual, err := child.Stat(".")
	if err != nil || !os.SameFile(entry, actual) {
		_ = child.Close()
		return nil, fmt.Errorf("%w: directory changed while opening %q", errArtifactPath, name)
	}
	return child, nil
}

func checkLink(name, target string) error {
	if target == "" || filepath.IsAbs(target) || !filepath.IsLocal(filepath.Join(filepath.Dir(name), target)) {
		return fmt.Errorf("%w: link %q points outside the tree", errArtifactPath, name)
	}
	return nil
}

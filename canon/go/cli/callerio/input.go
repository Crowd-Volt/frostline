// Package callerio reads and writes transferred files with the caller's credentials.
package callerio

import (
	"archive/tar"
	"context"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"time"
)

// The limits of a tree the caller hands over: its bytes, its entries and its depth (a folder sent, an archive scanned).
const (
	MaxTreeBytes   = 4 << 30
	MaxTreeEntries = 50_000
	MaxTreeDepth   = 32
)

var (
	errUnsafeTree = errors.New("refusing to copy the home directory or one of its parents")
	errInputLimit = errors.New("input exceeds the archive limit")
	errInputType  = errors.New("input must be a regular file or directory")
)

// OpenFile opens a regular input read-only. Nonblocking open prevents a
// substituted FIFO from blocking the caller before the descriptor can be checked.
func OpenFile(ctx context.Context, path string) (*os.File, error) {
	return openRegular(ctx, path, os.OpenFile)
}

func openRegular(ctx context.Context, path string, open func(string, int, os.FileMode) (*os.File, error)) (*os.File, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	file, err := open(path, os.O_RDONLY|syscall.O_NONBLOCK|syscall.O_NOFOLLOW, 0)
	if err != nil {
		return nil, fmt.Errorf("open input %q: %w", path, err)
	}
	info, err := file.Stat()
	if err != nil {
		_ = file.Close()
		return nil, fmt.Errorf("stat input %q: %w", path, err)
	}
	if !info.Mode().IsRegular() {
		_ = file.Close()
		return nil, fmt.Errorf("%w: %q", errInputType, path)
	}
	return file, nil
}

// Snapshot packs a directory into a private, anonymous, read-only descriptor.
// Archive names are relative to the transferred directory.
func Snapshot(ctx context.Context, path, home string, strict bool) (*os.File, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	path, err := canonical(path)
	if err != nil {
		return nil, err
	}
	if strict {
		if treeErr := checkTree(path, home); treeErr != nil {
			return nil, treeErr
		}
	}
	root, err := openOutputRoot(path, false)
	if err != nil {
		return nil, fmt.Errorf("open input tree: %w", err)
	}
	defer func() { _ = root.Close() }()
	tmp, err := os.CreateTemp("", "frostline-input-*.tar")
	if err != nil {
		return nil, fmt.Errorf("create input archive: %w", err)
	}
	defer func() { _ = os.Remove(tmp.Name()) }()
	reader, err := OpenFile(ctx, tmp.Name())
	if err != nil {
		_ = tmp.Close()
		return nil, err
	}
	before, writeStatErr := tmp.Stat()
	after, readStatErr := reader.Stat()
	unlinkErr := os.Remove(tmp.Name())
	if statErr := errors.Join(writeStatErr, readStatErr, unlinkErr); statErr != nil || !os.SameFile(before, after) {
		_ = tmp.Close()
		_ = reader.Close()
		return nil, errors.Join(errInputType, statErr)
	}
	writer := tar.NewWriter(&budgetWriter{target: tmp, remaining: MaxTreeBytes})
	walkErr := archiveTree(ctx, root, writer, strict)
	closeErr := errors.Join(writer.Close(), tmp.Close())
	if err := errors.Join(walkErr, closeErr); err != nil {
		_ = reader.Close()
		return nil, fmt.Errorf("archive input tree: %w", err)
	}
	return reader, nil
}

func canonical(path string) (string, error) {
	resolved, err := filepath.EvalSymlinks(path)
	if err != nil {
		return "", fmt.Errorf("resolve %q: %w", path, err)
	}
	return filepath.Abs(resolved)
}

func checkTree(path, home string) error {
	if path == "/" {
		return errUnsafeTree
	}
	if home == "" {
		return nil
	}
	resolved, err := canonical(home)
	if err != nil {
		return err
	}
	for current := resolved; current != "/"; current = filepath.Dir(current) {
		if current == path {
			return errUnsafeTree
		}
	}
	return nil
}

type budgetWriter struct {
	target    io.Writer
	remaining int64
}

func (w *budgetWriter) Write(data []byte) (int, error) {
	if int64(len(data)) > w.remaining {
		return 0, errInputLimit
	}
	n, err := w.target.Write(data)
	w.remaining -= int64(n)
	return n, err
}

func archiveTree(ctx context.Context, root *os.Root, writer *tar.Writer, strict bool) error {
	count := 0
	return fs.WalkDir(root.FS(), ".", func(name string, entry fs.DirEntry, walkErr error) error {
		if walkErr != nil {
			return walkErr
		}
		if err := ctx.Err(); err != nil {
			return err
		}
		if name == "." {
			return nil
		}
		count++
		if count > MaxTreeEntries || strings.Count(name, "/")+1 > MaxTreeDepth {
			return errInputLimit
		}
		if entry.Type()&os.ModeSymlink != 0 {
			target, err := root.Readlink(name)
			if err != nil {
				return err
			}
			if linkErr := checkLink(name, target); linkErr != nil {
				return linkRefusal(ctx, name, linkErr)
			}
			if _, statErr := root.Stat(name); statErr != nil && !errors.Is(statErr, os.ErrNotExist) {
				return fmt.Errorf("verify input link %q: %w", name, statErr)
			}
			return writer.WriteHeader(&tar.Header{Name: name, Linkname: target, Typeflag: tar.TypeSymlink, Format: tar.FormatPAX})
		}
		if !entry.IsDir() && !entry.Type().IsRegular() {
			return fmt.Errorf("%w: %q", errInputType, name)
		}
		info, err := entry.Info()
		if err != nil {
			return err
		}
		if info.Mode().IsRegular() {
			return archiveFile(ctx, root, writer, name, strict)
		}
		header := &tar.Header{Name: name + "/", Typeflag: tar.TypeDir, Mode: int64(info.Mode().Perm()), Format: tar.FormatPAX}
		return writer.WriteHeader(header)
	})
}

func archiveFile(ctx context.Context, root *os.Root, writer *tar.Writer, name string, strict bool) error {
	file, err := openRegular(ctx, name, root.OpenFile)
	if err != nil {
		return err
	}
	defer func() { _ = file.Close() }()
	info, err := file.Stat()
	if err != nil {
		return err
	}
	if strict && info.Mode().Perm() == 0o600 {
		return privateRefusal(ctx, name)
	}
	// The date in whole seconds: a part of one would cost every file a record of its own in the archive.
	header := &tar.Header{Name: name, Typeflag: tar.TypeReg, Mode: int64(info.Mode().Perm()), Size: info.Size(), ModTime: info.ModTime().Truncate(time.Second), Format: tar.FormatPAX}
	if headerErr := writer.WriteHeader(header); headerErr != nil {
		return headerErr
	}
	_, err = io.CopyN(writer, contextReader{ctx: ctx, reader: file}, info.Size())
	return err
}

type contextReader struct {
	ctx    context.Context
	reader io.Reader
}

func (r contextReader) Read(data []byte) (int, error) {
	if err := r.ctx.Err(); err != nil {
		return 0, err
	}
	return r.reader.Read(data)
}

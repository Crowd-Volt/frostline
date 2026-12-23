package rn

import (
	"io/fs"
	"os"
	"path/filepath"
)

// The host files rn push reads and writes go through these: the caller's own project, the release build a Mac made, the
// exporter's output and the push's cache. None of them is a device's.

func hostOpen(path string, flag int, perm os.FileMode) (*os.File, error) {
	return os.OpenFile(path, flag, perm) //nolint:gosec,wrapcheck // the caller's own files; the callers wrap
}

func hostOpenRoot(path string) (*os.Root, error) {
	return os.OpenRoot(path) //nolint:wrapcheck // the caller names it
}

func hostReadFile(path string) ([]byte, error) {
	return os.ReadFile(path) //nolint:gosec,wrapcheck // as above
}

func hostReadDir(path string) ([]os.DirEntry, error) {
	return os.ReadDir(path) //nolint:wrapcheck // as above
}

func hostReadlink(path string) (string, error) {
	return os.Readlink(path) //nolint:wrapcheck // as above
}

// hostGlob is filepath.Glob; a bad pattern finds nothing (the patterns are this package's own).
func hostGlob(pattern string) []string {
	found, _ := filepath.Glob(pattern)
	return found
}

func hostWalk(root string, fn fs.WalkDirFunc) error {
	return filepath.WalkDir(root, fn) //nolint:wrapcheck // as above
}

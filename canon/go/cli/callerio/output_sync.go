package callerio

import (
	"archive/tar"
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
)

// syncers is how many files of a recording are brought to the disk at once: they share the disk's flushes.
const syncers = 16

// toDisk waits until the disk has a file, or a folder's list of names. On a Mac a file's fsync only hands it to the drive, and the
// folders, which come last, make the drive write down all it was handed.
func toDisk(file *os.File, folder bool) error {
	if !folder {
		for {
			if err := syscall.Fsync(int(file.Fd())); !errors.Is(err, syscall.EINTR) {
				return err
			}
		}
	}
	err := file.Sync()
	if errors.Is(err, syscall.EINVAL) || errors.Is(err, syscall.ENOTSUP) || errors.Is(err, syscall.ENOTTY) {
		return nil // a file system that syncs no folders: there is nothing more to ask of it
	}
	return err
}

// standing is the deepest folder of path that is there.
func standing(path string) string {
	for {
		if _, err := os.Lstat(path); err == nil || path == filepath.Dir(path) {
			return path
		}
		path = filepath.Dir(path)
	}
}

// syncOutput waits until the disk has what writeDir wrote beneath path: each file, then each folder that got a name, up to the folder
// above the first one that was made (there is what stood before).
func syncOutput(ctx context.Context, root *os.Root, path, there string, entries []archiveEntry, disk func(*os.File, bool) error) error {
	var files []string
	within := map[string]bool{".": true}
	for _, entry := range entries {
		folder := filepath.Dir(entry.name)
		if entry.header.Typeflag == tar.TypeDir {
			folder = entry.name
		} else {
			files = append(files, entry.name)
		}
		for ; !within[folder]; folder = filepath.Dir(folder) {
			within[folder] = true
		}
	}
	one := func(file *os.File, openErr error, name string, folder bool) error {
		if openErr != nil {
			return fmt.Errorf("bring %s to the disk: %w", name, openErr)
		}
		defer func() { _ = file.Close() }()
		if err := disk(file, folder); err != nil {
			return fmt.Errorf("bring %s to the disk: %w", name, err)
		}
		return nil
	}
	var group sync.WaitGroup
	var next atomic.Int64
	failed := make([]error, syncers)
	for w := range failed {
		group.Go(func() {
			for i := int(next.Add(1)) - 1; i < len(files) && failed[w] == nil && ctx.Err() == nil; i = int(next.Add(1)) - 1 {
				file, err := root.OpenFile(files[i], os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
				failed[w] = one(file, err, files[i], false)
			}
		})
	}
	group.Wait()
	if cause := context.Cause(ctx); cause != nil {
		return cause
	}
	if err := errors.Join(failed...); err != nil {
		return err
	}
	folders := make([]string, 0, len(within))
	for folder := range within {
		folders = append(folders, folder)
	}
	slices.SortFunc(folders, func(a, b string) int { return strings.Compare(b, a) }) // a folder after what it holds
	for _, folder := range folders {
		file, err := root.Open(folder)
		if syncErr := one(file, err, filepath.Join(path, folder), true); syncErr != nil {
			return syncErr
		}
	}
	for above := filepath.Dir(path); ; above = filepath.Dir(above) {
		file, err := os.Open(above) //nolint:gosec // a folder above the caller's own output
		if syncErr := one(file, err, above, true); syncErr != nil || len(above) <= len(there) {
			return syncErr
		}
	}
}

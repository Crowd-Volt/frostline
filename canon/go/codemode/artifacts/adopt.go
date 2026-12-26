package artifacts

import (
	"errors"
	"io"
	"os"
	"path/filepath"
	"sort"

	"golang.org/x/sys/unix"

	"frostline/codemode/runjson"
)

// maxAdopt bounds one recording that is read whole.
const maxAdopt = 256 << 20

// OfRun are the ids of the recordings one run kept in the caller's own store, oldest first.
func OfRun(root, run string) ([]string, error) {
	directory, err := Catalog(root, false)
	if err != nil {
		return nil, err
	}
	all, err := entries(directory)
	if err != nil {
		return nil, err
	}
	own := make([]runjson.Object, 0, 8)
	for _, item := range all {
		if item["run"] == run && item["kind"] == "recording" {
			own = append(own, item)
		}
	}
	sort.SliceStable(own, func(i, j int) bool {
		a, _ := own[i]["created"].(string)
		b, _ := own[j]["created"].(string)
		return a < b
	})
	ids := make([]string, len(own))
	for i, item := range own {
		ids[i], _ = item["id"].(string)
	}
	return ids, nil
}

// Take reads a recording whole and takes it out of the caller's own store: whoever asked keeps it from now on, and the store's room and
// count are for what scripts keep. It is gone from the store only once it was read.
func Take(root, id string) ([]byte, error) {
	data, err := Whole(root, id)
	if err != nil {
		return nil, err
	}
	directory, err := Catalog(root, false)
	if err != nil {
		return nil, err
	}
	lock, err := unix.Open(filepath.Join(directory, ".lock"), unix.O_RDWR|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return nil, &os.PathError{Op: "open", Path: filepath.Join(directory, ".lock"), Err: err}
	}
	defer closeFD(lock)
	if err = unix.Flock(lock, unix.LOCK_EX); err != nil {
		return nil, &os.PathError{Op: "flock", Path: filepath.Join(directory, ".lock"), Err: err}
	}
	entry, err := openPath(directory, []string{id}, openDir)
	if err != nil {
		return nil, notFound()
	}
	defer closeFD(entry)
	// In one step out of every list: a list never meets half of it.
	gone := ".gone-" + id
	if err := os.Rename(filepath.Join(directory, id), filepath.Join(directory, gone)); err != nil {
		return nil, err //nolint:wrapcheck // the OS's own error
	}
	for _, name := range []string{"handle.json", "data"} {
		if err := unix.Unlinkat(entry, name, 0); err != nil && !errors.Is(err, unix.ENOENT) {
			return nil, &os.PathError{Op: "remove", Path: name, Err: err}
		}
	}
	if err := unix.Rmdir(filepath.Join(directory, gone)); err != nil {
		return nil, &os.PathError{Op: "remove", Path: gone, Err: err}
	}
	return data, nil
}

// Whole reads a recording of the caller's own store whole.
func Whole(root, id string) ([]byte, error) {
	directory, err := Catalog(root, false)
	if err != nil {
		return nil, err
	}
	item, err := handle(directory, id)
	if err != nil {
		return nil, err
	}
	size, _ := runjson.Int(item["bytes"])
	if item["kind"] != "recording" || size > maxAdopt {
		return nil, refuse("usage", "this is not a recording that can be compared")
	}
	fd, err := openPath(directory, []string{id, "data"}, openFile)
	if err != nil {
		return nil, notFound()
	}
	file := os.NewFile(uintptr(fd), "recording") // #nosec G115 -- a descriptor the kernel just gave
	defer func() { _ = file.Close() }()
	if !isRegular(fd) {
		return nil, notFound()
	}
	data, err := io.ReadAll(io.LimitReader(file, size+1))
	if err != nil {
		return nil, &os.PathError{Op: "read", Path: "data", Err: err}
	}
	if int64(len(data)) != size {
		return nil, refuse("changed", "the recording is not as long as when it was kept")
	}
	return data, nil
}

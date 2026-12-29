package main

import (
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"sort"
	"syscall"
)

// Bounds of the run files the app or the device can write that the worker reads (#2605): a launcher's stdout is a few lines,
// read whole; an app's stdout is whatever the app printed, and only its first 64 KiB are read (#2631: the run's path is its
// first line).
const (
	launchStdoutMax = 4 << 20
	appStdoutCut    = 64 << 10
)

// readGuestFile reads path, a run file the app or the device can write, by openRegular's rules (no link at its name or a
// second link to it, a regular file of the service user on its folder's filesystem, opened without waiting, so a FIFO is
// refused, never waited on), at most limit bytes: a larger file is refused, not cut short (#2605).
func readGuestFile(path string, limit int64) ([]byte, error) {
	fd, err := openRegular(path, syscall.O_RDONLY)
	return readBounded(fd, err, filepath.Base(path), limit)
}

// readGuestFileAt is readGuestFile for NAME in the folder DFD is open on (openGuestFolder).
func readGuestFileAt(dfd int, name string, limit int64) ([]byte, error) {
	fd, err := openRegularAt(dfd, name, syscall.O_RDONLY)
	return readBounded(fd, err, name, limit)
}

func readBounded(fd int, err error, name string, limit int64) ([]byte, error) {
	if err != nil {
		return nil, fmt.Errorf("%s: %w", name, err)
	}
	f := os.NewFile(uintptr(fd), name)
	defer func() { _ = f.Close() }()
	b, err := io.ReadAll(io.LimitReader(f, limit+1))
	if err != nil {
		return nil, fmt.Errorf("%s: %w", name, err)
	}
	if int64(len(b)) > limit {
		return nil, fmt.Errorf("%s is over %d bytes", name, limit)
	}
	return b, nil
}

// guestFolderNames lists the folder DFD is open on (openGuestFolder), by that descriptor, never by its path again.
func guestFolderNames(dfd int) ([]string, error) {
	dup, err := syscall.Dup(dfd)
	if err != nil {
		return nil, err
	}
	dir := os.NewFile(uintptr(dup), ".")
	defer func() { _ = dir.Close() }()
	if _, err := dir.Seek(0, io.SeekStart); err != nil {
		return nil, err
	}
	return dir.Readdirnames(-1)
}

// guestFolderNamesCapped is guestFolderNames, sorted, for at most limit names: a guest may fill its folder.
func guestFolderNamesCapped(dfd, limit int) []string {
	dup, err := syscall.Dup(dfd)
	if err != nil {
		return nil
	}
	dir := os.NewFile(uintptr(dup), ".")
	defer func() { _ = dir.Close() }()
	if _, err := dir.Seek(0, io.SeekStart); err != nil || limit <= 0 {
		return nil
	}
	names, _ := dir.Readdirnames(limit)
	sort.Strings(names)
	return names
}

// openGuestFolderAt opens the folder REL beneath the folder DFD is open on, with no link followed at any component.
func openGuestFolderAt(dfd int, rel string) (int, error) {
	return openat2(dfd, rel, syscall.O_RDONLY|syscall.O_DIRECTORY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC,
		resolveBeneath|resolveNoSymlinks|resolveNoMagiclinks|resolveNoXdev)
}

// openGuestFolder opens the folder at path for listing and *at calls: a folder of the service user. Beneath the state root every
// component is checked, as the Python readers do (frostline_runs.open_guest_dir): none may be a link. For a path elsewhere this holds
// for the last component. The state root's own path may hold links.
func openGuestFolder(path string) (int, error) {
	dir, name := filepath.Split(path)
	if name == "" || name == "." || name == ".." {
		return -1, errors.New("not a single path component")
	}
	if state := os.Getenv("FROSTLINE_STATE"); filepath.IsAbs(state) {
		if below, err := filepath.Rel(state, path); err == nil && filepath.IsLocal(below) {
			dir, name = state, below
		}
	}
	pfd, err := syscall.Open(filepath.Clean(dir), oPath|syscall.O_DIRECTORY|syscall.O_CLOEXEC, 0)
	if err != nil {
		return -1, err
	}
	defer func() { _ = syscall.Close(pfd) }()
	fd, err := openat2(pfd, name, syscall.O_RDONLY|syscall.O_DIRECTORY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC,
		resolveBeneath|resolveNoSymlinks|resolveNoMagiclinks)
	if err != nil {
		return -1, err
	}
	var st syscall.Stat_t
	if err := syscall.Fstat(fd, &st); err != nil || int(st.Uid) != guestUID() {
		_ = syscall.Close(fd)
		return -1, errors.New("a folder of another owner")
	}
	return fd, nil
}

// statBeneath stats NAME in the folder DFD is open on without opening it for I/O: a link is not followed but refused, a FIFO
// is never waited on.
func statBeneath(dfd int, name string, st *syscall.Stat_t) error {
	node, err := openat2(dfd, name, oPath|syscall.O_NOFOLLOW|syscall.O_CLOEXEC,
		resolveBeneath|resolveNoSymlinks|resolveNoMagiclinks|resolveNoXdev)
	if err != nil {
		return err
	}
	defer func() { _ = syscall.Close(node) }()
	return syscall.Fstat(node, st)
}

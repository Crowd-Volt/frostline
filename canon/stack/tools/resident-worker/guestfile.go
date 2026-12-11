package main

import (
	"fmt"
	"io"
	"os"
	"path/filepath"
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
	if err != nil {
		return nil, fmt.Errorf("%s: %w", filepath.Base(path), err)
	}
	f := os.NewFile(uintptr(fd), path)
	defer func() { _ = f.Close() }()
	b, err := io.ReadAll(io.LimitReader(f, limit+1))
	if err != nil {
		return nil, fmt.Errorf("%s: %w", filepath.Base(path), err)
	}
	if int64(len(b)) > limit {
		return nil, fmt.Errorf("%s is over %d bytes", filepath.Base(path), limit)
	}
	return b, nil
}

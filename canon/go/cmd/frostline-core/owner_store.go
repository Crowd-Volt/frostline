package main

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"syscall"

	"frostline/adapters/hostfacts"
	"frostline/adapters/sqlite"
)

// stateStorePath is the core's one SQLite store (the tap journal, sessions), under the host-only directory nsguard
// hides from every device tree. The file keeps its first name so an upgrade opens the same database.
func stateStorePath(state string, uid uint32) (string, error) {
	directory := filepath.Join(state, "control-socket")
	if err := os.Mkdir(directory, 0o700); err != nil && !errors.Is(err, os.ErrExist) {
		return "", fmt.Errorf("create control directory: %w", err)
	}
	info, err := os.Lstat(directory)
	if err != nil {
		return "", fmt.Errorf("inspect control directory: %w", err)
	}
	stat, ok := info.Sys().(*syscall.Stat_t)
	if !ok || stat.Uid != uid || !info.IsDir() || info.Mode().Perm() != 0o700 {
		return "", hostfacts.ErrControlPeer
	}
	return filepath.Join(directory, "tap-state.sqlite"), nil
}

// openStateStore opens (and migrates) the state store.
func openStateStore(ctx context.Context, state string, uid uint32) (*sqlite.Store, error) {
	path, err := stateStorePath(state, uid)
	if err != nil {
		return nil, err
	}
	readStoreThrough(ctx, path)
	store, err := sqlite.Open(ctx, path, sqlite.Options{})
	if err != nil {
		return nil, fmt.Errorf("open state store: %w", err)
	}
	return store, nil
}

// readThroughMax is the largest store that is read through before it is opened: 2 to 3 s of an ordinary cloud disk.
const readThroughMax = 256 << 20

// readStoreThrough reads the file at path once from front to back, so that it is in memory when the store is opened. An open decodes
// every operation that is kept, and they lie all over the file: on a disk nothing has read since the machine started, each few of
// them are a read of their own (MEASURED on a cloud disk of 500 reads a second, 106 MB, 61,216 operations: 6.5 s; front to back 1.2 s,
// then 0.1 s). Only the time of the open depends on it, so what it cannot read is left to the open to say.
//
// It must end before this process opens the store: closing any descriptor of a file drops all the locks the process holds on it
// (fcntl), SQLite's too.
func readStoreThrough(ctx context.Context, path string) {
	file, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) //nolint:gosec // the core's own store
	if err != nil {
		return
	}
	defer func() { _ = file.Close() }()
	if info, err := file.Stat(); err != nil || !info.Mode().IsRegular() || info.Size() > readThroughMax {
		return
	}
	buf := make([]byte, 1<<20)
	for ctx.Err() == nil { // the open's own time
		if _, err := file.Read(buf); err != nil { // the end of the file (io.EOF), or a disk that fails the open as well
			return
		}
	}
}

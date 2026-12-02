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
	store, err := sqlite.Open(ctx, path, sqlite.Options{})
	if err != nil {
		return nil, fmt.Errorf("open state store: %w", err)
	}
	return store, nil
}

func deref(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}

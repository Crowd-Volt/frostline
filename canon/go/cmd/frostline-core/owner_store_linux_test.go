//go:build linux

package main

import (
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"testing"
)

// bytesRead is what this thread has read so far, by the kernel's own count.
func bytesRead(t *testing.T) int64 {
	t.Helper()
	raw, err := os.ReadFile("/proc/thread-self/io")
	if err != nil {
		t.Skipf("no count of this thread's reads: %v", err)
	}
	for line := range strings.Lines(string(raw)) {
		if v, ok := strings.CutPrefix(line, "rchar: "); ok {
			n, err := strconv.ParseInt(strings.TrimSpace(v), 10, 64)
			if err != nil {
				t.Fatal(err)
			}
			return n
		}
	}
	t.Fatal("no count of this thread's reads")
	return 0
}

// The core has its store read from front to back as it opens it.
func TestTheCoreHasItsStoreReadThrough(t *testing.T) {
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	const more = 5 << 20 // past the end the database's own header names: SQLite never reads it
	state := t.TempDir()
	open := func() int64 {
		t.Helper()
		before := bytesRead(t)
		store, err := openStateStore(t.Context(), state, uint32(os.Getuid())) //nolint:gosec // a uid
		if err != nil {
			t.Fatal(err)
		}
		n := bytesRead(t) - before
		if err := store.Close(); err != nil {
			t.Fatal(err)
		}
		return n
	}
	open()
	path := filepath.Join(state, "control-socket", "tap-state.sqlite")
	info, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.Truncate(path, info.Size()+more); err != nil {
		t.Fatal(err)
	}
	if n := open(); n < more {
		t.Fatalf("the core read %d bytes of %d as it opened its store", n, info.Size()+more)
	}
}

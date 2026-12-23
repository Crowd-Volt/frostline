//go:build linux

package main

import (
	"context"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"testing"

	"golang.org/x/sys/unix"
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

// The store is read once from its first byte to its last before SQLite opens it. One past the limit is not read, nor is anything
// that is not a file of its own at that path, and none of them holds the core up.
func TestTheStoreIsReadThroughBeforeItIsOpened(t *testing.T) {
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	const size = 5<<20 + 123
	dir := t.TempDir()
	file := func(name string, size int64) string { // a hole: a large file that takes no room
		t.Helper()
		path := filepath.Join(dir, name)
		f, err := os.Create(path) //nolint:gosec // the test's own file
		if err != nil {
			t.Fatal(err)
		}
		defer func() { _ = f.Close() }()
		if err := f.Truncate(size); err != nil {
			t.Fatal(err)
		}
		return path
	}
	store, link, pipe := file("store", size), filepath.Join(dir, "link"), filepath.Join(dir, "pipe")
	if err := os.Symlink(store, link); err != nil {
		t.Fatal(err)
	}
	if err := unix.Mkfifo(pipe, 0o600); err != nil {
		t.Fatal(err)
	}
	for _, c := range []struct {
		name, path string
		want       int64
	}{
		{"the store", store, size}, {"an empty one", file("empty", 0), 0}, {"one past the limit", file("large", readThroughMax+1), 0},
		{"no file yet", filepath.Join(dir, "none"), 0}, {"a link", link, 0}, {"a pipe nobody writes to", pipe, 0}, {"a folder", dir, 0},
	} {
		before := bytesRead(t)
		readStoreThrough(t.Context(), c.path)
		// the count's own file is read between the two, less than a page of it
		if got := bytesRead(t) - before; got < c.want || got > c.want+4096 {
			t.Errorf("%s: read %d bytes, want %d", c.name, got, c.want)
		}
	}
	over, cancel := context.WithCancel(t.Context())
	cancel()
	before := bytesRead(t)
	readStoreThrough(over, store)
	if got := bytesRead(t) - before; got > 4096 {
		t.Errorf("the open's time was over: read %d bytes", got)
	}
}

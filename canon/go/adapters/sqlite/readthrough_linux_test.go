//go:build linux

package sqlite

import (
	"context"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"testing"
	"time"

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

// The file is read once from its first byte to its last. One past the limit is not read, nor is anything
// that is not a file of its own at that path, and none of them holds the core up.
func TestAStoreIsReadThroughOnce(t *testing.T) {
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
		readThrough(t.Context(), c.path)
		// the count's own file is read between the two, less than a page of it
		if got := bytesRead(t) - before; got < c.want || got > c.want+4096 {
			t.Errorf("%s: read %d bytes, want %d", c.name, got, c.want)
		}
	}
	over, cancel := context.WithCancel(t.Context())
	cancel()
	before := bytesRead(t)
	readThrough(over, store)
	if got := bytesRead(t) - before; got > 4096 {
		t.Errorf("the open's time was over: read %d bytes", got)
	}
}

// Open reads the file through only when it is given time for it, and that time is not the open's own: one that is over leaves the
// open to go on. The bytes here lie past the end that the database's own header names, so SQLite never reads them.
func TestOpenReadsTheFileThroughOnlyInTheTimeItIsGiven(t *testing.T) {
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	const more = 5 << 20
	path := filepath.Join(t.TempDir(), "state.sqlite")
	open := func(through time.Duration) int64 {
		t.Helper()
		before := bytesRead(t)
		store, err := Open(t.Context(), path, Options{ReadThrough: through})
		if err != nil {
			t.Fatalf("with %v for the reading: %v", through, err)
		}
		n := bytesRead(t) - before
		if err := store.Close(); err != nil {
			t.Fatal(err)
		}
		return n
	}
	open(time.Minute) // no file yet: it is made
	info, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.Truncate(path, info.Size()+more); err != nil {
		t.Fatal(err)
	}
	for _, none := range []time.Duration{0, time.Nanosecond} {
		if n := open(none); n >= more {
			t.Fatalf("an open with %v for reading the file through read %d bytes", none, n)
		}
	}
	if n := open(time.Minute); n < more {
		t.Fatalf("an open with time to read the file through read %d bytes of %d", n, info.Size()+more)
	}
}

// Closing any descriptor of a file drops the locks its process holds on it: SQLite's lock on the store is there after an open that
// read the file through, also once what is left lying about has been collected.
func TestReadingTheFileThroughLeavesSQLitesLock(t *testing.T) {
	path := filepath.Join(t.TempDir(), "state.sqlite")
	locks := func() (n int) {
		t.Helper()
		var st unix.Stat_t
		if err := unix.Stat(path, &st); err != nil {
			t.Fatal(err)
		}
		raw, err := os.ReadFile("/proc/locks")
		if err != nil {
			t.Skipf("no list of locks: %v", err)
		}
		for line := range strings.Lines(string(raw)) {
			if strings.Contains(line, ":"+strconv.FormatUint(st.Ino, 10)+" ") {
				n++
			}
		}
		return n
	}
	open := func(through time.Duration) int {
		t.Helper()
		store, err := Open(t.Context(), path, Options{ReadThrough: through})
		if err != nil {
			t.Fatal(err)
		}
		defer func() { _ = store.Close() }()
		runtime.GC()
		runtime.GC() // a file nobody closed is closed by the collector
		time.Sleep(20 * time.Millisecond)
		return locks()
	}
	plain := open(0)
	if plain == 0 {
		t.Skip("this machine's list does not show SQLite's lock")
	}
	if n := open(time.Minute); n != plain {
		t.Fatalf("%d locks on the store after an open that read it through, %d after a plain one", n, plain)
	}
}

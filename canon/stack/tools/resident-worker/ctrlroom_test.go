package main

import (
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"syscall"
	"testing"
)

// bytesEach is what one call of f allocates, on average over many: another goroutine of the test program may allocate beside it.
func bytesEach(f func()) uint64 {
	const calls = 40
	var before, after runtime.MemStats
	f()
	runtime.ReadMemStats(&before)
	for range calls {
		f()
	}
	runtime.ReadMemStats(&after)
	return (after.TotalAlloc - before.TotalAlloc) / calls
}

// A tap reads several answers and looks at a frame or two. Each answer took a cleared buffer of the limit's 4 MB, and each frame one of 1 MB.
func TestATapDoesNotTakeALargeBuffer(t *testing.T) {
	dir := t.TempDir()
	answer, frame := filepath.Join(dir, "answer.json"), filepath.Join(dir, "frame")
	if err := os.WriteFile(answer, []byte(`{"text":"`+strings.Repeat("a", 4000)+`"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(frame, make([]byte, 3<<20), 0o600); err != nil {
		t.Fatal(err)
	}
	if n := bytesEach(func() {
		if out, err := receipt(answer, textReceiptLimit); err != nil || len(out["text"].(string)) != 4000 {
			t.Fatalf("answer: %v", err)
		}
	}); n > 100_000 {
		t.Errorf("an answer of 4 KB takes %d bytes", n)
	}
	if n := bytesEach(func() {
		fd, _, err := copyFrame(dir, "frame", 3<<20)
		if err != nil {
			t.Fatal(err)
		}
		_ = syscall.Close(fd)
	}); n > 700_000 { // a new buffer each time is over 1 MB; under the race detector a sync.Pool drops one in four
		t.Errorf("a frame takes %d bytes beside its copy", n)
	}
}

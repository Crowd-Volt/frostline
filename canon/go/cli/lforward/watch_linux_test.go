//go:build linux

package lforward

import (
	"os"
	"runtime"
	"testing"
	"time"
)

// A start that finds its answer on the first look stops the folder watch before the goroutine that follows it has run. The
// watch's number is free by then and the next open takes it: here a folder held open the way testing.T.Chdir holds the
// working folder, whose cleanup once panicked "chdir .: bad file descriptor". The stopped watch must leave it alone.
func TestAStoppedFolderWatchLeavesLaterDescriptorsAlone(t *testing.T) {
	defer runtime.GOMAXPROCS(runtime.GOMAXPROCS(1)) // the goroutine does not run until this one yields: after stop
	dir := t.TempDir()
	var held []*os.File
	defer func() {
		for _, f := range held {
			_ = f.Close()
		}
	}()
	for range 20 {
		_, stop := folderChanges(t.Context(), dir)
		stop()
		f, err := os.Open(dir) //nolint:gosec // the test's own folder
		if err != nil {
			t.Fatal(err)
		}
		held = append(held, f)
		time.Sleep(time.Millisecond) // the goroutine runs now
	}
	for range 20 { // whatever wrapped a number it does not own is garbage: its finalizer closes the number
		runtime.GC()
		time.Sleep(5 * time.Millisecond)
	}
	for i, f := range held {
		if _, err := f.Stat(); err != nil {
			t.Fatalf("folder %d was closed by a stopped watch: %v", i, err)
		}
	}
}

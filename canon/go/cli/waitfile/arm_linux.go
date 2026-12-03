package waitfile

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"time"

	"golang.org/x/sys/unix"

	"frostline/internal/events"
)

// armInotify watches the folder the path lives in (or the nearest one above it that exists, when the path's own folders are not
// made yet): a file made, finished or moved into place wakes the wait, which then looks at the path once. Whoever writes the
// file is the user's own tool; the watch tells us when it did, and the look decides what it wrote.
func armInotify(_ context.Context, path string) (func(context.Context, time.Duration) bool, func()) {
	return armLooking(path, foreignLook)
}

// armLooking is armInotify with its longest wait between two looks given.
func armLooking(path string, look time.Duration) (func(context.Context, time.Duration) bool, func()) {
	folder := filepath.Dir(path)
	for {
		if info, err := os.Stat(folder); err == nil && info.IsDir() {
			break
		}
		parent := filepath.Dir(folder)
		if parent == folder {
			return sampled()
		}
		folder = parent
	}
	watch, err := events.WatchPath(folder, unix.IN_CREATE|unix.IN_MOVED_TO|unix.IN_CLOSE_WRITE|unix.IN_MODIFY|unix.IN_DELETE|unix.IN_MOVE_SELF|unix.IN_DELETE_SELF)
	if err != nil {
		return sampled()
	}
	waiter, err := events.New()
	if err != nil {
		watch.Close()
		return sampled()
	}
	if child := nextBelow(folder, path); child != "" { // a folder made between the stat and the watch: its events were not seen
		watch.Close()
		return armLooking(path, look)
	}
	wait := func(ctx context.Context, within time.Duration) bool {
		waiter.Reset()
		waiter.Add(watch.Fd(), unix.POLLIN)
		if _, err := waiter.Wait(ctx, time.Now().Add(min(within, look))); err != nil { // NFS and the like send no events
			return false
		}
		watch.Drain()
		return true
	}
	return wait, func() { waiter.Close(); watch.Close() }
}

// nextBelow is the folder one step below folder on the way to path when it exists now, else "".
func nextBelow(folder, path string) string {
	rest, err := filepath.Rel(folder, path)
	if err != nil || rest == "." || rest == ".." || strings.HasPrefix(rest, "../") {
		return ""
	}
	child := filepath.Join(folder, strings.SplitN(rest, string(filepath.Separator), 2)[0])
	if child == path {
		return "" // the file itself: it is the watched folder's own event
	}
	if info, err := os.Stat(child); err == nil && info.IsDir() {
		return child
	}
	return ""
}

// foreignLook is the longest an inotify wait goes without looking again: a file system that does not report changes made from
// elsewhere (sampler.ForeignFile) would otherwise be waited on to the timeout.
const foreignLook = 2 * time.Second

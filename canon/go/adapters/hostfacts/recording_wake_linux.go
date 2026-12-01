package hostfacts

import (
	"context"
	"fmt"
	"os"
	"time"

	"golang.org/x/sys/unix"

	"frostline/internal/events"
	"frostline/internal/sampler"
)

// takeWake is what a stop waits on instead of looking at the take every 100 ms: the recorder's exit (a pidfd) and any file made
// or finished in the take's folder (an inotify watch: the recorder publishes recorder-identity.json, summary.json and
// recording-complete.json by link or by writing and closing). A wake only says "look again"; the stop re-reads the folder.
type takeWake struct {
	waiter *events.Waiter // nil: inotify could not be had, the wait looks again every takeLook (sampler.NoInotify)
	watch  *events.Watch
	pid    int
	pidfd  int
	exited bool // the process pid has exited: its pidfd stays readable, so it is not watched again, and one look is owed
}

// takeLook is how often a stop looks at a take whose folder cannot be watched (the user has no inotify instance left).
const takeLook = 100 * time.Millisecond

func newTakeWake(root *os.Root) (*takeWake, error) {
	folder, err := root.Open(".")
	if err != nil {
		return nil, fmt.Errorf("watch the take: %w", err)
	}
	defer func() { _ = folder.Close() }()
	w := &takeWake{pidfd: -1}
	watch, err := events.WatchOpen(folder, events.FilesMade)
	if err != nil {
		return w, nil //nolint:nilerr // no inotify instance: the stop samples (sampler.NoInotify) instead of failing
	}
	waiter, err := events.New()
	if err != nil {
		watch.Close()
		return w, nil //nolint:nilerr // as above
	}
	w.waiter, w.watch = waiter, watch
	return w, nil
}

// watchPID makes the exit of process pid one of the things a wait ends on. The pid is only a hint where to look: whether the
// recorder is alive is still decided from its receipt and /proc, as before. A process that is already gone, or that has been
// seen to exit, is looked at once more and not watched again (its descriptor would be readable for ever).
func (w *takeWake) watchPID(pid int) {
	if pid == w.pid {
		return
	}
	if w.pidfd >= 0 {
		_ = unix.Close(w.pidfd)
		w.pidfd = -1
	}
	w.pid, w.exited = pid, false
	if pid <= 0 {
		return
	}
	switch fd, gone, err := events.Pidfd(pid); {
	case gone:
		w.exited = true
	case err == nil:
		w.pidfd = fd
	}
}

// awaitChange returns when the take changed, the recorder exited, the deadline passed, or ctx ended (then its error).
func (w *takeWake) awaitChange(ctx context.Context, deadline time.Time) error {
	if w.exited { // owed: the exit was seen between the last look and now
		w.exited = false
		if err := ctx.Err(); err != nil {
			return fmt.Errorf("stop: %w", err)
		}
		return nil
	}
	if w.waiter == nil {
		if err := sampler.Pause(ctx, min(takeLook, time.Until(deadline))); err != nil {
			return fmt.Errorf("stop: %w", err)
		}
		return nil
	}
	w.waiter.Reset()
	w.waiter.Add(w.watch.Fd(), unix.POLLIN)
	if w.pidfd >= 0 {
		w.waiter.Add(w.pidfd, unix.POLLIN)
	}
	idx, err := w.waiter.Wait(ctx, deadline)
	if err != nil {
		return fmt.Errorf("stop: %w", err)
	}
	if idx == 0 {
		w.watch.Drain()
	}
	if idx == 1 { // the recorder is gone: close its descriptor (readable for ever); the pid stays noted, so it is not opened again
		_ = unix.Close(w.pidfd)
		w.pidfd = -1
	}
	return nil
}

func (w *takeWake) close() {
	if w.pidfd >= 0 {
		_ = unix.Close(w.pidfd)
	}
	if w.watch != nil {
		w.watch.Close()
		w.waiter.Close()
	}
}

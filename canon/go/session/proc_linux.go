package session

import (
	"bytes"
	"context"
	"fmt"
	"os"
	"strconv"
	"strings"
	"time"

	"golang.org/x/sys/unix"

	"frostline/internal/events"
	"frostline/internal/sampler"
)

// canWatchProcesses: /proc tells whether a connection's process is still the one that started the session.
const canWatchProcesses = true

// pidNamespace names the PID namespace of process pid, "" when it cannot be read.
func pidNamespace(pid int) string {
	name, err := os.Readlink("/proc/" + strconv.Itoa(pid) + "/ns/pid")
	if err != nil {
		return ""
	}
	return name
}

// processStat reads a process's state letter and start time (clock ticks since boot) from /proc.
func processStat(pid int) (string, int64, bool) {
	data, err := os.ReadFile("/proc/" + strconv.Itoa(pid) + "/stat") // #nosec G304 -- a numeric /proc path
	if err != nil {
		return "", 0, false
	}
	end := bytes.LastIndexByte(data, ')')
	if end < 0 {
		return "", 0, false
	}
	fields := strings.Fields(string(data[end+1:]))
	if len(fields) < 20 {
		return "", 0, false
	}
	started, err := strconv.ParseInt(fields[19], 10, 64)
	if err != nil {
		return "", 0, false
	}
	return fields[0], started, true
}

// watcher is what the keeper waits on: the sessions folder (a record written or removed: a reconnect, keep or end) and, while
// the connection lives, its process (a pidfd). Neither is looked at on a timer. A user with no inotify instance left gets a
// watcher that looks again every watchLook instead (sampler.NoInotify): a keeper that cannot watch must still tear down.
type watcher struct {
	waiter *events.Waiter
	folder *events.Watch
}

// watchLook is how often a keeper without an inotify instance looks at its session.
const watchLook = time.Second

func newWatcher(root string) *watcher {
	folder, err := events.WatchPath(root, events.FilesMade|unix.IN_DELETE)
	if err != nil {
		return &watcher{}
	}
	waiter, err := events.New()
	if err != nil {
		folder.Close()
		return &watcher{}
	}
	return &watcher{waiter: waiter, folder: folder}
}

func (w *watcher) close() {
	if w.folder != nil {
		w.folder.Close()
		w.waiter.Close()
	}
}

// await returns when the folder changed, the connection's process exited, the deadline passed or ctx ended.
func (w *watcher) await(ctx context.Context, record *Record, live bool, deadline time.Time) error {
	if w.waiter == nil {
		d := watchLook
		if !deadline.IsZero() {
			d = min(d, time.Until(deadline))
		}
		if err := sampler.Pause(ctx, d); err != nil {
			return fmt.Errorf("wait for the connection: %w", err)
		}
		return nil
	}
	w.waiter.Reset()
	w.waiter.Add(w.folder.Fd(), unix.POLLIN)
	if live {
		fd, gone, err := events.Pidfd(record.PID)
		if err != nil { // no pidfd to be had (descriptors, an old kernel): look again after a pause, as without inotify
			if perr := sampler.Pause(ctx, watchLook); perr != nil {
				return fmt.Errorf("wait for the connection: %w", perr)
			}
			return nil
		}
		if gone {
			return nil
		}
		defer func() { _ = unix.Close(fd) }()
		// The pid was proved to be the connection's a moment ago; a pid reused since then would be watched instead, so the
		// proof is made again now that the descriptor pins the process.
		if again, _ := Connected(record); !again {
			return nil
		}
		w.waiter.Add(fd, unix.POLLIN)
	}
	idx, err := w.waiter.Wait(ctx, deadline)
	if err != nil {
		return fmt.Errorf("wait for the connection: %w", err)
	}
	if idx == 0 {
		w.folder.Drain()
	}
	return nil
}

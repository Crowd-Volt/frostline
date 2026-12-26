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
	_, fields, started, ok := statFields(pid)
	if !ok {
		return "", 0, false
	}
	return fields[0], started, true
}

// statFields are a process's name, the fields of its /proc stat line after the name (its state first) and its start time.
func statFields(pid int) (comm string, fields []string, started int64, ok bool) {
	data, err := os.ReadFile("/proc/" + strconv.Itoa(pid) + "/stat") // #nosec G304 -- a numeric /proc path
	if err != nil {
		return "", nil, 0, false
	}
	begin, end := bytes.IndexByte(data, '('), bytes.LastIndexByte(data, ')')
	if begin < 0 || end < begin {
		return "", nil, 0, false
	}
	fields = strings.Fields(string(data[end+1:]))
	if len(fields) < 20 {
		return "", nil, 0, false
	}
	started, err = strconv.ParseInt(fields[19], 10, 64)
	return string(data[begin+1 : end]), fields, started, err == nil
}

// readProcess reads what ShellOf asks of one process; a zombie is gone.
func readProcess(pid int) (process, bool) {
	comm, fields, started, ok := statFields(pid)
	if !ok || fields[0] == "Z" || fields[0] == "X" {
		return process{}, false
	}
	p := process{comm: comm, pid: pid, started: started}
	for i, number := range []*int{1: &p.parent, 3: &p.leader, 4: &p.tty} {
		if number == nil {
			continue
		}
		var err error
		if *number, err = strconv.Atoi(fields[i]); err != nil {
			return process{}, false
		}
	}
	at := "/proc/" + strconv.Itoa(pid)
	var owner unix.Stat_t
	words, err := os.ReadFile(at + "/cmdline") // #nosec G304 -- a numeric /proc path
	if err != nil || unix.Stat(at, &owner) != nil {
		return process{}, false
	}
	p.uid, p.argv = int(owner.Uid), strings.Split(strings.TrimRight(string(words), "\x00"), "\x00")
	if stdin, err := os.Readlink(at + "/fd/0"); err == nil {
		p.piped = !strings.HasPrefix(stdin, "/dev/pts/") && !strings.HasPrefix(stdin, "/dev/tty")
	}
	if again, ok := startOf(pid); !ok || again != started { // the reads above were of this process
		return process{}, false
	}
	return p, true
}

func startOf(pid int) (int64, bool) {
	_, _, started, ok := statFields(pid)
	return started, ok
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

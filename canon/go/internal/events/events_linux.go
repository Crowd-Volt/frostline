// Package events waits for several kernel events at once: a process exiting (pidfd), a file changing (inotify), a deadline, and
// the caller giving up (context). It is how the core waits where it used to look again every few milliseconds.
//
// A wake is only a hint that something may have changed: the caller re-reads the thing it waits for and decides. That keeps a
// lost or extra wake harmless and means a file written by someone we do not trust can only make us read it once more.
package events

import (
	"context"
	"errors"
	"fmt"
	"os"
	"slices"
	"strconv"
	"sync"
	"time"

	"golang.org/x/sys/unix"
)

// Waiter waits on descriptors the caller owns. It is not safe for concurrent use; one goroutine waits at a time.
type Waiter struct {
	fds  []unix.PollFd
	wake [2]int
}

// New makes a Waiter. Close it when done.
func New() (*Waiter, error) {
	w := &Waiter{wake: [2]int{-1, -1}}
	if err := unix.Pipe2(w.wake[:], unix.O_CLOEXEC|unix.O_NONBLOCK); err != nil {
		return nil, fmt.Errorf("events: wake pipe: %w", err)
	}
	return w, nil
}

// Close releases the Waiter's own descriptors (never the ones added to it).
func (w *Waiter) Close() {
	for i := range w.wake {
		if w.wake[i] >= 0 {
			_ = unix.Close(w.wake[i])
			w.wake[i] = -1
		}
	}
}

// Add watches fd for events (unix.POLLIN, unix.POLLPRI ...). It returns the index Wait reports it by.
func (w *Waiter) Add(fd int, events int16) int {
	w.fds = append(w.fds, unix.PollFd{Fd: int32(fd), Events: events}) //nolint:gosec // a descriptor
	return len(w.fds) - 1
}

// Reset forgets every added descriptor.
func (w *Waiter) Reset() { w.fds = w.fds[:0] }

// Timeout is what Wait returns when the deadline passed with nothing ready.
const Timeout = -1

// Wait blocks until one of the added descriptors is ready (it returns its index), the deadline passes (Timeout; a zero deadline
// is no deadline), or ctx ends (ctx's error).
func (w *Waiter) Wait(ctx context.Context, deadline time.Time) (int, error) {
	if err := ctx.Err(); err != nil {
		return 0, fmt.Errorf("events: %w", err)
	}
	woke := make(chan struct{})
	stop := context.AfterFunc(ctx, func() {
		defer close(woke)
		_, _ = unix.Write(w.wake[1], []byte{1})
	})
	defer func() {
		if !stop() { // the callback has started: let it finish its write before the caller can close the pipe, then take the wake back
			<-woke
			var drain [8]byte
			_, _ = unix.Read(w.wake[0], drain[:])
		}
	}()
	set := slices.Concat(w.fds, []unix.PollFd{{Fd: int32(w.wake[0]), Events: unix.POLLIN}}) //nolint:gosec // a descriptor
	for {
		timeout := -1
		if !deadline.IsZero() {
			left := time.Until(deadline)
			if left <= 0 {
				return Timeout, nil
			}
			timeout = int(left/time.Millisecond) + 1
		}
		for i := range set {
			set[i].Revents = 0
		}
		n, err := unix.Poll(set, timeout)
		if errors.Is(err, unix.EINTR) {
			continue
		}
		if err != nil {
			return 0, fmt.Errorf("events: poll: %w", err)
		}
		if n == 0 {
			if !deadline.IsZero() && time.Now().Before(deadline) {
				continue // poll rounds up to a millisecond; the deadline is the caller's
			}
			return Timeout, nil
		}
		if set[len(set)-1].Revents != 0 {
			if err := ctx.Err(); err != nil {
				return 0, fmt.Errorf("events: %w", err)
			}
			var drain [8]byte // a wake left by an earlier Wait whose context ended just as it returned
			_, _ = unix.Read(w.wake[0], drain[:])
			continue
		}
		for i := range w.fds {
			if set[i].Revents != 0 {
				return i, nil
			}
		}
	}
}

// Pidfd opens a descriptor that becomes readable when process pid exits. gone is true when the process is not there.
func Pidfd(pid int) (fd int, gone bool, err error) {
	fd, err = unix.PidfdOpen(pid, 0)
	if errors.Is(err, unix.ESRCH) {
		return -1, true, nil
	}
	if err != nil {
		return -1, false, fmt.Errorf("events: pidfd_open %d: %w", pid, err)
	}
	return fd, false, nil
}

// ExitChan returns a channel that is closed when process pid has exited (at once when it is not there), for a caller that
// selects on channels. stop releases the descriptor early; the channel is then never closed. The wait is on the runtime's own
// poller, so it costs a goroutine and no thread.
func ExitChan(pid int) (exited <-chan struct{}, stop func()) {
	done := make(chan struct{})
	fd, gone, err := Pidfd(pid)
	if gone || err != nil { // a process that is not there has exited; one that cannot be watched is not waited for
		if gone {
			close(done)
		}
		return done, func() {}
	}
	if nbErr := unix.SetNonblock(fd, true); nbErr != nil {
		_ = unix.Close(fd)
		return done, func() {}
	}
	file := os.NewFile(uintptr(fd), "pidfd")
	rc, err := file.SyscallConn()
	if err != nil {
		_ = file.Close()
		return done, func() {}
	}
	go func() {
		// A pidfd is readable when its process has exited: Read's callback is asked again each time the poller says so.
		if rc.Read(func(fd uintptr) bool { return Exited(int(fd)) }) == nil {
			close(done)
		}
	}()
	return done, func() { _ = file.Close() }
}

// Exited reports whether the process a pidfd names has exited, without waiting.
func Exited(pidfd int) bool {
	set := []unix.PollFd{{Fd: int32(pidfd), Events: unix.POLLIN}} //nolint:gosec // a descriptor
	n, err := unix.Poll(set, 0)
	return err == nil && n > 0
}

// Event masks the callers of this package share with its other-platform stand-in, so a caller does not import x/sys/unix.
const (
	// FilesMade is a file made, moved into place or finished (closed after writing) in a watched folder.
	FilesMade = unix.IN_CREATE | unix.IN_MOVED_TO | unix.IN_CLOSE_WRITE
	// Deleted is a file removed from a watched folder.
	Deleted = unix.IN_DELETE
	// Modified is a watched file's content written.
	Modified = unix.IN_MODIFY
)

// Watch is an inotify watch of one file or folder.
//
// Its descriptor is closed once, and nothing uses the number after that: the number is free again at once, and whatever opens
// next may get it. A Changes that came after Close once wrapped such a reused number in a File of its own, whose finalizer
// later closed another owner's descriptor (seen as testing.T.Chdir's "chdir .: bad file descriptor").
type Watch struct {
	changes chan struct{}
	file    *os.File
	fd      int
	closed  bool
	mu      sync.Mutex // guards changes, file and closed: Close may come from another goroutine than the other methods
}

// WatchPath starts watching path for the events in mask (unix.IN_CREATE ...). The watch is on the path as it is now.
func WatchPath(path string, mask uint32) (*Watch, error) {
	fd, err := unix.InotifyInit1(unix.IN_NONBLOCK | unix.IN_CLOEXEC)
	if err != nil {
		return nil, fmt.Errorf("events: inotify: %w", err)
	}
	if _, err := unix.InotifyAddWatch(fd, path, mask); err != nil {
		_ = unix.Close(fd)
		return nil, fmt.Errorf("events: watch %s: %w", path, err)
	}
	return &Watch{fd: fd}, nil
}

// Changes is a channel that receives when something changed since it was last received from, for a caller that selects on
// channels (the process's own, a context, a timer) and cannot hand the descriptor to a Waiter. A Watch is read through one or the
// other, never both: after Changes, Fd and Drain are not used. On a closed watch the channel is closed.
func (w *Watch) Changes() <-chan struct{} {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.changes != nil {
		return w.changes
	}
	w.changes = make(chan struct{}, 1)
	if w.closed {
		close(w.changes)
		return w.changes
	}
	if err := unix.SetNonblock(w.fd, true); err != nil {
		close(w.changes)
		return w.changes
	}
	w.file = os.NewFile(uintptr(w.fd), "inotify") // a non-blocking descriptor is read through the runtime's poller: a blocked read costs a goroutine, no thread
	changes, file := w.changes, w.file
	go func() {
		defer close(changes)
		var buf [4096]byte
		for {
			if _, err := file.Read(buf[:]); err != nil {
				return
			}
			select {
			case changes <- struct{}{}:
			default:
			}
		}
	}()
	return changes
}

// WatchOpen is WatchPath on a file or folder that is already open: the watch names the object the descriptor holds, not
// whatever the path is later renamed to.
func WatchOpen(file *os.File, mask uint32) (*Watch, error) {
	return WatchPath("/proc/self/fd/"+strconv.Itoa(int(file.Fd())), mask) //nolint:gosec // the magic link of a descriptor we hold
}

// Fd is the descriptor to add to a Waiter (POLLIN), or -1 (which a Waiter never reports ready) once the watch is closed.
func (w *Watch) Fd() int {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.closed {
		return -1
	}
	return w.fd
}

// Drain forgets the events that arrived: the caller re-reads what it waits for.
func (w *Watch) Drain() {
	w.mu.Lock() // held over the reads, which never block (IN_NONBLOCK): a Close cannot free the number under them
	defer w.mu.Unlock()
	if w.closed {
		return
	}
	var buf [4096]byte
	for {
		n, err := unix.Read(w.fd, buf[:])
		if n <= 0 || err != nil {
			return
		}
	}
}

// Close ends the watch (and the goroutine that serves Changes). A second Close does nothing.
func (w *Watch) Close() {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.closed {
		return
	}
	w.closed = true
	if w.file != nil {
		_ = w.file.Close()
		return
	}
	_ = unix.Close(w.fd)
}

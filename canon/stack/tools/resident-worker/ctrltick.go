package main

import (
	"os"
	"syscall"
	"time"
)

// DisplayHost writes the activity count to /frames/display.tick (one pwrite of 8 bytes) right after each bump of the count
// at display.present + 192. The page itself is a shared mapping: a store into it wakes no one, and an inotify watch sees
// only write(2). The write is a hint, never the answer: a woken waiter re-reads the count under the page's seqlock, so a
// guest that writes the file can only make the worker read the page once more (FRAMES is guest-writable and no host
// reader acts on its content). No watcher costs the guest nothing beyond the write.
const (
	tickName = "display.tick"
	tickMask = syscall.IN_MODIFY | syscall.IN_DONT_FOLLOW // a symlink in the guest's directory is not followed
)

// tickSafety bounds a wait without a wake: a lost event (an inotify queue overflow, a DisplayHost that never wrote the
// file) costs at most this much, and the wait is then a plain sample like the old 10 ms poll. A variable only so that a
// test can stretch it until a wait no write woke ends only at its timeout.
var tickSafety = 250 * time.Millisecond

// tickWatch is an inotify watch on display.tick of the pinned frames directory. A nil *tickWatch is no watch (the file
// is not there, or inotify is not available): the caller samples every 10 ms as before.
type tickWatch struct{ f *os.File }

// tickWatch arms a watch on the pinned directory's display.tick, before the caller's first sample (a count bumped after
// this call is a queued event, one bumped before it is seen by the sample). It never opens a file the guest controls: the
// watch names the inode, and a leaf that is a symlink is not followed.
func (d *ctrlDevice) tickWatch() *tickWatch {
	fd, ok := d.dupPinned()
	if !ok {
		return nil
	}
	defer func() { _ = syscall.Close(fd) }()
	in, _, e := syscall.RawSyscall(syscall.SYS_INOTIFY_INIT1, syscall.IN_CLOEXEC|syscall.IN_NONBLOCK, 0, 0)
	if e != 0 {
		return nil
	}
	if addWatchWd(int(in), fdPath(fd)+"/"+tickName, tickMask) < 0 {
		_ = syscall.Close(int(in))
		return nil
	}
	return &tickWatch{f: os.NewFile(in, "display-tick")}
}

// wait blocks until the file was written, the cap passed or cancel closed, and reports whether a write woke it.
func (w *tickWatch) wait(cancel <-chan struct{}, limit time.Duration) bool {
	if w == nil {
		return false
	}
	if limit <= 0 {
		return false
	}
	_ = w.f.SetReadDeadline(time.Now().Add(limit))
	done := make(chan struct{})
	defer close(done)
	go func() {
		select {
		case <-cancel:
			_ = w.f.SetReadDeadline(time.Unix(1, 0))
		case <-done:
		}
	}()
	var buf [4096]byte // events are 16 bytes without a name: one read takes the burst
	n, err := w.f.Read(buf[:])
	return err == nil && n > 0
}

func (w *tickWatch) close() {
	if w != nil {
		_ = w.f.Close()
	}
}

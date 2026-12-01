package events_test

import (
	"context"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/internal/events"
)

func newWaiter(t *testing.T) *events.Waiter {
	t.Helper()
	w, err := events.New()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(w.Close)
	return w
}

func TestWaitTimesOutAtItsDeadline(t *testing.T) {
	w := newWaiter(t)
	began := time.Now()
	got, err := w.Wait(t.Context(), began.Add(30*time.Millisecond))
	if err != nil || got != events.Timeout || time.Since(began) < 30*time.Millisecond {
		t.Fatalf("got %d err %v after %v", got, err, time.Since(began))
	}
}

func TestWaitEndsWithItsContextAndCanWaitAgain(t *testing.T) {
	w := newWaiter(t)
	ctx, cancel := context.WithTimeout(t.Context(), 20*time.Millisecond)
	defer cancel()
	if _, err := w.Wait(ctx, time.Time{}); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("err %v", err)
	}
	if got, err := w.Wait(t.Context(), time.Now().Add(10*time.Millisecond)); err != nil || got != events.Timeout {
		t.Fatalf("the cancelled wait left a wake behind: %d %v", got, err)
	}
}

func TestWaitIsWokenByAProcessExit(t *testing.T) {
	cmd := exec.CommandContext(t.Context(), "sleep", "0.2")
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	fd, gone, err := events.Pidfd(cmd.Process.Pid)
	if err != nil || gone {
		t.Fatalf("pidfd %v gone %v", err, gone)
	}
	defer func() { _ = unix.Close(fd) }()
	w := newWaiter(t)
	idx := w.Add(fd, unix.POLLIN)
	if events.Exited(fd) {
		t.Fatal("exited before it ran")
	}
	began := time.Now()
	got, err := w.Wait(t.Context(), began.Add(5*time.Second))
	if err != nil || got != idx || time.Since(began) > 2*time.Second {
		t.Fatalf("got %d err %v after %v", got, err, time.Since(began))
	}
	if !events.Exited(fd) {
		t.Fatal("woken but not exited")
	}
	_ = cmd.Wait()
}

func TestPidfdOfAGoneProcessIsGone(t *testing.T) {
	cmd := exec.CommandContext(t.Context(), "true")
	if err := cmd.Run(); err != nil {
		t.Fatal(err)
	}
	if _, gone, err := events.Pidfd(cmd.Process.Pid); err != nil || !gone {
		t.Fatalf("gone %v err %v", gone, err)
	}
}

func TestWaitIsWokenByAFileAppearingAndCanDrain(t *testing.T) {
	dir := t.TempDir()
	watch, err := events.WatchPath(dir, unix.IN_CREATE|unix.IN_MOVED_TO|unix.IN_CLOSE_WRITE)
	if err != nil {
		t.Fatal(err)
	}
	defer watch.Close()
	w := newWaiter(t)
	idx := w.Add(watch.Fd(), unix.POLLIN)
	written := make(chan struct{})
	go func() {
		defer close(written)
		time.Sleep(20 * time.Millisecond)
		_ = os.WriteFile(filepath.Join(dir, "reply.json"), []byte("{}"), 0o600)
	}()
	got, err := w.Wait(t.Context(), time.Now().Add(5*time.Second))
	if err != nil || got != idx {
		t.Fatalf("got %d err %v", got, err)
	}
	<-written // create, write and close are three events: all of them have arrived
	watch.Drain()
	if got, _ := w.Wait(t.Context(), time.Now().Add(20*time.Millisecond)); got != events.Timeout {
		t.Fatal("a drained watch woke again")
	}
}

func TestWatchOpenFollowsTheFolderNotThePath(t *testing.T) {
	dir := t.TempDir()
	folder, err := os.Open(dir) // #nosec G304 -- a test's own temporary file
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = folder.Close() }()
	watch, err := events.WatchOpen(folder, unix.IN_CREATE)
	if err != nil {
		t.Fatal(err)
	}
	defer watch.Close()
	moved := dir + ".moved"
	if err := os.Rename(dir, moved); err != nil {
		t.Fatal(err)
	}
	defer func() { _ = os.RemoveAll(moved) }()
	w := newWaiter(t)
	w.Add(watch.Fd(), unix.POLLIN)
	_ = os.WriteFile(filepath.Join(moved, "x"), nil, 0o600)
	if got, err := w.Wait(t.Context(), time.Now().Add(5*time.Second)); err != nil || got == events.Timeout {
		t.Fatalf("got %d err %v", got, err)
	}
}

func TestExitChanClosesWhenTheProcessExits(t *testing.T) {
	cmd := exec.CommandContext(t.Context(), "sleep", "0.15")
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	exited, stop := events.ExitChan(cmd.Process.Pid)
	defer stop()
	select {
	case <-exited:
		t.Fatal("closed before the process exited")
	case <-time.After(30 * time.Millisecond):
	}
	began := time.Now()
	select {
	case <-exited:
	case <-time.After(3 * time.Second):
		t.Fatal("not closed by the exit")
	}
	if took := time.Since(began); took > time.Second {
		t.Fatalf("closed %v after the check began", took)
	}
	_ = cmd.Wait()
	gone, stopGone := events.ExitChan(cmd.Process.Pid)
	defer stopGone()
	select {
	case <-gone:
	case <-time.After(time.Second):
		t.Fatal("a process that is not there has not exited")
	}
}

// A closed watch's number belongs to whoever opens next. Nothing the old owner calls may touch it: not a second Close, not
// a late Changes (which made a File of the number, whose finalizer closed it), Fd or Drain.
func TestAClosedWatchLeavesItsNumberAlone(t *testing.T) {
	watch, err := events.WatchPath(t.TempDir(), events.FilesMade)
	if err != nil {
		t.Skip(err)
	}
	number := watch.Fd()
	watch.Close()
	if got := watch.Fd(); got != -1 {
		t.Errorf("Fd of a closed watch is %d, want -1", got)
	}
	read, write, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = read.Close(); _ = write.Close() }()
	// The next owner of the number: a read end with one byte to read, copied to that number only if it is free (the pipe
	// itself may have taken it).
	next := int(read.Fd()) //nolint:gosec // a descriptor
	if next != number {
		next, err = unix.FcntlInt(read.Fd(), unix.F_DUPFD_CLOEXEC, number)
		if err != nil {
			t.Fatal(err)
		}
		defer func() { _ = unix.Close(next) }()
		if next != number {
			t.Skipf("something else took number %d", number)
		}
	}
	if err = unix.SetNonblock(number, false); err != nil {
		t.Fatal(err)
	}
	if _, err = write.Write([]byte{1}); err != nil {
		t.Fatal(err)
	}
	if err = write.Close(); err != nil { // whoever reads the byte then sees the end, so a thief is reported and not waited for
		t.Fatal(err)
	}

	watch.Drain()
	select {
	case _, open := <-watch.Changes():
		if open {
			t.Error("a closed watch reported a change")
		}
	case <-time.After(5 * time.Second):
		t.Error("the channel of a closed watch stays open")
	}
	watch.Close()

	flags, err := unix.FcntlInt(uintptr(number), unix.F_GETFL, 0) //nolint:gosec // a descriptor
	if err != nil {
		t.Fatalf("the next owner's descriptor was closed: %v", err)
	}
	if flags&unix.O_NONBLOCK != 0 {
		t.Error("the next owner's descriptor was made non-blocking")
	}
	var one [2]byte
	if n, err := unix.Read(number, one[:]); n != 1 || err != nil {
		t.Errorf("the next owner's byte was taken: read %d, %v", n, err)
	}
}

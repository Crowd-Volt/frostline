package events

import (
	"os"
	"os/exec"
	"testing"

	"golang.org/x/sys/unix"
)

// TestRunsKnowsATaskByItsInode: the test's own process runs under its inode and under no other; a child that exited is a zombie
// until it is reaped and runs under neither form; once reaped its pid opens no pidfd.
func TestRunsKnowsATaskByItsInode(t *testing.T) {
	self := os.Getpid()
	ino, ok := Inode(self)
	if !ok || ino == 0 {
		t.Fatalf("Inode(self) = %d, %v: this kernel has no pidfs (Linux 6.9+ is the floor)", ino, ok)
	}
	if !Runs(self, ino) {
		t.Fatal("the test process does not run under its own inode")
	}
	if Runs(self, ino+1) || Runs(self, 0) || Runs(0, ino) || Runs(-1, ino) {
		t.Fatal("a wrong inode, inode 0 or a bad pid runs")
	}
	child := exec.CommandContext(t.Context(), "/bin/true")
	if err := child.Start(); err != nil {
		t.Fatal(err)
	}
	cino, ok := Inode(child.Process.Pid)
	if !ok || cino == ino {
		t.Fatalf("child inode %d (%v) equals the parent's %d", cino, ok, ino)
	}
	// unreaped: the zombie keeps its pid and inode, and must not run
	for {
		if _, done := Inode(child.Process.Pid); !done {
			t.Fatal("an unreaped child lost its pidfd")
		}
		if !Runs(child.Process.Pid, cino) {
			break
		}
	}
	_ = child.Wait()
	if Runs(child.Process.Pid, cino) {
		t.Fatal("a reaped child runs")
	}
}

// A signal during the poll is no exit: Runs asks again (the core gets SIGCHLD, SIGURG and SIGPROF all the time).
func TestRunsAsksAgainAfterASignal(t *testing.T) {
	ino, ok := Inode(os.Getpid())
	if !ok {
		t.Skip("no pidfs")
	}
	calls := 0
	pollFds = func(fds []unix.PollFd, timeout int) (int, error) {
		calls++
		if calls == 1 {
			return -1, unix.EINTR
		}
		return unix.Poll(fds, timeout)
	}
	t.Cleanup(func() { pollFds = unix.Poll })
	if !Runs(os.Getpid(), ino) || calls != 2 {
		t.Fatalf("a live task judged gone after EINTR (%d polls)", calls)
	}
}

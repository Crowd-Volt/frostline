package main

import (
	"errors"
	"log/slog"
	"net"
	"os"
	"sync"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	"frostline/adapters/ctrlchan"
)

var (
	coreChannels sync.Once     //nolint:gochecknoglobals // one registry per test process, as in the core
	residentIno  atomic.Uint64 //nolint:gochecknoglobals // a distinct supervisor inode per fake resident
	residentEnds sync.Map      //nolint:gochecknoglobals // inode -> the fake supervisor's end of its channel
)

// stopServing makes the fake supervisor ino say its server stopped, and waits until the core has read it.
func stopServing(t *testing.T, ino uint64) {
	t.Helper()
	end, _ := residentEnds.Load(ino)
	if _, err := syscall.Write(end.(int), []byte{'D'}); err != nil { //nolint:forcetypeassert // stored by testResident
		t.Fatal(err)
	}
	id := ctrlchan.ID{PID: int32(os.Getpid()), Ino: ino} //nolint:gosec // a pid
	for range 300 {
		if _, err := ctrlchan.Core().Dial(t.Context(), id); errors.Is(err, ctrlchan.ErrNotServing) {
			return
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatal("the core never read the stop")
}

// testResident is a fake supervisor the core reaches as it reaches a real one: a control channel named (this pid, a fresh
// inode) in the core's registry. Each connection the core attaches arrives on the returned channel; ino names it.
func testResident(t *testing.T) (conns <-chan *net.UnixConn, ino uint64) {
	t.Helper()
	coreChannels.Do(func() { ctrlchan.ForCore(slog.Default()) })
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_SEQPACKET|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	ino = 1000 + residentIno.Add(1)
	if err := ctrlchan.Core().Bind(ctrlchan.ID{PID: int32(os.Getpid()), Ino: ino}, fds[0]); err != nil { //nolint:gosec // a pid
		t.Fatal(err)
	}
	supervisor := fds[1]
	residentEnds.Store(ino, supervisor)
	t.Cleanup(func() { _ = syscall.Close(supervisor) })
	if _, err := syscall.Write(supervisor, []byte{'U'}); err != nil {
		t.Fatal(err)
	}
	out := make(chan *net.UnixConn, 8)
	go func() {
		defer close(out)
		buf, oob := make([]byte, 4), make([]byte, syscall.CmsgSpace(4))
		for {
			_, oobn, _, _, err := syscall.Recvmsg(supervisor, buf, oob, syscall.MSG_CMSG_CLOEXEC)
			if err != nil {
				return
			}
			msgs, _ := syscall.ParseSocketControlMessage(oob[:oobn])
			for i := range msgs {
				got, _ := syscall.ParseUnixRights(&msgs[i])
				for _, fd := range got {
					f := os.NewFile(uintptr(fd), "attached")
					c, ferr := net.FileConn(f)
					_ = f.Close()
					if uc, ok := c.(*net.UnixConn); ferr == nil && ok {
						out <- uc
					}
				}
			}
		}
	}()
	// The registry reads 'U' on its own goroutine: under load a first call could find the channel not serving yet. Wait
	// as a caller would, then drop the probe's connection, so the caller's first connection is the first on out.
	for i := 0; ; i++ {
		probe, err := ctrlchan.Core().Dial(t.Context(), ctrlchan.ID{PID: int32(os.Getpid()), Ino: ino}) //nolint:gosec // a pid
		if err == nil {
			_ = probe.Close()
			break
		}
		if !errors.Is(err, ctrlchan.ErrNotServing) || i == 500 {
			t.Fatal(err)
		}
		time.Sleep(10 * time.Millisecond)
	}
	_ = (<-out).Close()
	return out, ino
}

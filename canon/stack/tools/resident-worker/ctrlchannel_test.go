package main

import (
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
)

// The control channel is the only way in: the server has no listening socket at all, so no connection can reach it except
// one the core attached on the channel it handed this supervisor.
func TestTheServerListensNowhere(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	ping(t, f)
	entries, _ := os.ReadDir("/proc/self/fd")
	for _, e := range entries {
		fd, err := strconv.Atoi(e.Name())
		if err != nil {
			continue
		}
		if listening, err := syscall.GetsockoptInt(fd, syscall.SOL_SOCKET, syscall.SO_ACCEPTCONN); err != nil || listening == 0 {
			continue
		}
		sa, _ := syscall.Getsockname(fd)
		if u, ok := sa.(*syscall.SockaddrUnix); ok && u.Name == f.sock {
			continue // the fake core's own listener
		}
		t.Fatalf("descriptor %d is a listening socket (%v): a connection could arrive without the channel", fd, sa)
	}
	_ = filepath.WalkDir(f.state, func(p string, d os.DirEntry, err error) error {
		if err == nil && d.Type()&os.ModeSocket != 0 {
			t.Errorf("a socket file under the state: %s", p)
		}
		return nil
	})
}

// closedByServer: the peer end of something the server was handed reads EOF once every other copy is closed.
func closedByServer(t *testing.T, fd int) bool {
	t.Helper()
	tv := syscall.NsecToTimeval(int64(2 * time.Second))
	_ = syscall.SetsockoptTimeval(fd, syscall.SOL_SOCKET, syscall.SO_RCVTIMEO, &tv)
	var b [1]byte
	n, err := readRetryingEINTR(func() (int, error) { return syscall.Read(fd, b[:]) })
	return n == 0 && err == nil
}

// Anything on the channel but one attach byte with exactly one connected stream socket is dropped, with every descriptor it
// carried, and costs no slot.
func TestAMalformedAttachIsDroppedWithItsDescriptors(t *testing.T) {
	f := newFixture(t)
	srv := serveWith(t, f, echo, nil)
	stream := func() (keep, send int) {
		fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM|syscall.SOCK_CLOEXEC, 0)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = syscall.Close(fds[0]) })
		return fds[0], fds[1]
	}
	// no descriptor at all
	attachOn(t, f.coreEnd, []byte{ctrlAttach})
	// another first byte
	k1, s1 := stream()
	attachOn(t, f.coreEnd, []byte{'X'}, s1)
	// a longer body
	k2, s2 := stream()
	attachOn(t, f.coreEnd, []byte{ctrlAttach, ctrlAttach}, s2)
	// two sockets in one message
	k3, s3 := stream()
	k4, s4 := stream()
	attachOn(t, f.coreEnd, []byte{ctrlAttach}, s3, s4)
	// a datagram socket
	dg, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_DGRAM|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = syscall.Close(dg[0]) })
	attachOn(t, f.coreEnd, []byte{ctrlAttach}, dg[1])
	// a pipe
	var p [2]int
	if err := syscall.Pipe2(p[:], syscall.O_CLOEXEC); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = syscall.Close(p[0]) })
	attachOn(t, f.coreEnd, []byte{ctrlAttach}, p[1])
	for i, keep := range []int{k1, k2, k3, k4, p[0]} {
		if !closedByServer(t, keep) {
			t.Errorf("message %d: the server kept a descriptor it refused", i)
		}
	}
	srv.mu.Lock()
	held := len(srv.conns)
	srv.mu.Unlock()
	if held != 0 {
		t.Fatalf("%d slots held by refused messages", held)
	}
	ping(t, f) // a well-formed attach is still served
}

// More connections than MAX_CLIENTS: the extra ones are closed at once, the rest served.
func TestAttachedConnectionsBeyondTheCapAreClosed(t *testing.T) {
	f := newFixture(t)
	srv := serveWith(t, f, echo, nil)
	for range ctrlMaxClients {
		f.dial(t)
	}
	time.Sleep(100 * time.Millisecond)
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = syscall.Close(fds[0]) }()
	attachOn(t, f.coreEnd, []byte{ctrlAttach}, fds[1])
	if !closedByServer(t, fds[0]) {
		t.Fatal("a connection beyond the cap was kept")
	}
	srv.mu.Lock()
	held := len(srv.conns)
	srv.mu.Unlock()
	if held != ctrlMaxClients {
		t.Fatalf("%d connections held, want %d", held, ctrlMaxClients)
	}
}

// A stop tells the core (ctrlStopped), leaves the supervisor's channel open and close-on-exec, and a new server on the same
// channel (Python parked again) serves again.
func TestAStopKeepsTheChannelForTheNextServer(t *testing.T) {
	f := newFixture(t)
	channel := newChannel(t)
	srv, err := startCtrlServer(channel[1], f.key, echo, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	f.coreEnd = channel[0]
	if readStatus(t, f.coreEnd) != ctrlServing {
		t.Fatal("no serving status")
	}
	ping(t, f)
	srv.close()
	if got := readStatus(t, f.coreEnd); got != ctrlStopped {
		t.Fatalf("status after close = %q, want stopped", got)
	}
	flags, err := fcntlGetfd(channel[1]) //nolint:gosec // G602: newChannel returns a [2]int
	if err != nil || flags&syscall.FD_CLOEXEC == 0 {
		t.Fatalf("the supervisor's channel after close: flags %d, %v", flags, err)
	}
	srv2, err := startCtrlServer(channel[1], f.key, echo, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer srv2.close()
	if readStatus(t, f.coreEnd) != ctrlServing {
		t.Fatal("no serving status from the second server")
	}
	f.srv = srv2
	ping(t, f)
}

// The channel and every attached connection are close-on-exec in the supervisor: a child it starts holds none of them
// (a child of this process lists its own descriptors).
func TestNoChildInheritsTheChannelOrAConnection(t *testing.T) {
	if os.Getenv("FROSTLINE_TEST_LIST_FDS") == "1" {
		entries, _ := os.ReadDir("/proc/self/fd")
		var names []string
		for _, e := range entries {
			target, _ := os.Readlink("/proc/self/fd/" + e.Name())
			names = append(names, e.Name()+"="+target)
		}
		_, _ = os.Stdout.WriteString(strings.Join(names, " ") + "\n")
		return
	}
	f := newFixture(t)
	channel := newChannel(t)
	if err := setCloexec(channel[1], false); err != nil { // as Python's exec leaves it
		t.Fatal(err)
	}
	t.Cleanup(func() { ctrlChannel = -1 })
	srv, err := startCtrlServer(adoptChannel(map[string]any{"ctrl_fd": float64(channel[1])}), f.key, echo, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(srv.close)
	f.coreEnd, f.srv = channel[0], srv
	readStatus(t, f.coreEnd)
	ping(t, f)
	f.dial(t) // one more connection, open while the child starts
	cmd := exec.Command(os.Args[0], "-test.run=^TestNoChildInheritsTheChannelOrAConnection$")
	cmd.Env = append(os.Environ(), "FROSTLINE_TEST_LIST_FDS=1")
	out, err := cmd.Output()
	if err != nil {
		t.Fatal(err)
	}
	line := strings.SplitN(string(out), "\n", 2)[0]
	for _, name := range strings.Fields(line) {
		if strings.Contains(name, "=socket:") { // the channel and every connection are sockets; the child opened none
			t.Fatalf("the child holds a socket: %s (all: %s)", name, line)
		}
	}
	if !strings.Contains(line, "0=") {
		t.Fatalf("the child listed nothing: %q", line)
	}
}

// adoptChannel takes only a seqpacket socket named by a whole number >= 3, and makes it close-on-exec.
func TestAdoptChannelChecksTheDescriptor(t *testing.T) {
	t.Cleanup(func() { ctrlChannel = -1 })
	channel := newChannel(t)
	if err := setCloexec(channel[1], false); err != nil {
		t.Fatal(err)
	}
	if got := adoptChannel(map[string]any{"ctrl_fd": float64(channel[1])}); got != channel[1] || ctrlChannel != channel[1] {
		t.Fatalf("adopt = %d, ctrlChannel %d", got, ctrlChannel)
	}
	if flags, _ := fcntlGetfd(channel[1]); flags&syscall.FD_CLOEXEC == 0 {
		t.Fatal("the adopted channel is inheritable")
	}
	ctrlChannel = -1
	fds, _ := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM|syscall.SOCK_CLOEXEC, 0)
	defer func() { _ = syscall.Close(fds[0]) }()
	defer func() { _ = syscall.Close(fds[1]) }()
	for _, rec := range []map[string]any{{}, {"ctrl_fd": float64(fds[0])}, {"ctrl_fd": 2.0}, {"ctrl_fd": 3.5}, {"ctrl_fd": "5"}} {
		if got := adoptChannel(rec); got != -1 || ctrlChannel != -1 {
			b, _ := json.Marshal(rec)
			t.Fatalf("adopted %s: %d", b, got)
		}
	}
}

// When the core's end is gone for good, attaching ends; connections already attached keep being served.
func TestTheCoreClosingTheChannelEndsOnlyAttaching(t *testing.T) {
	f := newFixture(t)
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_SEQPACKET|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = syscall.Close(fds[1]) }()
	srv, err := startCtrlServer(fds[1], f.key, echo, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer srv.close()
	f.coreEnd = fds[0]
	readStatus(t, f.coreEnd)
	c := f.dial(t)
	_ = syscall.Close(f.coreEnd)
	time.Sleep(50 * time.Millisecond)
	if r := call(t, c, 1, "ping", map[string]any{}); r == nil || r["result"] == nil {
		t.Fatalf("an attached connection stopped being served: %v", r)
	}
}

package ctrlchan

import (
	"context"
	"errors"
	"net"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

func pair(t *testing.T, typ int) (core, supervisor int) {
	t.Helper()
	fds, err := syscall.Socketpair(syscall.AF_UNIX, typ|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	return fds[0], fds[1]
}

func eventually(t *testing.T, what string, ok func() bool) {
	t.Helper()
	for end := time.Now().Add(3 * time.Second); time.Now().Before(end); time.Sleep(5 * time.Millisecond) {
		if ok() {
			return
		}
	}
	t.Fatalf("never: %s", what)
}

// receiveAttach is the supervisor's side: one message, its body and descriptors.
func receiveAttach(t *testing.T, fd int) ([]byte, []int) {
	t.Helper()
	tv := syscall.NsecToTimeval(int64(2 * time.Second))
	_ = syscall.SetsockoptTimeval(fd, syscall.SOL_SOCKET, syscall.SO_RCVTIMEO, &tv)
	buf, oob := make([]byte, 16), make([]byte, syscall.CmsgSpace(16))
	n, oobn, _, _, err := syscall.Recvmsg(fd, buf, oob, syscall.MSG_CMSG_CLOEXEC)
	if err != nil {
		t.Fatal(err)
	}
	var fds []int
	msgs, _ := syscall.ParseSocketControlMessage(oob[:oobn])
	for i := range msgs {
		got, _ := syscall.ParseUnixRights(&msgs[i])
		fds = append(fds, got...)
	}
	return buf[:n], fds
}

func TestADialReachesOnlyTheSupervisorThatServes(t *testing.T) {
	r := New("", nil)
	core, sup := pair(t, syscall.SOCK_SEQPACKET)
	defer func() { _ = syscall.Close(sup) }()
	id := ID{PID: 1234, Ino: 99}
	if err := r.Bind(id, core); err != nil {
		t.Fatal(err)
	}
	if _, err := r.Dial(context.Background(), id); !errors.Is(err, ErrNotServing) {
		t.Fatalf("dial before the server runs: %v", err)
	}
	var none *Registry
	if r.Serving(ID{PID: 1, Ino: 1}) != nil || none.Serving(id) != nil {
		t.Fatal("a supervisor with no channel is known to serve or not")
	}
	serving := r.Serving(id)
	select {
	case <-serving:
		t.Fatal("it serves before it said so")
	default:
	}
	_, _ = syscall.Write(sup, []byte{servingByte})
	select {
	case <-serving: // whoever waited is woken
	case <-time.After(3 * time.Second):
		t.Fatal("nobody was told that it serves")
	}
	eventually(t, "serving", func() bool {
		r.mu.Lock()
		c := r.byID[id]
		r.mu.Unlock()
		c.mu.Lock()
		defer c.mu.Unlock()
		return c.serving
	})
	conn, err := r.Dial(context.Background(), id)
	if err != nil {
		t.Fatalf("dial once serving: %v", err)
	}
	defer func() { _ = conn.Close() }()
	body, fds := receiveAttach(t, sup)
	if string(body) != "A" || len(fds) != 1 {
		t.Fatalf("attach message %q with %d descriptors", body, len(fds))
	}
	if _, err := syscall.Write(fds[0], []byte("hi")); err != nil {
		t.Fatal(err)
	}
	got := make([]byte, 2)
	_ = conn.SetReadDeadline(time.Now().Add(2 * time.Second))
	if _, err := conn.Read(got); err != nil || string(got) != "hi" {
		t.Fatalf("the attached socket is not the caller's peer: %q %v", got, err)
	}
	_ = syscall.Close(fds[0])
	// a reused pid is another supervisor: its inode differs
	if _, err := r.Dial(context.Background(), ID{PID: 1234, Ino: 100}); !errors.Is(err, ErrNoChannel) {
		t.Fatalf("a dial by pid alone: %v", err)
	}
	_, _ = syscall.Write(sup, []byte{stoppedByte})
	eventually(t, "not serving after D", func() bool {
		_, err := r.Dial(context.Background(), id)
		return errors.Is(err, ErrNotServing)
	})
	select {
	case <-r.Serving(id):
		t.Fatal("a server that stopped is known to serve")
	default:
	}
}

func TestTheSupervisorEndingDropsItsChannel(t *testing.T) {
	r := New("", nil)
	core, sup := pair(t, syscall.SOCK_SEQPACKET)
	id := ID{PID: 7, Ino: 8}
	if err := r.Bind(id, core); err != nil {
		t.Fatal(err)
	}
	if !r.Holds(id) || r.Holds(ID{PID: 7, Ino: 9}) { // held before it serves; a reused pid is another supervisor
		t.Fatal("the channel of a living supervisor is not held, or another one's is")
	}
	_, _ = syscall.Write(sup, []byte{servingByte})
	_ = syscall.Close(sup)
	eventually(t, "the channel dropped", func() bool { return r.Len() == 0 && !r.Holds(id) })
	if _, err := r.Dial(context.Background(), id); !errors.Is(err, ErrNoChannel) {
		t.Fatalf("dial after the end: %v", err)
	}
}

func TestBindRefusesAnythingButAChannel(t *testing.T) {
	r := New("", nil)
	stream, peer := pair(t, syscall.SOCK_STREAM)
	defer func() { _ = syscall.Close(peer) }()
	if r.Bind(ID{PID: 1, Ino: 1}, stream) == nil {
		t.Fatal("a stream socket was bound")
	}
	if n, err := syscall.Read(peer, make([]byte, 1)); n != 0 || err != nil {
		t.Fatalf("the refused descriptor was kept open: %d %v", n, err)
	}
	core, sup := pair(t, syscall.SOCK_SEQPACKET)
	defer func() { _ = syscall.Close(sup) }()
	if r.Bind(ID{PID: 0, Ino: 1}, core) == nil || r.Len() != 0 {
		t.Fatal("a channel without a pid was bound")
	}
}

// A step's return socket: well-formed records bind, anything else is dropped with its descriptors.
func TestReadReturnsBindsOnlyWellFormedRecords(t *testing.T) {
	r := New("", nil)
	coreEnd, stepEnd := pair(t, syscall.SOCK_SEQPACKET)
	defer func() { _ = syscall.Close(coreEnd) }()
	send := func(body string, fds ...int) {
		var oob []byte
		if len(fds) > 0 {
			oob = syscall.UnixRights(fds...)
		}
		if err := syscall.Sendmsg(stepEnd, []byte(body), oob, nil, 0); err != nil {
			t.Fatal(err)
		}
		for _, fd := range fds {
			_ = syscall.Close(fd)
		}
	}
	good, goodSup := pair(t, syscall.SOCK_SEQPACKET)
	defer func() { _ = syscall.Close(goodSup) }()
	send(`{"pid":41,"ino":42}`, good)
	send(`{"pid":43,"ino":44}`) // no descriptor
	a, aSup := pair(t, syscall.SOCK_SEQPACKET)
	b, bSup := pair(t, syscall.SOCK_SEQPACKET)
	send(`{"pid":45,"ino":46}`, a, b) // two
	c, cSup := pair(t, syscall.SOCK_SEQPACKET)
	send(`{"pid":47}`, c) // no inode
	d, dSup := pair(t, syscall.SOCK_STREAM)
	send(`{"pid":49,"ino":50}`, d) // not a channel
	_ = syscall.Close(stepEnd)
	if got := r.ReadReturns(coreEnd); got != 1 || r.Len() != 1 {
		t.Fatalf("bound %d (held %d), want 1", got, r.Len())
	}
	for i, peer := range []int{aSup, bSup, cSup, dSup} {
		tv := syscall.NsecToTimeval(int64(time.Second))
		_ = syscall.SetsockoptTimeval(peer, syscall.SOL_SOCKET, syscall.SO_RCVTIMEO, &tv)
		if n, err := syscall.Read(peer, make([]byte, 1)); n != 0 || err != nil {
			t.Errorf("refused record %d kept its channel open: %d %v", i, n, err)
		}
		_ = syscall.Close(peer)
	}
}

// The fd store: a bound channel is stored by name; its end removes the name; a restarted core adopts what it is handed.
func TestChannelsLiveInTheFdStoreAndAreAdopted(t *testing.T) {
	addr := filepath.Join(t.TempDir(), "notify")
	ln, err := net.ListenUnixgram("unixgram", &net.UnixAddr{Name: addr, Net: "unixgram"})
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = ln.Close() }()
	r := New(addr, nil)
	core, sup := pair(t, syscall.SOCK_SEQPACKET)
	id := ID{PID: 300, Ino: 301}
	if bindErr := r.Bind(id, core); bindErr != nil {
		t.Fatal(bindErr)
	}
	read := func() (string, []int) {
		_ = ln.SetReadDeadline(time.Now().Add(2 * time.Second))
		buf, oob := make([]byte, 256), make([]byte, syscall.CmsgSpace(4))
		n, oobn, _, _, readErr := ln.ReadMsgUnix(buf, oob)
		if readErr != nil {
			t.Fatal(readErr)
		}
		var fds []int
		msgs, _ := syscall.ParseSocketControlMessage(oob[:oobn])
		for i := range msgs {
			got, _ := syscall.ParseUnixRights(&msgs[i])
			fds = append(fds, got...)
		}
		return string(buf[:n]), fds
	}
	state, fds := read()
	if state != "FDSTORE=1\nFDNAME=sv-300-301\n" || len(fds) != 1 || !IsChannel(fds[0]) {
		t.Fatalf("store message %q with %d descriptors", state, len(fds))
	}
	stored := fds[0] // what systemd holds: a restarted core is handed it
	// the restarted core
	r2 := New("", nil)
	if n := r2.Adopt([]Stored{{Name: "sv-300-301", FD: stored}}); n != 1 {
		t.Fatalf("adopted %d", n)
	}
	other, otherPeer := pair(t, syscall.SOCK_SEQPACKET)
	defer func() { _ = syscall.Close(otherPeer) }()
	if n := r2.Adopt([]Stored{{Name: "sv-x-1", FD: other}}); n != 0 {
		t.Fatalf("adopted %d of names that are no channel", n)
	}
	if n, readErr := syscall.Read(otherPeer, make([]byte, 1)); n != 0 || readErr != nil {
		t.Fatalf("a refused stored descriptor stayed open: %d %v", n, readErr)
	}
	select {
	case <-r2.Serving(id):
	default:
		t.Fatal("an adopted supervisor does not count as serving")
	}
	conn, err := r2.Dial(context.Background(), id)
	if err != nil {
		t.Fatalf("dial on an adopted channel: %v", err)
	}
	_ = conn.Close()
	if body, got := receiveAttach(t, sup); string(body) != "A" || len(got) != 1 {
		t.Fatalf("the adopted channel's attach: %q %d", body, len(got))
	} else {
		_ = syscall.Close(got[0])
	}
	_ = syscall.Close(sup)
	state, _ = read()
	if !strings.HasPrefix(state, "FDSTOREREMOVE=1\nFDNAME=sv-300-301") {
		t.Fatalf("no store removal at the end: %q", state)
	}
}

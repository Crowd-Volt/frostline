package main

// REVIEW-1422 regression tests: each one fails when its fix is reverted.

import (
	"encoding/binary"
	"encoding/json"
	"io"
	"net"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"syscall"
	"testing"
	"time"
	"unsafe"
)

func relaunch(t *testing.T, f *fixture) {
	t.Helper()
	if err := os.Rename(f.frames, f.frames+".g1"); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(f.frames, 0o700); err != nil {
		t.Fatal(err)
	}
}

func noFile(t *testing.T, path string) {
	t.Helper()
	if _, err := os.Stat(path); err == nil {
		t.Fatalf("%s was written", path)
	}
}

// H2: a relaunch between opening frames/ and counting its generation never pairs the old generation with the new
// mailbox.
func TestPinNeverPairsAGenerationWithAnotherMailbox(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	defer func() { pinHook = nil }()
	pinHook = func() { pinHook = nil; relaunch(t, f) }
	r := call(t, f.dial(t), 1, "tree", map[string]any{"all_nodes": false, "hit": false})
	if e, ok := r["error"].(map[string]any); !ok || e["code"] != "unavailable" {
		t.Fatal(r)
	}
	noFile(t, filepath.Join(f.frames, "frostline-text-cmd-1.txt"))
}

// H2: the publication itself is fenced: a relaunch after pinning sends nothing, to either mailbox.
func TestARelaunchBeforePublicationSendsNothing(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	defer func() { publishHook = nil }()
	publishHook = func() { publishHook = nil; relaunch(t, f) }
	r := call(t, f.dial(t), 1, "tap", map[string]any{"x": 1, "y": 1, "hold_ms": 0})
	if e, ok := r["error"].(map[string]any); !ok || e["code"] != "unavailable" {
		t.Fatal(r)
	}
	noFile(t, filepath.Join(f.frames, "frostline-input-plan-1.bin"))
	noFile(t, filepath.Join(f.frames+".g1", "frostline-input-plan-1.bin"))
}

// M2: a server that is stopping grants no lock and writes nothing, even when the lock is free.
func TestACancelledCallTakesNoLockAndSendsNothing(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	_, err := f.dev.dispatch("tap", map[string]json.RawMessage{"x": json.RawMessage("1"), "y": json.RawMessage("1"),
		"hold_ms": json.RawMessage("0")}, nil, time.Now().Add(5*time.Second), func() bool { return true })
	if code(err) != "no-session" {
		t.Fatal(err)
	}
	noFile(t, filepath.Join(f.frames, "frostline-input-plan-1.bin"))
}

// M4: a dispatcher panic releases its work slot.
func TestAPanickingDispatchReleasesItsWorkSlot(t *testing.T) {
	f := newFixture(t)
	serveWith(t, f, func(string, map[string]json.RawMessage, map[string]any, time.Time, func() bool) (map[string]any, error) {
		panic("adapter fault")
	}, nil)
	c := f.dial(t)
	for i := range ctrlMaxWork + 2 {
		start := time.Now()
		r := call(t, c, i+1, "tree", map[string]any{"all_nodes": false, "hit": false})
		if e, ok := r["error"].(map[string]any); !ok || e["code"] != "internal" || time.Since(start) > time.Second {
			t.Fatalf("call %d: %v after %v", i+1, r, time.Since(start))
		}
	}
}

// M4: a panic after a version-2 tap is admitted leaves its entry finished (seen, no receipt), never in flight.
func TestAPanicAfterAdmissionFinishesTheEntry(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	defer func() { tapAdmitHook = nil }()
	tapAdmitHook = func() { panic("after admission") }
	r := callV2(t, f, 1, "ping", map[string]any{})["result"].(map[string]any)
	callV2(t, f, 2, "tap", map[string]any{"x": 1, "y": 2, "hold_ms": 0, "rid": "p", "epoch": r["epoch"], "generation": r["generation"]})
	f.dev.log.mu.Lock()
	e := f.dev.log.entries["p"]
	f.dev.log.mu.Unlock()
	if e == nil || e.inFlight {
		t.Fatalf("entry %+v", e)
	}
}

// M4: a failed duplication of the replacement directory keeps the old pin intact (never a closed descriptor recorded).
func TestAFailedRepinKeepsTheOldPin(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	old, oldKey := f.dev.pinFd, f.dev.pinKey
	relaunch(t, f)
	f.writeSession(t, map[string]any{"id": "test", "state": "ready", "t_up": 1.5, "frames": f.frames, "generation": 2})
	defer func() { dupFD = syscall.Dup }()
	dupFD = func(int) (int, error) { return -1, syscall.EMFILE }
	r := call(t, f.dial(t), 1, "tree", map[string]any{"all_nodes": false, "hit": false})
	if e, ok := r["error"].(map[string]any); !ok || e["code"] != "unavailable" {
		t.Fatal(r)
	}
	if f.dev.pinFd != old || f.dev.pinKey != oldKey {
		t.Fatal("the pin changed although its replacement failed")
	}
	if _, err := fcntlGetfd(old); err != nil {
		t.Fatalf("the recorded pin descriptor was closed: %v", err)
	}
}

func fcntlGetfd(fd int) (int, error) {
	r, _, e := syscall.Syscall(syscall.SYS_FCNTL, uintptr(fd), syscall.F_GETFD, 0)
	if e != 0 {
		return 0, e
	}
	return int(r), nil
}

// M5: a worker blocked writing to a reader that never reads ends once the drain is over.
func TestShutdownEndsAWorkerBlockedOnASlowReader(t *testing.T) {
	f := newFixture(t)
	// The reply is twice what the worker's end of the connection buffers, so the worker cannot finish writing it to a reader that
	// takes 4 bytes. It is sized from that buffer, not ctrlMaxNodes: 50,000 nodes (5.6 MB) took 1.6-4.9 s to encode under -race on
	// an idle box, and more than the 30 s below on a loaded check runner (12-10: "the reply never started").
	label := strings.Repeat("x", 64<<10)
	big := make([]any, 2*sendBuffer(t)/len(label)+1)
	if len(big)*len(label) > ctrlMaxResponse-4096 {
		t.Fatalf("this box buffers %d bytes on a unix connection: no reply within ctrlMaxResponse blocks its writer", sendBuffer(t))
	}
	for i := range big {
		big[i] = map[string]any{"label": label}
	}
	srv := serveWith(t, f, func(string, map[string]json.RawMessage, map[string]any, time.Time, func() bool) (map[string]any, error) {
		return map[string]any{"status": "ok", "nodes": big}, nil
	}, nil)
	c := f.dial(t)
	b, _ := frame(map[string]any{"jsonrpc": "2.0", "id": 1, "method": "tree", "params": map[string]any{"all_nodes": false, "hit": false}}, ctrlMaxRequest)
	_, _ = c.Write(b) // and read only the first bytes of the multi-megabyte reply: the worker is then writing, and blocks
	// The shutdown starts once the worker is writing. A fixed 300 ms wait was not enough on a starved box: the worker was still
	// building the reply, and finished it after the drain and the conns' close ("a worker outlived the shutdown", 12-08).
	var head [4]byte
	_ = c.SetReadDeadline(time.Now().Add(30 * time.Second))
	if _, err := io.ReadFull(c, head[:]); err != nil {
		t.Fatalf("the reply never started: %v", err)
	}
	srv.close()
	done := make(chan struct{})
	go func() { srv.wg.Wait(); close(done) }()
	select {
	case <-done:
	case <-time.After(500 * time.Millisecond):
		t.Fatal("a worker outlived the shutdown")
	}
}

// sendBuffer is what a unix stream connection's writing end holds by default, its SO_SNDBUF (the server sets no buffer sizes; the
// reader's SO_RCVBUF has no effect on a unix socket, unix(7)): a reply longer than this blocks its writer until the reader reads.
func sendBuffer(t *testing.T) int {
	t.Helper()
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = syscall.Close(fds[0]); _ = syscall.Close(fds[1]) }()
	n, err := syscall.GetsockoptInt(fds[0], syscall.SOL_SOCKET, syscall.SO_SNDBUF)
	if err != nil {
		t.Fatal(err)
	}
	return n
}

// M5: a call waiting for a work slot ends at shutdown, not at the end of its wait.
func TestAWaitForAWorkSlotEndsAtShutdown(t *testing.T) {
	f := newFixture(t)
	release := make(chan struct{})
	var holding atomic.Int32
	// the slot holders ignore the cancellation (a slow device step): only the wait itself can end the third call early
	srv := serveWith(t, f, func(string, map[string]json.RawMessage, map[string]any, time.Time, func() bool) (map[string]any, error) {
		holding.Add(1)
		<-release
		return map[string]any{"status": "ok"}, nil
	}, nil)
	defer close(release)
	for i := range ctrlMaxWork {
		c := f.dial(t)
		b, _ := frame(map[string]any{"jsonrpc": "2.0", "id": i + 1, "method": "tree", "params": map[string]any{"all_nodes": false, "hit": false}}, ctrlMaxRequest)
		_, _ = c.Write(b)
	}
	// Both slots are held before the third call comes, and its request is read before the shutdown: it is in the slot wait. Two
	// fixed 100 ms waits were not enough on a starved runner: the third call was not yet served, and ended only when the drain
	// closed every connection, 3.0 s after shutdown began (12-10).
	until(t, "both slots to be held", func() bool { return holding.Load() == ctrlMaxWork })
	waiter := f.dial(t)
	b, _ := frame(map[string]any{"jsonrpc": "2.0", "id": 1, "method": "tree", "params": map[string]any{"all_nodes": false, "hit": false}}, ctrlMaxRequest)
	_, _ = waiter.Write(b)
	until(t, "the third call's request to be read", func() bool { return unread(t, waiter) == 0 })
	read := time.Now()
	got := make(chan map[string]any, 1)
	go func() {
		_ = waiter.SetReadDeadline(time.Now().Add(30 * time.Second)) // bounds a hang only
		var hdr [4]byte
		var r map[string]any
		if _, err := io.ReadFull(waiter, hdr[:]); err == nil {
			body := make([]byte, binary.BigEndian.Uint32(hdr[:]))
			if _, err := io.ReadFull(waiter, body); err == nil {
				_ = json.Unmarshal(body, &r)
			}
		}
		got <- r
	}()
	began := time.Now()
	go srv.close()
	r := <-got
	e, _ := r["error"].(map[string]any)
	if e != nil && e["code"] == "busy" && began.Sub(read) >= ctrlWorkWait {
		t.Skipf("the test was held %v between the read and the shutdown: the wait ended first, as it should", began.Sub(read))
	}
	// only the slot wait's own end at shutdown answers this: a wait that ran out says busy, and a call the drain ended has no answer
	if e == nil || e["code"] != "no-session" || e["message"] != "the device control server is stopping; nothing was sent" {
		t.Fatalf("the slot wait ended with %v, not at shutdown", r)
	}
}

// until waits for cond, and fails the test after 30 s (a hang, not a slow box).
func until(t *testing.T, what string, cond func() bool) {
	t.Helper()
	for deadline := time.Now().Add(30 * time.Second); !cond(); time.Sleep(time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatalf("waited 30 s for %s", what)
		}
	}
}

// unread is how many bytes c sent that its peer has not read yet (TIOCOUTQ: a unix stream socket's queued bytes are charged to
// the sender until the reader takes them).
func unread(t *testing.T, c net.Conn) int {
	t.Helper()
	raw, err := c.(*net.UnixConn).SyscallConn() //nolint:forcetypeassert // f.dial dials unix
	if err != nil {
		t.Fatal(err)
	}
	var n int32
	var errno syscall.Errno
	if err := raw.Control(func(fd uintptr) {
		_, _, errno = syscall.Syscall(syscall.SYS_IOCTL, fd, syscall.TIOCOUTQ, uintptr(unsafe.Pointer(&n)))
	}); err != nil || errno != 0 {
		t.Fatalf("TIOCOUTQ: %v %v", err, errno)
	}
	return int(n)
}

// L1: a refused version-2 tap expires no screen refs.
func TestARefusedTapExpiresNoRefs(t *testing.T) {
	f := newFixture(t)
	run := t.TempDir()
	_ = os.WriteFile(filepath.Join(run, "rows.json"), []byte(`{"active":true}`), 0o600)
	f.writeSession(t, map[string]any{"id": "test", "state": "ready", "t_up": 1.5, "frames": f.frames, "run": run})
	f.start(t)
	r := callV2(t, f, 1, "ping", map[string]any{})["result"].(map[string]any)
	callV2(t, f, 2, "tap", map[string]any{"x": 1, "y": 2, "hold_ms": 0, "rid": "r", "epoch": "0123456789abcdef0123456789abcdef", "generation": r["generation"]})
	if b, _ := os.ReadFile(filepath.Join(run, "rows.json")); !strings.Contains(string(b), `"active":true`) {
		t.Fatalf("a refused tap expired the refs: %s", b)
	}
}

// L2: request ids increase per connection; a repeated or smaller id closes it.
func TestRequestIDsIncreasePerConnection(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	c := f.dial(t)
	if r := call(t, c, 5, "ping", map[string]any{}); r == nil {
		t.Fatal("no answer")
	}
	if r := call(t, c, 5, "ping", map[string]any{}); r != nil {
		t.Fatalf("a repeated id was answered: %v", r)
	}
}

// M5: directory enumeration is bounded.
func TestDirectoryEnumerationIsBounded(t *testing.T) {
	dir := t.TempDir()
	for i := range 40 {
		_ = os.WriteFile(filepath.Join(dir, "f"+strings.Repeat("x", i)), nil, 0o600)
	}
	if n := len(readNamesCapped(dir, 7)); n != 7 {
		t.Fatalf("%d names", n)
	}
	_ = binary.BigEndian
}

// M2: a stopping server is refused the lock itself, free or not (the publication check is a second line, not the first).
func TestACancelledCallIsNotGrantedAFreeLock(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	unlock, err := f.dev.flock("input.lock", time.Now().Add(5*time.Second), func() bool { return true })
	if err == nil {
		unlock()
		t.Fatal("a cancelled call was granted the lock")
	}
}

// VERIFY-1422 M4: a panic while a mailbox lock is held releases the lock.
func TestAPanicUnderAMailboxLockReleasesIt(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	defer func() { publishHook = nil }()
	publishHook = func() { publishHook = nil; panic("inside input.lock") }
	c := f.dial(t)
	if r := call(t, c, 1, "tap", map[string]any{"x": 1, "y": 1, "hold_ms": 0}); r["error"] == nil {
		t.Fatal(r)
	}
	answer(t, f.frames, "frostline-input-plan-1.bin", "frostline-plan-result-1.json", map[string]any{"status": "done"})
	start := time.Now()
	if r := call(t, c, 2, "tap", map[string]any{"x": 1, "y": 1, "hold_ms": 0}); r["result"] == nil || time.Since(start) > 3*time.Second {
		t.Fatalf("the lock stayed held: %v after %v", r, time.Since(start))
	}
}

// VERIFY-1422 M2: after the observer command is written, a failure says it was sent.
func TestAnObserverFailureAfterTheWriteSaysSent(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	_ = os.Mkdir(filepath.Join(f.state, "text-test.n"), 0o700) // the counter cannot be replaced by a file
	r := call(t, f.dial(t), 1, "tree", map[string]any{"all_nodes": false, "hit": false})
	e, ok := r["error"].(map[string]any)
	if !ok || e["data"].(map[string]any)["sent"] != true {
		t.Fatal(r)
	}
	if _, err := os.Stat(filepath.Join(f.frames, "frostline-text-cmd-1.txt")); err != nil {
		t.Fatal("the command was not written")
	}
}

// VERIFY-1422 M2, M5: the bounded scans observe the deadline and the cancellation.
func TestScansObserveCancellation(t *testing.T) {
	dir := t.TempDir()
	_ = os.WriteFile(filepath.Join(dir, "frostline-input-plan-1.bin"), nil, 0o600)
	_ = os.WriteFile(filepath.Join(dir, "uis-initialization-1.json"), []byte(`{"scene_layers":[]}`), 0o600)
	stopped := func() bool { return true }
	if _, err := probeFree(dir, []string{"frostline-input-plan-%d.bin"}, 1, time.Now().Add(time.Minute), stopped); code(err) != "no-session" {
		t.Fatalf("probe: %v", err)
	}
	if _, err := contextFromFrames(dir, time.Now().Add(time.Minute), stopped); code(err) != "no-session" {
		t.Fatalf("context scan: %v", err)
	}
	if _, err := probeFree(dir, []string{"frostline-input-plan-%d.bin"}, 1, time.Now().Add(-time.Second), func() bool { return false }); code(err) != "timeout" {
		t.Fatalf("probe past its deadline: %v", err)
	}
}

// VERIFY-1422 L1: a tap refused at the final publication check expires no refs.
func TestATapRefusedAtTheFinalCheckExpiresNoRefs(t *testing.T) {
	f := newFixture(t)
	run := t.TempDir()
	_ = os.WriteFile(filepath.Join(run, "rows.json"), []byte(`{"active":true}`), 0o600)
	f.writeSession(t, map[string]any{"id": "test", "state": "ready", "t_up": 1.5, "frames": f.frames, "run": run, "context": 12})
	f.start(t)
	defer func() { publishHook = nil }()
	publishHook = func() { publishHook = nil; relaunch(t, f) }
	r := call(t, f.dial(t), 1, "tap", map[string]any{"x": 1, "y": 1, "hold_ms": 0})
	if e, ok := r["error"].(map[string]any); !ok || e["code"] != "unavailable" {
		t.Fatal(r)
	}
	if b, _ := os.ReadFile(filepath.Join(run, "rows.json")); !strings.Contains(string(b), `"active":true`) {
		t.Fatalf("refs expired without a publication: %s", b)
	}
}

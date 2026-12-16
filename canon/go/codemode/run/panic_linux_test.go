//go:build linux

package run

import (
	"context"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	"frostline/codemode/runjson"
)

// panicky is a broker that panics on the first envelope, as a decode bug on guest, core or PNG data would.
type panicky struct{ torn atomic.Bool }

func (*panicky) Handle(context.Context, json.RawMessage) (jsonValue, bool) {
	panic("boom: index out of range")
}
func (p *panicky) Teardown(context.Context) { p.torn.Store(true) }

// socketWorker is a worker whose socket's other end is the test's: no process.
func socketWorker(t *testing.T) (*Worker, *net.UnixConn) {
	t.Helper()
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	conns := make([]*net.UnixConn, 2)
	for i, fd := range fds {
		file := os.NewFile(uintptr(fd), "worker-socket")
		conn, connErr := net.FileConn(file)
		_ = file.Close()
		if connErr != nil {
			t.Fatal(connErr)
		}
		unixConn, isUnix := conn.(*net.UnixConn)
		if !isUnix {
			t.Fatal("not a unix socket")
		}
		conns[i] = unixConn
		t.Cleanup(func() { _ = conn.Close() })
	}
	warm := make(chan error, 1)
	warm <- nil // its prelude frame went out
	return &Worker{started: time.Now(), conn: conns[0], exited: make(chan struct{}), warm: warm}, conns[1]
}

// SEC-3192 F3: the broker runs inside `frostline mcp`, so a panic on one envelope must fail that run, never end the process and
// with it the session, its warm worker and its custody connection. The run reads as an internal failure.
func TestAPanicInTheBrokerFailsTheRunNotTheProcess(t *testing.T) {
	worker, guest := socketWorker(t)
	go func() {
		if _, err := readFrame(guest, maxBoot); err != nil {
			return
		}
		_ = writeFrame(guest, map[string]any{"op": "device", "args": map[string]any{"path": "look", "options": map[string]any{}}}, maxRequest)
	}()
	ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second)
	defer cancel()
	pumped := Pump(ctx, worker, &Boot{Script: "1", Lang: "js", WallMS: 1000, Output: 1000}, &panicky{})
	if !strings.Contains(pumped.Internal, "the run's broker failed: boom: index out of range") {
		t.Fatalf("pumped %+v", pumped)
	}
	f := &finished{started: time.Now(), req: &Request{Timeout: 10}, ended: pumped}
	if kind, message := ending(f, Outcome{}, ""); kind != "internal" || message != pumped.Internal {
		t.Fatalf("ending %q %q", kind, message)
	}
}

// A panic in a group member's call (an inner call of d.all, in a goroutine of its own) fails the run too: it is the run's first
// failure, the stream closes after the reply, and the member's call still ends, so the teardown releases its device lock.
func TestAPanicInAGroupMemberFailsTheRunAndFreesItsLock(t *testing.T) {
	calls := atomic.Int32{}
	caller := &fakeCaller{reply: func(argv []string) jsonValue {
		if calls.Add(1) > 1 { // the custody probe answers; the member's own call panics
			panic("boom in d2's call")
		}
		return runjson.Object{"ok": true, "cmd": "status"}
	}}
	state := t.TempDir()
	b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "r-panic", Device: "d1", State: state, Deadline: time.Now().Add(time.Minute), Timeout: 60})
	if err != nil {
		t.Fatal(err)
	}
	envelope := runjson.Encode(runjson.Object{"op": "group", "args": runjson.Object{"path": "status", "options": runjson.Object{}, "devices": []any{"d2"}}})
	reply, hangup, crash := answer(t.Context(), b, envelope)
	first := b.Outcome().FirstFailed
	if crash != "" || !hangup || first["error"] != "internal" || !strings.Contains(runjson.Text(first["message"]), "boom in d2's call") {
		t.Fatalf("reply %v hangup %v crash %q first failure %v", reply, hangup, crash, first)
	}
	b.mu.Lock()
	inFlight := b.memberCalls["d2"]
	b.mu.Unlock()
	if inFlight != 0 {
		t.Fatalf("d2 has %d calls in flight after its call panicked", inFlight)
	}
	lock := filepath.Join(state, "run-dev-"+DeviceKey("d2")+".lock")
	if fd := tryLock(lock); fd >= 0 { // the run still holds d2, as it holds a member until its end
		_ = syscall.Close(fd)
		t.Fatal("the run never took d2's lock")
	}
	b.Teardown(context.Background())
	if fd := tryLock(lock); fd < 0 {
		t.Fatal("d2's run lock outlived the run")
	} else {
		_ = syscall.Close(fd)
	}
}

// SEC-3192 F4: a run whose context a signal ended (coderun's Shell) is killed at once as at its deadline, then says it was
// cancelled, not that it ran out of time; an MCP call's cancel or the deadline keeps its own words.
func TestASignalledRunSaysItWasCancelled(t *testing.T) {
	ctx, cancel := context.WithCancelCause(t.Context())
	cancel(fmt.Errorf("%w by signal 15", ErrCancelled))
	f := &finished{started: time.Now(), req: &Request{Timeout: 10}, timedOut: true, cancelled: cancelled(ctx)}
	if kind, message := ending(f, Outcome{}, ""); kind != "cancelled" || message != "the run was cancelled by signal 15" {
		t.Fatalf("ending %q %q", kind, message)
	}
	plain, stop := context.WithCancel(t.Context())
	stop()
	if f.cancelled = cancelled(plain); f.cancelled != nil {
		t.Fatalf("a plain cancel is %v", f.cancelled)
	}
	if kind, _ := ending(f, Outcome{}, ""); kind != "timeout" {
		t.Fatalf("ending %q", kind)
	}
}

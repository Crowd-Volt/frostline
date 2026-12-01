package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/service"
)

// helperMain is the test binary as a second process (dispatched from TestMain).
//
//	FROSTLINE_TEST_INHERITED_NNP: the connection is fd 3, inherited from the test; set no_new_privs, then send the call.
//	FROSTLINE_TEST_QUEUED_NNP=SOCK: connect and send a tap on device "held", print "sent", set no_new_privs on one
//	  thread, print "sandboxed", and wait for the exit frame; exit with its code.
func helperMain() bool {
	switch {
	case os.Getenv("FROSTLINE_TEST_INHERITED_NNP") != "":
		f := os.NewFile(3, "conn")
		c, err := net.FileConn(f)
		if err != nil {
			os.Exit(4)
		}
		if _, _, e := syscall.RawSyscall6(syscall.SYS_PRCTL, 38, 1, 0, 0, 0, 0); e != 0 {
			os.Exit(3)
		}
		u, _ := c.(*net.UnixConn)
		os.Exit(exitOf(wire.NewClientConn(u), call("tap", os.Getenv("FROSTLINE_TEST_DEVICE"), `{}`, nil)))
	case os.Getenv("FROSTLINE_TEST_QUEUED_NNP") != "":
		c, err := (&net.Dialer{}).DialContext(context.Background(), "unix", os.Getenv("FROSTLINE_TEST_QUEUED_NNP"))
		if err != nil {
			os.Exit(4)
		}
		u, _ := c.(*net.UnixConn)
		w := wire.NewClientConn(u)
		if w.Send(call("tap", "held", `{}`, nil)) != nil {
			os.Exit(5)
		}
		time.Sleep(300 * time.Millisecond) // the call is admitted and waits in the device queue (accepted comes later)
		_, _ = os.Stdout.WriteString("sent\n")
		done := make(chan struct{})
		go func() {
			runtime.LockOSThread()
			if _, _, e := syscall.RawSyscall6(syscall.SYS_PRCTL, 38, 1, 0, 0, 0, 0); e != 0 {
				os.Exit(3)
			}
			close(done)
			select {}
		}()
		<-done
		_, _ = os.Stdout.WriteString("sandboxed\n")
		os.Exit(exitOf(w, wire.Call{}))
	}
	return false
}

// exitOf sends c (unless it is empty) and returns the exit frame's code (99: no exit frame).
func exitOf(w *wire.Conn, c wire.Call) int { //nolint:gocritic // a test helper
	if c.Verb != "" && w.Send(c) != nil {
		return 98
	}
	for {
		f, _, err := w.Recv()
		if err != nil {
			return 99
		}
		if e, ok := f.(wire.Exit); ok {
			return e.Code
		}
	}
}

// A connection handed to a sandboxed process carries no authority: the call it writes is refused.
func TestAConnectionHandedToASandboxedChildIsRefused(t *testing.T) {
	t.Parallel()
	b := newBox(t, false, time.Second)
	c, err := net.DialUnix("unix", nil, &net.UnixAddr{Name: b.sock, Net: "unix"})
	must(t, err)
	f, err := c.File()
	must(t, err)
	t.Cleanup(func() { _ = f.Close(); _ = c.Close() })
	cmd := exec.CommandContext(t.Context(), os.Args[0], "-test.run=^$") //nolint:gosec // the test binary
	cmd.Env = append(os.Environ(), "FROSTLINE_TEST_INHERITED_NNP=1")
	cmd.ExtraFiles = []*os.File{f}
	err = cmd.Run()
	var ee *exec.ExitError
	if !errorsAs(err, &ee) || ee.ExitCode() != 125 {
		t.Fatalf("the sandboxed child's call: %v", err)
	}
}

func errorsAs(err error, ee **exec.ExitError) bool {
	if ee == nil {
		return false
	}
	return errors.As(err, ee)
}

// A sender that sandboxes itself while its call waits in the device queue is refused when the call would run.
func TestASenderThatSandboxesItselfWhileQueuedIsRefusedAtDispatch(t *testing.T) {
	t.Parallel()
	release := make(chan struct{})
	b := newBoxWith(t, false, time.Second, map[string]service.Handler{
		"tap": func(_ context.Context, c *service.Request) (service.Reply, error) {
			if c.Device == "held" {
				<-release
			}
			return service.Reply{Code: 0}, nil
		},
	})
	holder := dial(t, b.sock)
	must(t, holder.Send(call("tap", "held", `{}`, nil)))
	if f, _, err := holder.Recv(); err != nil || f.Type() != wire.TAccepted {
		t.Fatal(f, err)
	}
	cmd := exec.CommandContext(t.Context(), os.Args[0], "-test.run=^$") //nolint:gosec // the test binary
	cmd.Env = append(os.Environ(), "FROSTLINE_TEST_QUEUED_NNP="+b.sock)
	out, err := cmd.StdoutPipe()
	must(t, err)
	must(t, cmd.Start())
	lines := bufio.NewScanner(out)
	for lines.Scan() && lines.Text() != "sandboxed" {
	}
	close(release) // the held call ends; the queued one would run now
	err = cmd.Wait()
	var ee *exec.ExitError
	if !errorsAs(err, &ee) || ee.ExitCode() != 125 {
		t.Fatalf("queued call of a sender that sandboxed itself: %v", err)
	}
}

// A native handler runs only on a positive grant: a call only the legacy CLI may decide is refused for a Go verb.
func TestANativeHandlerNeverRunsOnADeferral(t *testing.T) {
	t.Parallel()
	ran := false
	var mu sync.Mutex
	b := newBoxWith(t, true, time.Second, map[string]service.Handler{
		"tap": func(context.Context, *service.Request) (service.Reply, error) {
			mu.Lock()
			ran = true
			mu.Unlock()
			return service.Reply{Code: 0}, nil
		},
	})
	r := roundTrip(t, b.sock, call("tap", "free1", `{}`, nil)) // unowned, unreserved: live state decides
	mu.Lock()
	defer mu.Unlock()
	if ran || r.exit == nil || r.exit.Code != 2 || r.exit.Error.Code != wire.CodeDenied {
		t.Fatalf("ran %v, reply %+v", ran, r)
	}
}

func TestRunOwnerOnlyReachesTheCLIAndTheGate(t *testing.T) {
	t.Parallel()
	b := newBox(t, false, time.Second)
	c := call("tap", "d1", `{}`, nil)
	c.RunOwnerOnly = true
	r := roundTrip(t, b.sock, c)
	if r.exit == nil || !strings.HasPrefix(r.out, "argv:--run-owner-only --device d1 tap") {
		t.Fatalf("%+v", r)
	}
	team := newBox(t, true, time.Second)
	c.Device = "free1"
	if r := roundTrip(t, team.sock, c); r.exit == nil || r.exit.Code != 3 || r.accepted || !strings.Contains(r.out, `"error":"no-session"`) {
		t.Fatalf("a run reached an unowned device, or its refusal is not the no-session class: %+v", r)
	}
}

func TestDeviceNamesAreValidatedBeforeAnythingIsQueued(t *testing.T) {
	t.Parallel()
	b := newBox(t, false, time.Second)
	for _, d := range []string{"abcdefghijklmnopq", "a_b", "x.y"} {
		r := roundTrip(t, b.sock, call("tap", d, `{}`, nil))
		if r.exit == nil || r.exit.Error.Code != wire.CodeUsage || r.accepted {
			t.Fatalf("%s: %+v", d, r)
		}
	}
	if n := b.srv.DeviceActors(); n != 0 {
		t.Fatalf("%d scheduler entries", n)
	}
}

// 10,000 sequential calls of one member, on distinct devices, some with a stdin frame the verb does not take, leave no
// goroutines and no scheduler entries behind.
func TestTenThousandSequentialCallsDoNotGrow(t *testing.T) {
	if testing.Short() {
		t.Skip("long")
	}
	// It counts this process's goroutines. Its calls are one after another, and under the race detector more Ps only add
	// contention between them: MEASURED 2026-11-26 on a 16-CPU arm64 box, 45.5 s with 16 and 23.4 s with 2.
	if inOwnProcess(t, "GOMAXPROCS=2") {
		return
	}
	b := newBoxWith(t, false, time.Second, map[string]service.Handler{
		"tap": func(context.Context, *service.Request) (service.Reply, error) { return service.Reply{Code: 0}, nil },
	})
	warm := func(n int) {
		for i := range n {
			w := dial(t, b.sock)
			must(t, w.Send(call("tap", "d"+strconv.Itoa(i), `{}`, nil)))
			if i%3 == 0 {
				_ = w.Send(wire.Stdin{B64: []byte("x")}) // a verb without stdin: the call is cancelled, nothing blocks
			}
			collect(t, w)
			_ = w.Close()
		}
	}
	warm(200)
	time.Sleep(200 * time.Millisecond)
	before := runtime.NumGoroutine()
	warm(10000)
	// A call's reply is sent before its goroutine gives the device back (serveCall's deferred finish), and the device's loop
	// retires its actor when it takes that message: both end a moment after the last reply, and how long a moment is the box's
	// load. So both are waited for together, and the bound is only a guard against a hang (what grows stays grown).
	deadline := time.Now().Add(time.Minute)
	for (runtime.NumGoroutine() > before+5 || b.srv.DeviceActors() != 0) && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	if after := runtime.NumGoroutine(); after > before+5 {
		t.Fatalf("goroutines %d → %d", before, after)
	}
	if n := b.srv.DeviceActors(); n != 0 {
		t.Fatalf("%d scheduler entries after 10k calls", n)
	}
}

// Stopping while connections keep arriving neither panics nor leaves an accepted connection unanswered.
func TestStopRacesWithArrivingConnections(t *testing.T) {
	t.Parallel()
	for range 5 {
		b := newBoxWith(t, false, 200*time.Millisecond, map[string]service.Handler{
			"tap": func(context.Context, *service.Request) (service.Reply, error) { return service.Reply{Code: 0}, nil },
		})
		var wg sync.WaitGroup
		stop := make(chan struct{})
		for range 8 {
			wg.Add(1)
			go func() {
				defer wg.Done()
				for {
					select {
					case <-stop:
						return
					default:
					}
					c, err := net.DialUnix("unix", nil, &net.UnixAddr{Name: b.sock, Net: "unix"})
					if err != nil {
						continue
					}
					w := wire.NewClientConn(c)
					_ = w.SetReadDeadline(time.Now().Add(2 * time.Second))
					_ = w.Send(call("tap", "d1", `{}`, nil))
					_, _, _ = w.Recv()
					_ = w.Close()
				}
			}()
		}
		time.Sleep(50 * time.Millisecond)
		b.srv.Stop()
		close(stop)
		wg.Wait()
	}
}

var _ = json.RawMessage{}

// A handler that does not read its stdin never stops the call from seeing its caller's cancel: stdin is queued, the frame
// reader is never blocked on the handler.
func TestCancelIsReadWhileStdinIsBackedUp(t *testing.T) {
	t.Parallel()
	b := newBoxWith(t, false, time.Second, map[string]service.Handler{
		"mcp": func(ctx context.Context, _ *service.Request) (service.Reply, error) {
			<-ctx.Done() // never reads stdin
			return service.Reply{Code: 130}, nil
		},
	})
	w := dial(t, b.sock)
	must(t, w.Send(call("mcp", "", `{}`, nil)))
	if f, _, err := w.Recv(); err != nil || f.Type() != wire.TAccepted {
		t.Fatal(f, err)
	}
	chunk := make([]byte, wire.MaxChunk)
	for range 8 { // 4 MiB nobody reads: a pipe would have blocked the reader at the first chunk
		must(t, w.Send(wire.Stdin{B64: chunk}))
	}
	must(t, w.Send(wire.Cancel{Reason: "sigint"}))
	// The handler reads no stdin and returns only when its context ends, and the server rewrites the outcome of a deadline
	// or a drain: a plain 130 means the frame reader got past the backlog to the cancel. dial's read deadline started
	// before the 4 MiB was encoded and decoded (over 20 s under -race on a loaded box, so the reply was read with an
	// expired deadline); the guard against a hang starts here, where the wait for the reply starts.
	must(t, w.SetReadDeadline(time.Now().Add(time.Minute)))
	r := collect(t, w)
	if r.exit == nil || r.exit.Code != 130 || r.exit.Error != nil {
		t.Fatalf("the cancel was not read behind the stdin backlog: %+v", r)
	}
}

// The commit check decides admission and authorization from ONE snapshot of the caller policy: a policy change between
// two reads (a revoked principal, a different team flag) can never be split across the two halves.
func TestTheCommitCheckReadsThePolicyOnce(t *testing.T) {
	t.Parallel()
	type seen struct {
		err   error
		reads int64
	}
	got := make(chan seen, 1)
	var reads atomic.Pointer[countingPolicy] // set once the box exists, before the call is sent
	b := newBoxWith(t, false, time.Second, map[string]service.Handler{
		"tap": func(_ context.Context, c *service.Request) (service.Reply, error) {
			n := reads.Load()
			before := n.n.Load()
			err := c.Commit()
			got <- seen{err, n.n.Load() - before}
			return service.Reply{Code: 0}, nil
		},
	})
	reads.Store(b.reads)
	c := dial(t, b.sock)
	must(t, c.Send(call("tap", "alice", `{}`, nil)))
	for {
		f, _, err := c.Recv()
		if err != nil || f == nil {
			t.Fatal(err)
		}
		if f.Type() == wire.TExit {
			break
		}
	}
	if r := <-got; r.err != nil || r.reads != 1 {
		t.Fatalf("the commit check read the policy %d times (%v)", r.reads, r.err)
	}
}

// A start during a kit switch (the installer's lock exists) is refused before the policy, the kit or the socket is used.
func TestServeIsRefusedDuringAKitSwitch(t *testing.T) {
	dir := t.TempDir()
	lock := filepath.Join(dir, "core-switch.lock")
	must(t, os.WriteFile(lock, nil, 0o600))
	defer func(old string) { SwitchLock = old }(SwitchLock)
	SwitchLock = lock
	err := serve([]string{"--callers", filepath.Join(dir, "absent.json"), "--home", dir, "--state", dir})
	if !errors.Is(err, errSwitching) {
		t.Fatalf("serve during a kit switch: %v", err)
	}
	must(t, os.Remove(lock))
	if err := serve([]string{"--callers", filepath.Join(dir, "absent.json"), "--home", dir, "--state", dir}); errors.Is(err, errSwitching) {
		t.Fatal("refused with no switch in progress")
	}
}

// The handed-connection refusal happens when the call arrives, before it is queued: a sandboxed writer is refused at once
// even while its device is busy, never parked in the device queue until dispatch.
func TestAHandedConnectionIsRefusedBeforeItIsQueued(t *testing.T) {
	t.Parallel()
	release := make(chan struct{})
	b := newBoxWith(t, false, time.Second, map[string]service.Handler{
		"tap": func(_ context.Context, c *service.Request) (service.Reply, error) {
			if c.Device == "held" {
				<-release
			}
			return service.Reply{Code: 0}, nil
		},
	})
	t.Cleanup(func() { close(release) })
	holder := dial(t, b.sock)
	must(t, holder.Send(call("tap", "held", `{}`, nil)))
	if f, _, err := holder.Recv(); err != nil || f.Type() != wire.TAccepted {
		t.Fatal(f, err)
	}
	c, err := net.DialUnix("unix", nil, &net.UnixAddr{Name: b.sock, Net: "unix"})
	must(t, err)
	f, err := c.File()
	must(t, err)
	t.Cleanup(func() { _ = f.Close(); _ = c.Close() })
	ctx, cancel := context.WithTimeout(t.Context(), 3*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, os.Args[0], "-test.run=^$") //nolint:gosec // the test binary
	cmd.Env = append(os.Environ(), "FROSTLINE_TEST_INHERITED_NNP=1", "FROSTLINE_TEST_DEVICE=held")
	cmd.ExtraFiles = []*os.File{f}
	err = cmd.Run()
	var ee *exec.ExitError
	if !errorsAs(err, &ee) || ee.ExitCode() != 125 {
		t.Fatalf("a sandboxed writer on a busy device was not refused on arrival: %v", err)
	}
}

func TestCodeModeOriginForcesTheLiveCustodyCheck(t *testing.T) {
	t.Parallel()
	b := newBox(t, true, time.Second)
	c := call("tap", "free1", `{}`, nil)
	c.Origin = wire.OriginCodeMode
	if r := roundTrip(t, b.sock, c); r.exit == nil || r.exit.Code != 3 || r.accepted {
		t.Fatalf("Code Mode origin reached an unowned device: %+v", r)
	}
}

func TestRestrictedOriginRefusesForward(t *testing.T) {
	t.Parallel()
	b := newBox(t, false, time.Second)
	for _, origin := range []wire.Origin{wire.OriginServe, wire.OriginCodeMode, wire.OriginMCP,
		wire.OriginSSHForced, wire.OriginJournal, wire.OriginGated, wire.OriginExtension} {
		c := call("forward", "", `{}`, nil)
		c.Origin = origin
		r := roundTrip(t, b.sock, c)
		if r.exit == nil || r.exit.Error == nil || r.exit.Error.Code != wire.CodeDenied || r.accepted {
			t.Fatalf("forward from %q was not denied: %+v", origin, r)
		}
	}
}

func TestSoloIsRefusedUntilAVerbMapsIt(t *testing.T) {
	t.Parallel()
	b := newBox(t, false, time.Second)
	c := call("devices", "", `{}`, nil)
	c.Solo = true
	if r := roundTrip(t, b.sock, c); r.exit == nil || r.exit.Code != 2 || r.accepted {
		t.Fatalf("a --solo call reached a handler: %+v", r)
	}
}

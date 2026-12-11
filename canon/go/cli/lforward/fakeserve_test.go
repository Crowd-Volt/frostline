package lforward

import (
	"context"
	"errors"
	"io"
	"net"
	"os"
	"runtime"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

// wait is the longest a test waits for something that should already be happening.
const wait = 5 * time.Second

// fakeChan is the box end of one channel: the test reads what the daemon sends and writes what the box would.
type fakeChan struct {
	box    *Mux
	rawOut io.Writer  // what the box writes, below the frames
	frames chan Frame // everything the daemon sent, in order
	ch     *Channel
	hangup func() // the box ends the stream
	exit   int    // the exit code of the front that carried it
}

func newFakeChan(stderr string) *fakeChan { return newFakeChanExit(stderr, -1) }

// newFakeChanExit is a channel whose front ended with the given exit code and text.
func newFakeChanExit(stderr string, exit int) *fakeChan {
	toBoxR, toBoxW := io.Pipe()
	fromBoxR, fromBoxW := io.Pipe()
	f := &fakeChan{exit: exit, box: NewMux(toBoxR, fromBoxW), rawOut: fromBoxW, frames: make(chan Frame, 4096)}
	var once sync.Once
	f.hangup = func() {
		once.Do(func() {
			_ = fromBoxW.Close()
			_ = toBoxW.Close()
			_ = toBoxR.Close()
		})
	}
	f.ch = &Channel{In: toBoxW, Out: fromBoxR, Kill: f.hangup, Stderr: func() string { return stderr }, Exit: func() int { return exit }}
	go func() {
		defer close(f.frames)
		for {
			frame, err := f.box.Recv()
			if err != nil {
				return
			}
			f.frames <- frame
		}
	}()
	return f
}

func (f *fakeChan) hello(t *testing.T, session string) {
	t.Helper()
	if err := f.box.Send(FrameHello, 0, []byte(`{"address":"10.0.0.2","session":"`+session+`"}`)); err != nil {
		t.Fatal(err)
	}
}

// next is the next frame of the given type the daemon sent (pings are skipped unless asked for).
func (f *fakeChan) next(t *testing.T, kind byte) Frame {
	t.Helper()
	deadline := time.After(wait)
	for {
		select {
		case frame, ok := <-f.frames:
			if !ok {
				t.Fatalf("the channel ended while waiting for frame %d", kind)
			}
			if frame.Type == kind {
				return frame
			}
			if frame.Type != FramePing {
				t.Fatalf("frame %d (%q) while waiting for frame %d", frame.Type, frame.Payload, kind)
			}
		case <-deadline:
			t.Fatalf("no frame %d in %s", kind, wait)
		}
	}
}

// fakeServe plays serve and the box: each dial hands out the next scripted channel.
type fakeServe struct {
	script func(n int) (*fakeChan, error)
	made   chan *fakeChan
	dials  atomic.Int32
}

func newFakeServe(script func(n int) (*fakeChan, error)) *fakeServe {
	return &fakeServe{script: script, made: make(chan *fakeChan, 64)}
}

func (s *fakeServe) Dial(_ context.Context, _ Spec) (*Channel, error) {
	n := int(s.dials.Add(1))
	f, err := s.script(n)
	if err != nil {
		return nil, err
	}
	s.made <- f
	return f.ch, nil
}

func (s *fakeServe) channel(t *testing.T) *fakeChan {
	t.Helper()
	return s.channelWithin(t, wait)
}

// channelWithin is channel with its own bound.
func (s *fakeServe) channelWithin(t *testing.T, bound time.Duration) *fakeChan {
	t.Helper()
	select {
	case f := <-s.made:
		return f
	case <-time.After(bound):
	}
	select { // looked at once more: a stall of this process past wait leaves both ready
	case f := <-s.made:
		return f
	default:
		t.Fatal("the daemon did not dial")
		return nil
	}
}

// echoTarget is a TCP service on this machine that gives back what it is sent.
func echoTarget(t *testing.T) string {
	t.Helper()
	ln := listen(t)
	t.Cleanup(func() { _ = ln.Close() })
	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				return
			}
			go func() {
				_, _ = io.Copy(c, c)
				_ = c.Close()
			}()
		}
	}()
	return ln.Addr().String()
}

// holdTarget accepts connections and holds them open, so a count of open connections stays up.
func holdTarget(t *testing.T) string {
	t.Helper()
	ln := listen(t)
	var mu sync.Mutex
	var held []net.Conn
	t.Cleanup(func() {
		_ = ln.Close()
		mu.Lock()
		defer mu.Unlock()
		for _, c := range held {
			_ = c.Close()
		}
	})
	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				return
			}
			mu.Lock()
			held = append(held, c)
			mu.Unlock()
		}
	}()
	return ln.Addr().String()
}

func fastTiming() Timing {
	return Timing{Steps: []time.Duration{5 * time.Millisecond}, Ping: time.Hour, Silence: time.Hour, Hello: 2 * time.Second,
		ReconnectMax: 10 * time.Second, Flush: 5 * time.Millisecond, Grace: 100 * time.Millisecond}
}

// harness is one daemon under test, its store and its allowlist.
type harness struct {
	store  Store
	daemon *Daemon
	serve  *fakeServe
	cancel context.CancelFunc
	done   chan int
	spec   Spec
}

func startDaemon(t *testing.T, target string, timing Timing, script func(n int) (*fakeChan, error)) *harness { //nolint:gocritic // a test helper that takes the timing by value
	t.Helper()
	return startDaemonOnClock(t, target, timing, nil, script)
}

// startDaemonOnClock is startDaemon with the outage timed on clock (nil: time.Now).
func startDaemonOnClock(t *testing.T, target string, timing Timing, clock func() time.Time, script func(n int) (*fakeChan, error)) *harness { //nolint:gocritic // a test helper that takes the timing by value
	t.Helper()
	store := Store{Root: privateRoot(t)}
	h := &harness{store: store, serve: newFakeServe(script), done: make(chan int, 1), spec: Spec{ID: "8081", Port: 8081, To: target}}
	h.daemon = NewDaemon(&Config{Dial: h.serve.Dial, Store: store, Context: "c", Device: "d", Spec: h.spec, Timing: timing, Clock: clock})
	var ctx context.Context
	ctx, h.cancel = context.WithCancel(t.Context())
	go func() { h.done <- h.daemon.Run(ctx) }()
	t.Cleanup(func() {
		h.cancel()
		if _, ended := h.ended(wait); !ended {
			t.Error("the daemon did not stop" + stacks())
		}
	})
	return h
}

func (h *harness) exit(t *testing.T) int {
	t.Helper()
	return h.exitWithin(t, wait)
}

// exitWithin is exit with its own bound, for a test that proves how the daemon ends some other way (by its dials).
func (h *harness) exitWithin(t *testing.T, bound time.Duration) int {
	t.Helper()
	code, ended := h.ended(bound)
	if !ended {
		t.Fatal("the daemon did not stop" + stacks())
	}
	return code
}

// stacks is every goroutine's stack, for a daemon that did not stop in time: which wait held it (a state write a loaded runner
// stalled, 12-08 and 12-09, or a wait of its own) is then in the failure, not guessed from a passing rerun.
func stacks() string {
	buf := make([]byte, 1<<20)
	return "; goroutines:\n" + string(buf[:runtime.Stack(buf, true)])
}

// ended is the daemon's exit code, if it ends within bound; the code stays for the next look. When the bound passes, done is
// looked at once more: a stall of this whole process past the bound leaves both ready, and a select picks either.
func (h *harness) ended(bound time.Duration) (int, bool) {
	timer := time.NewTimer(bound)
	defer timer.Stop()
	select {
	case code := <-h.done:
		h.done <- code
		return code, true
	case <-timer.C:
	}
	select {
	case code := <-h.done:
		h.done <- code
		return code, true
	default:
		return -1, false
	}
}

// exitWhileDialing waits for the daemon's exit code for as long as it keeps dialing: it fails when no new dial came for wait,
// or when more than most dials came. It is the hang check of a test whose daemon goes through many steps (dials, state
// writes, goroutine hand-offs), each of which a loaded box can stall: a bound on the whole run's wall time fails a daemon that is
// only slow, while a bound on the time between dials still fails one that hangs.
func (h *harness) exitWhileDialing(t *testing.T, dialed <-chan struct{}, most int) int {
	t.Helper()
	return h.exitWhileDialingWithin(t, dialed, most, wait)
}

// exitWhileDialingWithin is exitWhileDialing with its own bound between dials.
func (h *harness) exitWhileDialingWithin(t *testing.T, dialed <-chan struct{}, most int, bound time.Duration) int {
	t.Helper()
	quiet := time.NewTimer(bound)
	defer quiet.Stop()
	for n := 0; ; {
		select {
		case code := <-h.done:
			h.done <- code
			return code
		case <-dialed:
			if n++; n > most {
				t.Fatalf("the daemon dialed more than %d times", most)
			}
			quiet.Reset(bound)
		case <-quiet.C:
			if code, ended := h.ended(0); ended { // ended while this process was stalled past the quiet bound
				return code
			}
			t.Fatalf("the daemon did not stop and made no new dial in %s (%d dials)", bound, n)
			return -1
		}
	}
}

// state waits until the daemon's state file satisfies ok.
func (h *harness) state(t *testing.T, ok func(*State) bool) State {
	t.Helper()
	return h.stateWithin(t, wait, ok)
}

// stateWithin is state with its own bound. The file is looked at once more after the bound passes, so a stall of this process
// past the bound fails only a state that is still not there.
func (h *harness) stateWithin(t *testing.T, bound time.Duration, ok func(*State) bool) State {
	t.Helper()
	deadline := time.Now().Add(bound)
	for {
		past := !time.Now().Before(deadline)
		live := h.store.List("c", "d")
		for i := range live {
			if ok(&live[i]) {
				return live[i]
			}
		}
		if past {
			t.Fatalf("the state never matched: %+v", live)
			return State{}
		}
		time.Sleep(5 * time.Millisecond)
	}
}

var errNoBox = errors.New("the box is not reachable")

// privateRoot is a folder only this account can use, as the store insists on (a test's temp folder follows the umask).
func privateRoot(t *testing.T) string {
	t.Helper()
	dir := t.TempDir()
	if err := os.Chmod(dir, 0o700); err != nil { //nolint:gosec // a folder, not a file: the owner needs its search bit
		t.Fatal(err)
	}
	return dir
}

func listen(t *testing.T) net.Listener {
	t.Helper()
	var lc net.ListenConfig
	ln, err := lc.Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	return ln
}

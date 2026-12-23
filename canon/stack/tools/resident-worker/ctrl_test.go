package main

import (
	"bytes"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"testing"
	"time"
)

// fixture is a supervised session on disk: STATE (locks, counters, control-socket), a frames directory, and its session record
// in a fake core (the session store).
type fixture struct {
	state, frames, session, key, sock string
	core                              *fakeCore
	textWait                          float64
	conn                              net.Conn // shared by callV2
	coreEnd                           int      // the core's end of the control channel
	srv                               *ctrlServer
	dev                               *ctrlDevice
}

func newFixture(t *testing.T) *fixture {
	return newFixtureWait(t, 2.0)
}

func newFixtureWait(t *testing.T, textWait float64) *fixture {
	t.Helper()
	dir := shortDir(t)
	f := &fixture{textWait: textWait, state: filepath.Join(dir, "s"), frames: filepath.Join(dir, "frames"), key: `["test",null,1.5,1]`}
	for _, d := range []string{f.state, f.frames} {
		if err := os.Mkdir(d, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	f.session = "test-device" // the session store key
	f.sock = filepath.Join(dir, "core.sock")
	f.core = startFakeCore(t, f.sock)
	f.writeSession(t, map[string]any{"id": "test", "state": "ready", "t_up": 1.5, "frames": f.frames, "context": 12})
	return f
}

func (f *fixture) writeSession(t *testing.T, s map[string]any) { f.core.set(s) }

func (f *fixture) start(t *testing.T) { f.startScreen(t, 402, 874) }

// startScreen starts the fixture's server for a display of w x h points.
func (f *fixture) startScreen(t *testing.T, w, h float64) {
	t.Helper()
	dev, err := newCtrlDevice(map[string]any{"state": f.state, "key": f.key, "session_key": f.session, "core_socket": f.sock, "sid": "test", "t_up": 1.5,
		"frames": f.frames, "text_timeout_s": f.textWait, "screen_w": w, "screen_h": h, "app_scale": 3.0})
	if err != nil {
		t.Fatal(err)
	}
	f.dev = dev
	t.Cleanup(dev.close)
	f.serve(t, dev.dispatch, dev.sample, dev.tickWatch)
}

// serve starts a server on a new channel; the fixture keeps the core's end.
func (f *fixture) serve(t *testing.T, dispatch ctrlDispatch, sample func() (uint64, bool), tick func() *tickWatch) *ctrlServer {
	t.Helper()
	channel := newChannel(t)
	srv, err := startCtrlServer(channel[1], f.key, dispatch, sample, tick)
	if err != nil {
		t.Fatal(err)
	}
	f.coreEnd = channel[0]
	if got := readStatus(t, f.coreEnd); got != ctrlServing {
		t.Fatalf("the server's first channel message = %q, want serving", got)
	}
	f.srv = srv
	t.Cleanup(srv.close)
	return srv
}

// newChannel is a control channel as the step makes it: [core end, supervisor end], both close-on-exec.
func newChannel(t *testing.T) [2]int {
	t.Helper()
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_SEQPACKET|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = syscall.Close(fds[0]); _ = syscall.Close(fds[1]) })
	return [2]int{fds[0], fds[1]}
}

// readStatus reads the server's next status byte on the core's end (2 s at most).
func readStatus(t *testing.T, coreEnd int) byte {
	t.Helper()
	tv := syscall.NsecToTimeval(int64(2 * time.Second))
	_ = syscall.SetsockoptTimeval(coreEnd, syscall.SOL_SOCKET, syscall.SO_RCVTIMEO, &tv)
	var b [4]byte
	n, err := readRetryingEINTR(func() (int, error) {
		n, _, err := syscall.Recvfrom(coreEnd, b[:], 0)
		return n, err
	})
	if err != nil || n != 1 {
		t.Fatalf("no status byte on the channel: n=%d err=%v", n, err)
	}
	return b[0]
}

// readRetryingEINTR runs a blocking read on a socket with SO_RCVTIMEO set, again after each EINTR, for 2 s in all. A socket
// read with a timeout is never restarted after a signal handler, even under SA_RESTART (signal(7)), so a SIGCHLD from
// another test's child or a runtime signal would otherwise end the wait early and fail the test.
func readRetryingEINTR(read func() (int, error)) (int, error) {
	deadline := time.Now().Add(2 * time.Second)
	for {
		n, err := read()
		if !errors.Is(err, syscall.EINTR) || time.Now().After(deadline) {
			return n, err
		}
	}
}

// attachOn sends one attach message on the core's end: body and the descriptors fds (closed here after sending).
func attachOn(t *testing.T, coreEnd int, body []byte, fds ...int) {
	t.Helper()
	var oob []byte
	if len(fds) > 0 {
		oob = syscall.UnixRights(fds...)
	}
	if err := syscall.Sendmsg(coreEnd, body, oob, nil, 0); err != nil {
		t.Fatal(err)
	}
	for _, fd := range fds {
		_ = syscall.Close(fd)
	}
}

// dial is the core's Dial: a new stream socketpair, one end attached through the channel, the other returned.
func (f *fixture) dial(t *testing.T) net.Conn {
	t.Helper()
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	attachOn(t, f.coreEnd, []byte{ctrlAttach}, fds[1])
	file := os.NewFile(uintptr(fds[0]), "ctrl-client")
	c, err := net.FileConn(file)
	_ = file.Close()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = c.Close() })
	return c
}

func call(t *testing.T, c net.Conn, id int, method string, params any) map[string]any {
	t.Helper()
	req := map[string]any{"jsonrpc": "2.0", "id": id, "method": method, "params": params}
	b, err := frame(req, ctrlMaxRequest)
	if err != nil {
		t.Fatal(err)
	}
	return rawCall(t, c, b)
}

func rawCall(t *testing.T, c net.Conn, b []byte) map[string]any {
	t.Helper()
	return rawCallWithin(t, c, b, 10*time.Second)
}

// rawCallWithin is rawCall with the client's own deadline for the whole round trip: nil when it passes.
func rawCallWithin(t *testing.T, c net.Conn, b []byte, within time.Duration) map[string]any {
	t.Helper()
	_ = c.SetDeadline(time.Now().Add(within))
	if _, err := c.Write(b); err != nil {
		return nil
	}
	var hdr [4]byte
	if _, err := io.ReadFull(c, hdr[:]); err != nil {
		return nil
	}
	body := make([]byte, binary.BigEndian.Uint32(hdr[:]))
	if _, err := io.ReadFull(c, body); err != nil {
		return nil
	}
	var out map[string]any
	if err := json.Unmarshal(body, &out); err != nil {
		t.Fatal(err)
	}
	return out
}

// answer plays the guest: until the test ends it waits for request, then writes response with body. Its goroutine never
// touches t (a t.Errorf after the test returned panics the whole binary): the test's cleanup stops it, waits for it, and
// reports from the test's own goroutine a request the server never published, unless the test already failed.
func answer(t *testing.T, dir, request, response string, body any) {
	t.Helper()
	b, err := json.Marshal(body)
	if err != nil {
		t.Fatal(err)
	}
	stop, answered := make(chan struct{}), make(chan bool, 1)
	go func() {
		for {
			if _, err := os.Stat(filepath.Join(dir, request)); err == nil {
				tmp := filepath.Join(dir, response+".tmp")
				_ = os.WriteFile(tmp, b, 0o600)
				_ = os.Rename(tmp, filepath.Join(dir, response))
				answered <- true
				return
			}
			select {
			case <-stop:
				answered <- false
				return
			case <-time.After(5 * time.Millisecond):
			}
		}
	}()
	t.Cleanup(func() {
		close(stop)
		if !<-answered && !t.Failed() {
			t.Errorf("the server did not publish %s", request)
		}
	})
}

// A caller says how long it still waits and, when it searches, its number. The observer hears both; a member that is none closes the
// connection, as ever.
func TestATreeRequestSaysWhoLooksAndHowLongItWaits(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	for n, c := range []struct {
		params map[string]any
		want   string
		most   int
	}{
		{map[string]any{"all_nodes": false, "hit": true, "wait_ms": 2000, "reader": 7}, "tree\n hit on=7", 2000},
		{map[string]any{"all_nodes": false, "hit": false, "wait_ms": 25000}, "tree\n", 25000},
		{map[string]any{"all_nodes": true, "hit": false, "reader": 1<<31 - 1}, "tree\nall on=2147483647", 25000},
	} {
		command := fmt.Sprintf("frostline-text-cmd-%d.txt", n+1)
		answer(t, f.frames, command, fmt.Sprintf("frostline-text-result-%d.json", n+1), map[string]any{"status": "ok", "nodes": []any{}})
		if r := call(t, f.dial(t), 1, "tree", c.params); r["result"] == nil {
			t.Fatalf("%v: %v", c.params, r)
		}
		b, _ := os.ReadFile(filepath.Join(f.frames, command))
		argument, wait, _ := strings.Cut(string(b), " wait=")
		if ms, err := strconv.Atoi(wait); err != nil || argument != c.want || ms > c.most || ms < c.most-1500 {
			t.Errorf("%v: command %q", c.params, b)
		}
	}
	for _, params := range []string{`"wait_ms":0`, `"wait_ms":25001`, `"reader":0`, `"reader":2147483648`, `"on":7`} {
		body := `{"jsonrpc":"2.0","id":1,"method":"tree","params":{"all_nodes":false,"hit":false,` + params + `}}`
		if _, err := parseRequest([]byte(body)); err == nil {
			t.Errorf("%s was taken", params)
		}
	}
	if _, err := parseRequest([]byte(`{"jsonrpc":"2.0","id":1,"method":"tree","params":{"all_nodes":false,"reader":7}}`)); err == nil {
		t.Error("a request without hit was taken")
	}
}

func TestPingTreeAndTapThroughTheMailbox(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	c := f.dial(t)
	if r := call(t, c, 1, "ping", map[string]any{}); r["result"].(map[string]any)["session"] != f.key {
		t.Fatalf("%v", r)
	}
	answer(t, f.frames, "frostline-text-cmd-1.txt", "frostline-text-result-1.json", map[string]any{"status": "ok", "nodes": []any{}})
	r := call(t, c, 2, "tree", map[string]any{"all_nodes": true, "hit": true})
	if res, ok := r["result"].(map[string]any); !ok || res["status"] != "ok" {
		t.Fatalf("%v", r)
	}
	b, _ := os.ReadFile(filepath.Join(f.frames, "frostline-text-cmd-1.txt"))
	argument, wait, _ := strings.Cut(string(b), " wait=") // how long this server still waits for the answer
	if ms, err := strconv.Atoi(wait); err != nil || argument != "tree\nall hit" || ms < 1 || ms > int(ctrlCallBudget.Milliseconds()) {
		t.Fatalf("command %q", b)
	}
	answer(t, f.frames, "frostline-input-plan-1.bin", "frostline-plan-result-1.json", map[string]any{"status": "done"})
	r = call(t, c, 3, "tap", map[string]any{"x": 10, "y": 20.5, "hold_ms": 80})
	res, ok := r["result"].(map[string]any)
	if !ok || res["plan"] != 1.0 || res["injector"] != "done" {
		t.Fatalf("%v", r)
	}
	plan, _ := os.ReadFile(filepath.Join(f.frames, "frostline-input-plan-1.bin"))
	want := append([]byte{}, planHeader(12, 2)...)
	want = append(append(want, step(stepDown, 10, 20.5, 80)...), step(stepUp, 10, 20.5, 0)...)
	if !bytes.Equal(plan, want) {
		t.Fatalf("plan bytes differ from the Python layout")
	}
	for name, v := range map[string]string{"text": "2", "plan": "2"} {
		if b, _ := os.ReadFile(filepath.Join(f.state, name+"-test.n")); string(b) != v {
			t.Fatalf("%s counter %q", name, b)
		}
	}
}

func planHeader(ctx, n uint32) []byte {
	b := make([]byte, 16)
	binary.LittleEndian.PutUint32(b, planMagic)
	binary.LittleEndian.PutUint32(b[4:], 2)
	binary.LittleEndian.PutUint32(b[8:], ctx)
	binary.LittleEndian.PutUint32(b[12:], n)
	return b
}

func TestStrictRequestsAndVersions(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	for _, bad := range []string{
		`{"jsonrpc":"2.0","id":1,"id":2,"method":"ping","params":{}}`,
		`{"jsonrpc":"2.0","id":1,"method":"ping","params":{},"extra":1}`,
		`{"jsonrpc":"2.0","id":1,"method":"tap","params":{"x":5000,"y":1,"hold_ms":0}}`,
		`{"jsonrpc":"2.0","id":1,"method":"tap","params":{"x":1,"y":1,"hold_ms":10001}}`,
		`{"jsonrpc":"2.0","id":1,"method":"exec","params":{}}`,
		`{"jsonrpc":"2.0","id":1,"method":"ping","params":{},"v":3}`,
		`{"jsonrpc":"2.0","id":0,"method":"ping","params":{}}`,
	} {
		c := f.dial(t)
		b := binary.BigEndian.AppendUint32(nil, uint32(len(bad)))
		if r := rawCall(t, c, append(b, bad...)); r != nil {
			t.Errorf("answered %s: %v", bad, r)
		}
	}
	c := f.dial(t)
	if r := call(t, c, 1, "ping", map[string]any{}); r == nil {
		t.Fatal("no answer")
	}
	vreq := `{"jsonrpc":"2.0","id":2,"method":"ping","params":{},"v":1}`
	if r := rawCall(t, c, append(binary.BigEndian.AppendUint32(nil, uint32(len(vreq))), vreq...)); r == nil || r["result"] == nil {
		t.Fatalf("a v1 request was refused: %v", r)
	}
	// an oversized header is refused before its body is read
	c2 := f.dial(t)
	_, _ = c2.Write(binary.BigEndian.AppendUint32(nil, ctrlMaxPlanRequest+1))
	_ = c2.SetReadDeadline(time.Now().Add(2 * time.Second))
	if n, _ := c2.Read(make([]byte, 1)); n != 0 {
		t.Fatal("an oversized request was answered")
	}
}

func TestTheSessionAndGenerationAreCheckedEveryCall(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	c := f.dial(t)
	f.writeSession(t, map[string]any{"id": "test", "state": "relaunching", "t_up": 1.5, "frames": f.frames})
	if r := call(t, c, 1, "tree", map[string]any{"all_nodes": false, "hit": false}); r["error"].(map[string]any)["code"] != "unavailable" {
		t.Fatalf("%v", r)
	}
	f.writeSession(t, map[string]any{"id": "other", "state": "ready", "t_up": 1.5, "frames": f.frames})
	if r := call(t, c, 2, "tree", map[string]any{"all_nodes": false, "hit": false}); r["error"].(map[string]any)["code"] != "no-session" {
		t.Fatalf("%v", r)
	}
	// a relaunch archives frames/ as frames.g1 and the session has not caught up: unavailable (the file route serves it)
	f.writeSession(t, map[string]any{"id": "test", "state": "ready", "t_up": 1.5, "frames": f.frames})
	_ = os.Rename(f.frames, f.frames+".g1")
	_ = os.Mkdir(f.frames, 0o700)
	if r := call(t, c, 3, "tree", map[string]any{"all_nodes": false, "hit": false}); r["error"].(map[string]any)["code"] != "unavailable" {
		t.Fatalf("%v", r)
	}
	// it has: the new directory is pinned and served
	f.writeSession(t, map[string]any{"id": "test", "state": "ready", "t_up": 1.5, "frames": f.frames, "generation": 2})
	answer(t, f.frames, "frostline-text-cmd-1.txt", "frostline-text-result-1.json", map[string]any{"status": "ok"})
	if r := call(t, c, 4, "tree", map[string]any{"all_nodes": false, "hit": false}); r["result"] == nil {
		t.Fatalf("%v", r)
	}
}

func TestGuestRepliesAreCheckedAndBounded(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	c := f.dial(t)
	// the guest answers with a FIFO in the reply's place: it is never waited on, the call ends at its timeout
	go func() {
		end := time.Now().Add(5 * time.Second)
		for time.Now().Before(end) {
			if _, err := os.Stat(filepath.Join(f.frames, "frostline-text-cmd-1.txt")); err == nil {
				_ = syscall.Mkfifo(filepath.Join(f.frames, "frostline-text-result-1.json"), 0o600)
				return
			}
			time.Sleep(time.Millisecond)
		}
	}()
	start := time.Now()
	r := call(t, c, 1, "tree", map[string]any{"all_nodes": false, "hit": false})
	if e, ok := r["error"].(map[string]any); !ok || e["code"] != "timeout" || time.Since(start) > 4*time.Second {
		t.Fatalf("%v after %v", r, time.Since(start))
	}
	if fi, err := os.Lstat(filepath.Join(f.frames, "frostline-text-result-1.json")); err != nil || fi.Mode()&os.ModeNamedPipe == 0 {
		t.Fatal("the FIFO was not in the reply's place")
	}
	// occupied names are skipped (2 has a .taken); a guest-shaped observer result (nodes not objects) is refused
	_ = os.WriteFile(filepath.Join(f.frames, "frostline-text-cmd-2.taken"), nil, 0o600)
	answer(t, f.frames, "frostline-text-cmd-3.txt", "frostline-text-result-3.json", map[string]any{"status": "ok", "nodes": []any{1, 2}})
	r = call(t, c, 2, "tree", map[string]any{"all_nodes": false, "hit": false})
	if e, ok := r["error"].(map[string]any); !ok || e["code"] != "internal" {
		t.Fatalf("%v", r)
	}
	// an injector result without a usable status is not an outcome
	answer(t, f.frames, "frostline-input-plan-1.bin", "frostline-plan-result-1.json", map[string]any{"status": 7})
	r = call(t, c, 3, "tap", map[string]any{"x": 1, "y": 1, "hold_ms": 0})
	if e, ok := r["error"].(map[string]any); !ok || e["code"] != "device-failed" {
		t.Fatalf("%v", r)
	}
}

func TestPointsOffTheScreenAreUsageErrors(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	c := f.dial(t)
	r := call(t, c, 1, "tap", map[string]any{"x": 1200, "y": 2600, "hold_ms": 0})
	e := r["error"].(map[string]any)
	if e["code"] != "usage" || !strings.Contains(e["message"].(string), "these look like pixels of a 3x picture; in points they are 400 867") {
		t.Fatalf("%v", e)
	}
}

func TestPixelsAreDividedByTheDevicesOwnScale(t *testing.T) {
	for _, row := range []struct {
		scale int
		want  string
	}{{2, "pixels of a 2x picture; in points they are 700 1000"}, {3, "pixels of a 3x picture; in points they are 467 667"}} {
		err := pointCheck(820, 1180, 1400, 2000, row.scale)
		if err == nil || !strings.Contains(err.Error(), row.want) {
			t.Errorf("scale %d: %v", row.scale, err)
		}
	}
}

func TestPresentWaitReturnsANewActivityCount(t *testing.T) {
	f := newFixture(t)
	page := make([]byte, 256)
	binary.LittleEndian.PutUint32(page[192:], actMagic)
	binary.LittleEndian.PutUint32(page[196:], 1)
	binary.LittleEndian.PutUint64(page[208:], 11)
	_ = os.WriteFile(filepath.Join(f.frames, "display.present"), page, 0o600)
	f.start(t)
	c := f.dial(t)
	if r := call(t, c, 1, "present_wait", map[string]any{"after": 10, "timeout_ms": 100}); r["result"].(map[string]any)["count"] != 11.0 {
		t.Fatalf("%v", r)
	}
	if r := call(t, c, 2, "present_wait", map[string]any{"after": 11, "timeout_ms": 50}); r["result"].(map[string]any)["count"] != nil {
		t.Fatalf("%v", r)
	}
}

func TestWorkBeyondTheCapIsBusyBeforeAnythingRan(t *testing.T) {
	f := newFixtureWait(t, 6) // the observer calls hold their work slots past WORK_WAIT
	f.start(t)
	var wg sync.WaitGroup
	var ended atomic.Int32
	for i := range ctrlMaxWork { // two observer calls wait on replies that never come
		wg.Add(1)
		go func() {
			defer wg.Done()
			defer ended.Add(1)
			call(t, f.dial(t), i+1, "tree", map[string]any{"all_nodes": false, "hit": false})
		}()
	}
	// The tap goes once both slots are held. After a fixed 200 ms, a starved check sent it first: it took a slot and ran.
	for deadline := time.Now().Add(10 * time.Second); len(f.srv.work) < ctrlMaxWork; time.Sleep(time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatal("the observer calls never held both work slots")
		}
	}
	r := call(t, f.dial(t), 9, "tap", map[string]any{"x": 1, "y": 1, "hold_ms": 0})
	// Busy while the observers still hold their slots (6 s, twice ctrlWorkWait): refused at the wait, not queued until a slot
	// freed. A wall-clock bound (ctrlWorkWait + 1 s from before the dial) stood in for this; a starved check took 4.58 s.
	if e, ok := r["error"].(map[string]any); !ok || e["code"] != "busy" || ended.Load() != 0 {
		t.Fatalf("%v (observer calls ended: %d)", r, ended.Load())
	}
	if _, err := os.Stat(filepath.Join(f.frames, "frostline-input-plan-1.bin")); err == nil {
		t.Fatal("a refused call wrote a plan")
	}
	wg.Wait()
}

// --- ported from the Python server's tests (test_ctrl_sock.py ControlSocket) ------------------------------------------

func serveWith(t *testing.T, f *fixture, dispatch ctrlDispatch, sample func() (uint64, bool)) *ctrlServer {
	t.Helper()
	return f.serve(t, dispatch, sample, nil)
}

func echo(method string, p map[string]json.RawMessage, _ map[string]any, _ time.Time, _ func() bool) (map[string]any, error) {
	return map[string]any{"status": "ok", "nodes": []any{}}, nil
}

func refused(t *testing.T, c net.Conn) {
	t.Helper()
	_ = c.SetReadDeadline(time.Now().Add(3 * time.Second))
	if n, err := c.Read(make([]byte, 1)); n != 0 || (!errors.Is(err, io.EOF) && !errors.Is(err, syscall.ECONNRESET)) {
		t.Fatalf("not refused: %d %v", n, err)
	}
}

func ping(t *testing.T, f *fixture) {
	t.Helper()
	if r := call(t, f.dial(t), 99, "ping", map[string]any{}); r == nil || r["result"] == nil {
		t.Fatalf("ping: %v", r)
	}
}

func TestConcurrentWaitersSeeOneNewCount(t *testing.T) {
	f := newFixture(t)
	var count atomic.Uint64
	count.Store(9)
	serveWith(t, f, echo, func() (uint64, bool) { return count.Load(), true })
	results := make(chan any, 4)
	for i := range 4 {
		go func() {
			r := call(t, f.dial(t), i+1, "present_wait", map[string]any{"after": 9, "timeout_ms": 1000})
			results <- r["result"].(map[string]any)["count"]
		}()
	}
	time.Sleep(100 * time.Millisecond)
	ping(t, f)
	count.Store(10)
	for range 4 {
		if got := <-results; got != 10.0 {
			t.Fatalf("waiter saw %v", got)
		}
	}
}

func TestPartialFramesAndIdlePeersDoNotPoisonOthers(t *testing.T) {
	// restored by a cleanup, not a defer: cleanups run last-registered first, so this runs after serveWith's srv.close, once
	// no connection goroutine reads it any more (a defer raced them under -race)
	oldIdle := ctrlIdleTimeout
	t.Cleanup(func() { ctrlIdleTimeout = oldIdle })
	ctrlIdleTimeout = 120 * time.Millisecond
	f := newFixture(t)
	serveWith(t, f, echo, nil)
	gone := f.dial(t)
	_, _ = gone.Write(append(binary.BigEndian.AppendUint32(nil, 100), '{'))
	_ = gone.Close()
	stalled := f.dial(t)
	_, _ = stalled.Write([]byte{0})
	refused(t, stalled)
	ping(t, f)
}

func TestCallsGetADeadlineAndCloseWaitsForThem(t *testing.T) {
	f := newFixture(t)
	var left atomic.Int64
	entered, finished := make(chan struct{}), make(chan struct{})
	srv := serveWith(t, f, func(_ string, _ map[string]json.RawMessage, _ map[string]any, deadline time.Time, cancelled func() bool) (map[string]any, error) {
		left.Store(int64(time.Until(deadline)))
		close(entered)
		for !cancelled() {
			time.Sleep(10 * time.Millisecond)
		}
		time.Sleep(200 * time.Millisecond) // winds down after it saw the cancellation
		close(finished)
		return map[string]any{"status": "ok", "nodes": []any{}}, nil
	}, nil)
	c := f.dial(t)
	req, err := frame(map[string]any{"jsonrpc": "2.0", "id": 1, "method": "tree", "params": map[string]any{"all_nodes": false, "hit": false}}, ctrlMaxRequest)
	if err != nil {
		t.Fatal(err)
	}
	go func() { _, _ = c.Write(req); _, _ = io.Copy(io.Discard, c) }()
	<-entered
	srv.close()
	select {
	case <-finished:
	default:
		t.Fatal("close returned before the call in flight ended")
	}
	if l := time.Duration(left.Load()); l <= 0 || l > ctrlCallBudget {
		t.Fatalf("deadline %v", l)
	}
}

func TestGuestShapedResultsAreRefused(t *testing.T) {
	for _, res := range []map[string]any{
		{"status": "ok", "nodes": []any{"not-a-node"}},
		{"status": strings.Repeat("x", 100), "nodes": []any{}},
		{"status": "ok", "nodes": make([]any, ctrlMaxNodes+1)},
	} {
		f := newFixture(t)
		serveWith(t, f, func(string, map[string]json.RawMessage, map[string]any, time.Time, func() bool) (map[string]any, error) {
			return res, nil
		}, nil)
		r := call(t, f.dial(t), 1, "tree", map[string]any{"all_nodes": false, "hit": false})
		if e, ok := r["error"].(map[string]any); !ok || e["code"] != "internal" {
			t.Fatalf("%.60v accepted: %v", res, r)
		}
	}
}

// SEC-3460 F3: render_media is the presented lane's alone (DisplayHost's frame render time); a native capture's answer that
// says one is refused, whatever the value.
func TestOnlyAPresentedCaptureMaySayARenderTime(t *testing.T) {
	answer := func(format, lane string, media any) map[string]any {
		r := map[string]any{"kind": captureKind, "lane": lane, "scale": 0, "device": "test", "session": "s", "epoch": "e",
			"generation": 1, "request": 1, "served": 1, "host_unix_ns": 1, "host_mono_ns": 1, "sha256": "00"}
		if media != nil {
			r["render_media"] = media
		}
		return map[string]any{"width": 1, "height": 1, "format": format, "bytes": 4, "receipt": r}
	}
	for _, c := range []struct {
		format, lane string
		media        any
		ok           bool
	}{
		{"rgba8", "presented", nil, true}, {"rgba8", "presented", 716.25, true}, {"rgba8", "presented", 4e9, false},
		{"bgra8", "native", nil, true}, {"bgra8", "native", 716.25, false}, {"bgra8", "native", 1.0, false},
	} {
		if err := checkResult("frame.capture", answer(c.format, c.lane, c.media)); (err == nil) != c.ok {
			t.Fatalf("%s with %v: %v", c.lane, c.media, err)
		}
	}
}

// --- present_wait ends on DisplayHost's display.tick (E0c r2) ---------------------------------------------------------

// tickFixture serves a device whose present page holds count 10 and whose display.tick exists; the sample calls are counted.
func tickFixture(t *testing.T) (*fixture, *atomic.Int64, func(count uint64)) {
	t.Helper()
	f := newFixture(t)
	page := make([]byte, 4096)
	binary.LittleEndian.PutUint32(page[192:], actMagic)
	binary.LittleEndian.PutUint32(page[196:], 1)
	binary.LittleEndian.PutUint64(page[208:], 10)
	presentPath := filepath.Join(f.frames, "display.present")
	if err := os.WriteFile(presentPath, page, 0o600); err != nil {
		t.Fatal(err)
	}
	tickPath := filepath.Join(f.frames, tickName)
	if err := os.WriteFile(tickPath, make([]byte, 8), 0o600); err != nil {
		t.Fatal(err)
	}
	dev, err := newCtrlDevice(map[string]any{"state": f.state, "key": f.key, "session_key": f.session, "core_socket": f.sock, "sid": "test", "t_up": 1.5,
		"frames": f.frames, "text_timeout_s": f.textWait, "screen_w": 402.0, "screen_h": 874.0, "app_scale": 3.0})
	if err != nil {
		t.Fatal(err)
	}
	var calls atomic.Int64
	f.dev = dev
	t.Cleanup(dev.close)
	f.serve(t, dev.dispatch, func() (uint64, bool) { calls.Add(1); return dev.sample() }, dev.tickWatch)
	bump := func(count uint64) { // DisplayHost: the count into the page, then the hint
		pg, err := os.OpenFile(presentPath, os.O_RDWR, 0)
		if err != nil {
			t.Fatal(err)
		}
		var b [8]byte
		binary.LittleEndian.PutUint64(b[:], count)
		_, _ = pg.WriteAt(b[:], 208)
		_ = pg.Close()
		tk, err := os.OpenFile(tickPath, os.O_WRONLY, 0)
		if err != nil {
			t.Fatal(err)
		}
		_, _ = tk.WriteAt(b[:], 0)
		_ = tk.Close()
	}
	return f, &calls, bump
}

// The wait ends on the tick's write, not on a sample. tickSafety is an hour here, so a wait no write woke samples once and
// then only at its 1000 ms timeout: an answer the client has within 1000 ms of sending the call can only be a wake. (The
// test bounded the answer at 150 ms after the tick with the 250 ms safety sample in place, and sent the tick 600 ms into
// the 1000 ms wait; starved checks overran both, at 258 ms, and with a tick sent after the wait had ended.) A starved
// attempt is repeated; a wait that is never woken fails every attempt.
func TestPresentWaitEndsOnTheTickWriteNotOnAPoll(t *testing.T) {
	old := tickSafety
	t.Cleanup(func() { tickSafety = old }) // runs after the fixture's server has stopped
	tickSafety = time.Hour
	f, calls, bump := tickFixture(t)
	const attempts = 3
	for attempt := 1; ; attempt++ {
		count := uint64(9 + attempt) // the page holds 10, then each attempt's bump
		before := calls.Load()
		got := make(chan any, 1)
		sent := time.Now()
		go func() {
			r := call(t, f.dial(t), 1, "present_wait", map[string]any{"after": count, "timeout_ms": 1000})
			if r["result"] == nil {
				t.Errorf("%v", r)
				got <- nil
				return
			}
			got <- r["result"].(map[string]any)["count"]
		}()
		for deadline := time.Now().Add(10 * time.Second); calls.Load() == before; time.Sleep(time.Millisecond) {
			if time.Now().After(deadline) {
				t.Fatal("the wait never sampled the page")
			}
		}
		time.Sleep(300 * time.Millisecond) // the watch was armed before that first sample; a 10 ms poll samples ~30 times
		if n := calls.Load() - before; n > 1 {
			t.Fatalf("%d samples with no change: the wait polls", n)
		}
		bump(count + 1)
		c := <-got
		took := time.Since(sent)
		if c == float64(count+1) && took < time.Second {
			return
		}
		if attempt == attempts {
			t.Fatalf("count %v %v after the call was sent, %d times: the tick did not wake the wait", c, took, attempts)
		}
		t.Logf("attempt %d: count %v %v after the call was sent (starved?)", attempt, c, took)
	}
}

// Without display.tick the wait polls the page. The count changes only after the wait's first sample (the sampler itself
// bumps the page once that sample is taken), so the wait can answer the new count only by sampling again: by polling. A
// wait starved past its 1000 ms timeout between those two samples answers nil and is repeated with the next count; a wait
// that does not poll fails every attempt.
func TestPresentWaitWithoutATickFilePollsAsBefore(t *testing.T) {
	f := newFixture(t)
	page := make([]byte, 256)
	binary.LittleEndian.PutUint32(page[192:], actMagic)
	binary.LittleEndian.PutUint32(page[196:], 1)
	binary.LittleEndian.PutUint64(page[208:], 10)
	presentPath := filepath.Join(f.frames, "display.present")
	if err := os.WriteFile(presentPath, page, 0o600); err != nil {
		t.Fatal(err)
	}
	// no display.tick: an older DisplayHost
	dev, err := newCtrlDevice(map[string]any{"state": f.state, "key": f.key, "session_key": f.session, "core_socket": f.sock, "sid": "test", "t_up": 1.5,
		"frames": f.frames, "text_timeout_s": f.textWait, "screen_w": 402.0, "screen_h": 874.0, "app_scale": 3.0})
	if err != nil {
		t.Fatal(err)
	}
	f.dev = dev
	t.Cleanup(dev.close)
	var bumpTo atomic.Uint64 // nonzero: after the next sample, write this count into the page
	var samples atomic.Int64
	f.serve(t, dev.dispatch, func() (uint64, bool) {
		samples.Add(1)
		n, ok := dev.sample()
		if c := bumpTo.Swap(0); c != 0 {
			pg, err := os.OpenFile(presentPath, os.O_RDWR, 0)
			if err != nil {
				t.Errorf("bump: %v", err)
				return n, ok
			}
			var b [8]byte
			binary.LittleEndian.PutUint64(b[:], c)
			_, _ = pg.WriteAt(b[:], 208)
			_ = pg.Close()
		}
		return n, ok
	}, dev.tickWatch)
	const attempts = 3
	for attempt := 1; ; attempt++ {
		count := uint64(8 + attempt*2) // the page holds 10, then each starved attempt's bump: 12, 14
		before := samples.Load()
		bumpTo.Store(count + 2)
		got := make(chan any, 1)
		go func() {
			r := call(t, f.dial(t), 1, "present_wait", map[string]any{"after": count, "timeout_ms": 1000})
			res, _ := r["result"].(map[string]any)
			if res == nil {
				t.Errorf("%v", r)
			}
			got <- res["count"]
		}()
		var c any
		select {
		case c = <-got:
		case <-time.After(30 * time.Second):
			t.Fatal("the wait outlived its timeout")
		}
		n := samples.Load() - before
		if c == float64(count+2) && n >= 2 {
			return
		}
		if c != nil {
			t.Fatalf("count %v after %d samples, want %d after the second", c, n, count+2)
		}
		if attempt == attempts {
			t.Fatalf("no count after %d samples, %d times: the wait without a tick file did not poll", n, attempts)
		}
		t.Logf("attempt %d: no count after %d samples (starved?)", attempt, n)
	}
}

func TestPresentWaitIgnoresATickThatChangedNothingAndEndsAtTheTimeout(t *testing.T) {
	f, calls, _ := tickFixture(t)
	tk, err := os.OpenFile(filepath.Join(f.frames, tickName), os.O_WRONLY, 0)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = tk.Close() }()
	got := make(chan any, 1)
	go func() {
		r := call(t, f.dial(t), 1, "present_wait", map[string]any{"after": 10, "timeout_ms": 600})
		got <- r["result"].(map[string]any)["count"]
	}()
	for range 5 { // a hostile guest hammering the hint only costs one more read of the page per write
		time.Sleep(50 * time.Millisecond)
		_, _ = tk.WriteAt([]byte{1, 2, 3, 4, 5, 6, 7, 8}, 0)
	}
	select {
	case c := <-got:
		if c != nil {
			t.Fatalf("a tick with no new count ended the wait with %v", c)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("the wait outlived its timeout")
	}
	if n := calls.Load(); n > 20 {
		t.Fatalf("%d samples for 5 hint writes", n)
	}
}

func TestPresentWaitEndsAtOnceWhenTheServerCloses(t *testing.T) {
	f, _, _ := tickFixture(t)
	got := make(chan any, 1)
	go func() {
		c := f.dial(t)
		call(t, c, 1, "present_wait", map[string]any{"after": 10, "timeout_ms": 1000})
		got <- nil
	}()
	time.Sleep(200 * time.Millisecond)
	start := time.Now()
	f.srv.close()
	select {
	case <-got:
	case <-time.After(5 * time.Second):
		t.Fatal("close did not end the wait")
	}
	if d := time.Since(start); d > 2*time.Second {
		t.Fatalf("close took %v", d)
	}
}

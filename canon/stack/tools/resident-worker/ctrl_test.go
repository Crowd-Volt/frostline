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
	"os/exec"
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
	srv                               *ctrlServer
	dev                               *ctrlDevice
}

func newFixture(t *testing.T) *fixture {
	return newFixtureWait(t, 2.0)
}

func newFixtureWait(t *testing.T, textWait float64) *fixture {
	t.Helper()
	dir, err := os.MkdirTemp("/tmp", "flctl") // sun_path: keep it short
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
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
	dev, err := newCtrlDevice(map[string]any{"state": f.state, "socket_root": f.state, "key": f.key, "session_key": f.session, "core_socket": f.sock, "sid": "test", "t_up": 1.5,
		"frames": f.frames, "text_timeout_s": f.textWait, "screen_w": w, "screen_h": h, "app_scale": 3.0})
	if err != nil {
		t.Fatal(err)
	}
	srv, err := startCtrlServer(f.state, f.key, f.key, dev.dispatch, dev.sample, dev.tickWatch)
	if err != nil {
		t.Fatal(err)
	}
	f.srv, f.dev = srv, dev
	t.Cleanup(func() { srv.close(); dev.close() })
}

func (f *fixture) address() string {
	return filepath.Join(f.state, "control-socket", ctrlEndpointName(f.key))
}

func (f *fixture) dial(t *testing.T) net.Conn {
	t.Helper()
	c, err := net.DialTimeout("unix", f.address(), 2*time.Second)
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
	_ = c.SetDeadline(time.Now().Add(10 * time.Second))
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

// answer plays the guest: it waits for request and writes response with body.
func answer(t *testing.T, dir, request, response string, body any) {
	t.Helper()
	end := time.Now().Add(5 * time.Second)
	for {
		if _, err := os.Stat(filepath.Join(dir, request)); err == nil {
			break
		}
		if time.Now().After(end) {
			t.Errorf("the server did not publish %s", request)
			return
		}
		time.Sleep(5 * time.Millisecond)
	}
	b, _ := json.Marshal(body)
	tmp := filepath.Join(dir, response+".tmp")
	_ = os.WriteFile(tmp, b, 0o600)
	_ = os.Rename(tmp, filepath.Join(dir, response))
}

func TestPingTreeAndTapThroughTheMailbox(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	c := f.dial(t)
	if r := call(t, c, 1, "ping", map[string]any{}); r["result"].(map[string]any)["session"] != f.key {
		t.Fatalf("%v", r)
	}
	go answer(t, f.frames, "frostline-text-cmd-1.txt", "frostline-text-result-1.json", map[string]any{"status": "ok", "nodes": []any{}})
	r := call(t, c, 2, "tree", map[string]any{"all_nodes": true, "hit": true})
	if res, ok := r["result"].(map[string]any); !ok || res["status"] != "ok" {
		t.Fatalf("%v", r)
	}
	b, _ := os.ReadFile(filepath.Join(f.frames, "frostline-text-cmd-1.txt"))
	if string(b) != "tree\nall hit" {
		t.Fatalf("command %q", b)
	}
	go answer(t, f.frames, "frostline-input-plan-1.bin", "frostline-plan-result-1.json", map[string]any{"status": "done"})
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
	go answer(t, f.frames, "frostline-text-cmd-1.txt", "frostline-text-result-1.json", map[string]any{"status": "ok"})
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
	go answer(t, f.frames, "frostline-text-cmd-3.txt", "frostline-text-result-3.json", map[string]any{"status": "ok", "nodes": []any{1, 2}})
	r = call(t, c, 2, "tree", map[string]any{"all_nodes": false, "hit": false})
	if e, ok := r["error"].(map[string]any); !ok || e["code"] != "internal" {
		t.Fatalf("%v", r)
	}
	// an injector result without a usable status is not an outcome
	go answer(t, f.frames, "frostline-input-plan-1.bin", "frostline-plan-result-1.json", map[string]any{"status": 7})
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

func TestAPeerWithNoNewPrivsIsRefused(t *testing.T) {
	f := newFixture(t)
	f.start(t)
	cmd := exec.Command(os.Args[0], "-test.run=^TestCtrlHelper$")
	cmd.Env = append(os.Environ(), "FROSTLINE_CTRL_HELPER="+f.address())
	out, err := cmd.CombinedOutput()
	if err != nil || !strings.Contains(string(out), "refused") {
		t.Fatalf("%v %s", err, out)
	}
}

// TestCtrlHelper: in helper mode, set no_new_privs and ping; print whether it was answered.
func TestCtrlHelper(t *testing.T) {
	addr := os.Getenv("FROSTLINE_CTRL_HELPER")
	if addr == "" {
		t.Skip("helper mode only")
	}
	_, _, _ = syscall.RawSyscall6(syscall.SYS_PRCTL, 38, 1, 0, 0, 0, 0)
	c, err := net.Dial("unix", addr)
	if err != nil {
		fmt.Println("refused (dial)")
		return
	}
	if r := call(t, c, 1, "ping", map[string]any{}); r != nil {
		fmt.Println("answered")
		return
	}
	fmt.Println("refused")
}

func TestStaleEndpointsAreReclaimedAndForeignOnesKept(t *testing.T) {
	f := newFixture(t)
	dir := filepath.Join(f.state, "control-socket")
	_ = os.Mkdir(dir, 0o700)
	stale := filepath.Join(dir, strings.Repeat("a", 24)+".sock")
	l, err := net.Listen("unix", stale)
	if err != nil {
		t.Fatal(err)
	}
	l.(*net.UnixListener).SetUnlinkOnClose(false)
	_ = l.Close()
	_ = os.Chmod(stale, 0o600)
	old := time.Now().Add(-time.Minute)
	_ = os.Chtimes(stale, old, old)
	defer func(age time.Duration) { ctrlStaleAge = age }(ctrlStaleAge)
	ctrlStaleAge = 0 // chmod set the ctime to now
	foreign := filepath.Join(dir, "notes.txt")
	_ = os.WriteFile(foreign, nil, 0o600)
	f.start(t)
	if _, err := os.Lstat(stale); err == nil {
		t.Fatal("the dead supervisor's endpoint was kept")
	}
	if _, err := os.Lstat(foreign); err != nil {
		t.Fatal("a foreign entry was removed")
	}
	f.srv.close()
	if _, err := os.Lstat(f.address()); err == nil {
		t.Fatal("the endpoint outlived the server")
	}
}

func TestASymlinkedStateDirectoryIsRefused(t *testing.T) {
	f := newFixture(t)
	link := f.state + "-link"
	_ = os.Symlink(f.state, link)
	if _, err := startCtrlServer(link, f.key, f.key, nil, nil, nil); err == nil {
		t.Fatal("served through a symlinked state directory")
	}
}

// --- ported from the Python server's tests (test_ctrl_sock.py ControlSocket) ------------------------------------------

func serveWith(t *testing.T, f *fixture, dispatch ctrlDispatch, sample func() (uint64, bool)) *ctrlServer {
	t.Helper()
	srv, err := startCtrlServer(f.state, f.key, f.key, dispatch, sample, nil)
	if err != nil {
		t.Fatal(err)
	}
	f.srv = srv
	t.Cleanup(srv.close)
	return srv
}

func echo(method string, p map[string]json.RawMessage, _ time.Time, _ func() bool) (map[string]any, error) {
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

func TestAPeerOfAnotherUIDIsRefused(t *testing.T) {
	oldPeerUID := ctrlPeerUID
	t.Cleanup(func() { ctrlPeerUID = oldPeerUID })
	ctrlPeerUID = func() int { return os.Geteuid() + 1 }
	f := newFixture(t)
	serveWith(t, f, echo, nil)
	refused(t, f.dial(t))
}

func TestStartupKeepsASymlinkOrForeignSocketAtItsName(t *testing.T) {
	f := newFixture(t)
	dir := filepath.Join(f.state, "control-socket")
	_ = os.Mkdir(dir, 0o700)
	target := filepath.Join(f.state, "protected")
	_ = os.WriteFile(target, []byte("keep"), 0o600)
	_ = os.Symlink(target, f.address())
	if _, err := startCtrlServer(f.state, f.key, f.key, echo, nil, nil); err == nil {
		t.Fatal("replaced a symlink")
	}
	if b, _ := os.ReadFile(target); string(b) != "keep" {
		t.Fatal("the symlink target changed")
	}
	_ = os.Remove(f.address())
	l, err := net.Listen("unix", f.address())
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = l.Close() }()
	before, _ := os.Lstat(f.address())
	if _, err := startCtrlServer(f.state, f.key, f.key, echo, nil, nil); err == nil {
		t.Fatal("replaced a foreign socket")
	}
	if after, _ := os.Lstat(f.address()); !os.SameFile(before, after) {
		t.Fatal("the foreign socket was replaced")
	}
}

func TestTeardownKeepsAForeignReplacement(t *testing.T) {
	f := newFixture(t)
	srv := serveWith(t, f, echo, nil)
	_ = os.Remove(f.address())
	l, err := net.Listen("unix", f.address())
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = l.Close() }()
	l.(*net.UnixListener).SetUnlinkOnClose(false)
	replacement, _ := os.Lstat(f.address())
	srv.close()
	if after, err := os.Lstat(f.address()); err != nil || !os.SameFile(replacement, after) {
		t.Fatal("teardown removed a foreign replacement")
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

func TestRefusedPeersCostNoSlot(t *testing.T) {
	f := newFixture(t)
	srv := serveWith(t, f, echo, nil)
	cmd := exec.Command(os.Args[0], "-test.run=^TestCtrlFlood$")
	cmd.Env = append(os.Environ(), "FROSTLINE_CTRL_FLOOD="+f.address(), "FROSTLINE_CTRL_FLOOD_N="+strconv.Itoa(ctrlMaxClients*3))
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("%v %s", err, out)
	}
	srv.mu.Lock()
	held := len(srv.conns)
	srv.mu.Unlock()
	if held != 0 {
		t.Fatalf("%d slots held by refused peers", held)
	}
	ping(t, f)
}

// TestCtrlFlood: in helper mode, set no_new_privs and open N connections, each waiting to be closed.
func TestCtrlFlood(t *testing.T) {
	addr := os.Getenv("FROSTLINE_CTRL_FLOOD")
	if addr == "" {
		t.Skip("helper mode only")
	}
	_, _, _ = syscall.RawSyscall6(syscall.SYS_PRCTL, 38, 1, 0, 0, 0, 0)
	n, _ := strconv.Atoi(os.Getenv("FROSTLINE_CTRL_FLOOD_N"))
	for range n {
		c, err := net.Dial("unix", addr)
		if err != nil {
			continue
		}
		_ = c.SetReadDeadline(time.Now().Add(2 * time.Second))
		_, _ = c.Read(make([]byte, 1))
		_ = c.Close()
	}
}

func TestOnePeerCannotHoldEverySlot(t *testing.T) {
	if ctrlMaxPerPeer >= ctrlMaxClients {
		t.Fatal("the per-peer cap must leave slots for others")
	}
	f := newFixture(t)
	serveWith(t, f, echo, nil)
	held := make([]net.Conn, ctrlMaxPerPeer)
	for i := range held {
		held[i] = f.dial(t)
		call(t, held[i], i+1, "ping", map[string]any{}) // accepted and counted before the next dial
	}
	refused(t, f.dial(t))
	if r := call(t, held[0], 50, "ping", map[string]any{}); r == nil {
		t.Fatal("a held connection stopped working")
	}
}

func TestCallsGetADeadlineAndCloseWaitsForThem(t *testing.T) {
	f := newFixture(t)
	var left atomic.Int64
	entered, finished := make(chan struct{}), make(chan struct{})
	srv := serveWith(t, f, func(_ string, _ map[string]json.RawMessage, deadline time.Time, cancelled func() bool) (map[string]any, error) {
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
		serveWith(t, f, func(string, map[string]json.RawMessage, time.Time, func() bool) (map[string]any, error) {
			return res, nil
		}, nil)
		r := call(t, f.dial(t), 1, "tree", map[string]any{"all_nodes": false, "hit": false})
		if e, ok := r["error"].(map[string]any); !ok || e["code"] != "internal" {
			t.Fatalf("%.60v accepted: %v", res, r)
		}
	}
}

func TestAFreshEndpointIsKeptAndTheReclaimIsBounded(t *testing.T) {
	f := newFixture(t)
	dir := filepath.Join(f.state, "control-socket")
	_ = os.Mkdir(dir, 0o700)
	stale := func(name string) string {
		p := filepath.Join(dir, name)
		l, err := net.Listen("unix", p)
		if err != nil {
			t.Fatal(err)
		}
		l.(*net.UnixListener).SetUnlinkOnClose(false)
		_ = l.Close()
		_ = os.Chmod(p, 0o600)
		return p
	}
	young := stale(strings.Repeat("a", 24) + ".sock")
	serveWith(t, f, echo, nil).close() // the default age: just bound, too young to judge
	if _, err := os.Lstat(young); err != nil {
		t.Fatal("a fresh endpoint was reclaimed")
	}
	_ = os.Remove(young)
	many := []string{}
	for n := 10; n < 20; n++ {
		many = append(many, stale(fmt.Sprintf("%024x.sock", n)))
	}
	defer func(age time.Duration, rm int) { ctrlStaleAge, ctrlStaleRemove = age, rm }(ctrlStaleAge, ctrlStaleRemove)
	ctrlStaleAge, ctrlStaleRemove = 0, 3
	serveWith(t, f, echo, nil)
	gone := 0
	for _, p := range many {
		if _, err := os.Lstat(p); err != nil {
			gone++
		}
	}
	if gone != 3 {
		t.Fatalf("%d removed, want the bound 3", gone)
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
	dev, err := newCtrlDevice(map[string]any{"state": f.state, "socket_root": f.state, "key": f.key, "session_key": f.session, "core_socket": f.sock, "sid": "test", "t_up": 1.5,
		"frames": f.frames, "text_timeout_s": f.textWait, "screen_w": 402.0, "screen_h": 874.0, "app_scale": 3.0})
	if err != nil {
		t.Fatal(err)
	}
	var calls atomic.Int64
	srv, err := startCtrlServer(f.state, f.key, f.key, dev.dispatch, func() (uint64, bool) { calls.Add(1); return dev.sample() }, dev.tickWatch)
	if err != nil {
		t.Fatal(err)
	}
	f.srv, f.dev = srv, dev
	t.Cleanup(func() { srv.close(); dev.close() })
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

func TestPresentWaitWithoutATickFilePollsAsBefore(t *testing.T) {
	f := newFixture(t)
	page := make([]byte, 256)
	binary.LittleEndian.PutUint32(page[192:], actMagic)
	binary.LittleEndian.PutUint32(page[196:], 1)
	binary.LittleEndian.PutUint64(page[208:], 10)
	presentPath := filepath.Join(f.frames, "display.present")
	_ = os.WriteFile(presentPath, page, 0o600)
	f.start(t) // no display.tick: an older DisplayHost
	got := make(chan any, 1)
	go func() {
		r := call(t, f.dial(t), 1, "present_wait", map[string]any{"after": 10, "timeout_ms": 1000})
		got <- r["result"].(map[string]any)["count"]
	}()
	time.Sleep(150 * time.Millisecond)
	pg, _ := os.OpenFile(presentPath, os.O_RDWR, 0)
	var b [8]byte
	binary.LittleEndian.PutUint64(b[:], 12)
	_, _ = pg.WriteAt(b[:], 208)
	_ = pg.Close()
	select {
	case c := <-got:
		if c != 12.0 {
			t.Fatalf("count %v", c)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("the polling wait did not see the new count")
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

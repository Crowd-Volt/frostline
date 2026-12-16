//go:build linux

package run

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/codemode/runjson"
)

// fl.each(devices, fn, {args, timeout}): fn on each device at once, each in a run of its own (DESIGN-multidev 2a, PR 7),
// ported from test_codemode_each.py. The fan-out is the Go front's (`frostline _each`, canon/go/cli/each); the broker only
// hands it the request and lends the device run locks the run holds. The guest is node running the real prelude against a real
// Broker (guest_bridge_linux_test.go), with the front's `_each` replaced by a fake that records what it was asked and what it
// saw on disk while it ran.

const eachPNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="

// eachFakeFront is the front's `_each`: it answers REPLY and records the request and the lend files it found while it ran; with
// HANG it starts a child (a child run's launcher that would go on driving its device) and hangs instead.
const eachFakeFront = `
import json, os, subprocess, sys, time
from pathlib import Path
out, state = Path(OUT), Path(STATE)
request = json.loads(sys.stdin.buffer.read())
lends = {p.name: [json.loads(p.read_text()), p.stat().st_mode & 0o777] for p in state.glob("run-dev-*.lend")}
(out / "request.json").write_text(json.dumps({"argv": sys.argv[1:], "request": request, "lends": lends, "env": dict(os.environ)}))
if HANG:
    child = subprocess.Popen(["sleep", "60"])
    (out / "pids").write_text("%d %d" % (os.getpid(), child.pid))
    time.sleep(60)
print(REPLY)
`

// eachFront is a fake front in a folder of its own.
type eachFront struct {
	dir  string
	path string
}

func newEachFront(t *testing.T, state string, reply runjson.Object, hang bool) *eachFront {
	t.Helper()
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("the fake front is python3")
	}
	dir := t.TempDir()
	quote := strconv.Quote
	source := strings.NewReplacer("OUT", quote(dir), "STATE", quote(state), "HANG", map[bool]string{true: "True", false: "False"}[hang],
		"REPLY", quote(string(runjson.Encode(reply)))).Replace(eachFakeFront)
	f := &eachFront{dir: dir, path: filepath.Join(dir, "front")}
	if err = os.WriteFile(f.path, []byte("#!"+python+" -I\n"+source), 0o700); err != nil { //nolint:gosec // an executable test file
		t.Fatal(err)
	}
	return f
}

// seen is what the front recorded, nil when it never ran.
func (f *eachFront) seen(t *testing.T) map[string]any {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join(f.dir, "request.json"))
	if err != nil {
		return nil
	}
	seen, ok := runjson.DecodeObject(raw)
	if !ok {
		t.Fatalf("request.json: %s", raw)
	}
	return seen
}

func (f *eachFront) request(t *testing.T) map[string]any {
	t.Helper()
	seen := f.seen(t)
	if seen == nil {
		t.Fatal("the front was never asked")
	}
	request, _ := seen["request"].(map[string]any)
	return request
}

// eachBroker is the Python test's broker: run r-bridge on d1, a 60 s deadline.
func eachBroker(t *testing.T, opts *BrokerOptions) *Broker {
	t.Helper()
	opts.Deadline = time.Now().Add(60 * time.Second)
	opts.Timeout = 60
	return guestBroker(t, newDevice(nil), opts)
}

// eachScript runs a script that must end well with a fake front answering reply.
func eachScript(t *testing.T, script string, reply runjson.Object, opts *BrokerOptions) (string, *Broker, *eachFront) {
	t.Helper()
	opts.State = t.TempDir()
	front := newEachFront(t, opts.State, reply, false)
	opts.Front = front.path
	b := eachBroker(t, opts)
	run := runGuest(t, script, b.opts.Caller, &guestOptions{broker: b})
	t.Cleanup(func() { b.Teardown(context.Background()) })
	if run.status != 0 {
		t.Fatalf("exit %d:\n%s", run.status, run.out)
	}
	return run.out, b, front
}

func eachLast(t *testing.T, out string) jsonValue {
	t.Helper()
	lines := strings.Split(strings.TrimSpace(out), "\n")
	v, err := runjson.Decode([]byte(lines[len(lines)-1]))
	if err != nil {
		t.Fatalf("no value: %s", out)
	}
	return v
}

func TestGuestEachHandsTheFrontItsDevicesTheCallbacksSourceAndJSONArgs(t *testing.T) {
	reply := runjson.Object{"ok": false, "failed": []any{"b"}, "call_ms": 900, "calls": 5,
		"images": []any{runjson.Object{"device": "d1", "data": eachPNG}},
		"devices": []any{
			runjson.Object{"device": "d1", "ok": true, "value": runjson.Object{"n": 2}, "calls": 3},
			runjson.Object{"device": "b", "ok": false, "error": "timeout", "message": "script ran past its 10 s limit", "calls": 2},
		}}
	out, b, front := eachScript(t, `d.all([d, "b"]).status();
const r = fl.each([d, "b"], (d, args) => ({n: args.n + 1}), {args: {n: 1}, timeout: 30});
return [r.ok, r.failed, r.devices.map(x => x.ok ? x.value.n : x.error)];`, reply, &BrokerOptions{CaptureImages: true})
	groupsWant(t, eachLast(t, out), []any{false, []any{"b"}, []any{2, "timeout"}})
	request := front.request(t)
	groupsWant(t, []any{request["devices"], request["source"], request["args"], request["timeout"]},
		[]any{[]any{"d1", "b"}, "(d, args) => ({n: args.n + 1})", `{"n":1}`, 30})
	groupsWant(t, request["lent"], []any{"d1", "b"}) // its own device and the group member it holds
	if nonce, _ := request["nonce"].(string); !regexp.MustCompile(`^[0-9a-f]{20}$`).MatchString(nonce) {
		t.Fatalf("nonce %v", request["nonce"])
	}
	if timeout, err := strconv.ParseFloat(pyStr(request["timeout_s"]), 64); err != nil || timeout <= 0 || timeout > 60 {
		t.Fatalf("timeout_s %v", request["timeout_s"])
	}
	groupsWant(t, request["calls_each"], (MaxCalls-4)/2) // status x3 (d.all) and fl.each were charged first
	groupsWant(t, front.seen(t)["argv"], []any{"_each"})
	lends, _ := front.seen(t)["lends"].(map[string]any)
	for _, name := range []string{"d1", "b"} { // written by this run, the lock's holder, for this call only
		lend, _ := lends["run-dev-"+DeviceKey(name)+".lend"].([]any)
		if len(lend) != 2 {
			t.Fatalf("lend of %s: %v", name, lends)
		}
		record, _ := lend[0].(map[string]any)
		if _, has := record["started"]; !has {
			t.Fatalf("lend of %s has no start: %v", name, record)
		}
		delete(record, "started")
		groupsWant(t, lend, []any{runjson.Object{"run_id": request["nonce"], "pid": os.Getpid()}, 0o600})
		if _, err := os.Stat(filepath.Join(b.opts.State, "run-dev-"+DeviceKey(name)+".lend")); !os.IsNotExist(err) { // the lends end with fl.each
			t.Fatalf("the lend of %s outlived fl.each: %v", name, err)
		}
	}
	if calls := b.Outcome().Calls; calls != 4+5 {
		t.Fatalf("calls %d", calls)
	}
	reasons := b.ImageReasons()
	if len(reasons) != 1 || reasons[0]["reason"] != "fl.each on d1" {
		t.Fatalf("image reasons %v", reasons)
	}
}

func TestGuestEachADeviceTheRunDoesNotHoldIsNotLent(t *testing.T) {
	reply := runjson.Object{"ok": true, "failed": []any{}, "calls": 1, "call_ms": 1,
		"devices": []any{runjson.Object{"device": "c", "ok": true, "value": nil, "calls": 1}}}
	out, _, front := eachScript(t, `return fl.each(["c"], d => d.status().ok).devices[0].value`, reply, &BrokerOptions{})
	groupsWant(t, front.request(t)["lent"], []any{})
	if strings.TrimSpace(out) != "null" {
		t.Fatalf("out %q", out)
	}
}

func TestGuestEachARefusedShapeThrowsBeforeAnythingIsSent(t *testing.T) {
	out, _, front := eachScript(t, `const seen = [];
for (const f of [() => fl.each(d, x => 1), () => fl.each([d], 1), () => fl.each([d], x => 1, {bogus: 1}),
                 () => fl.each([d], x => 1, {args: () => 1}), () => fl.each([d], Math.max), () => fl.each([7], x => 1)]) {
    try { f(); seen.push('ran'); } catch (e) { seen.push(e instanceof TypeError && e.message.startsWith('fl.each ')); }
}
return seen;`, runjson.Object{}, &BrokerOptions{})
	groupsWant(t, eachLast(t, out), []any{true, true, true, true, true, true})
	if front.seen(t) != nil {
		t.Fatal("the front was asked")
	}
}

// SEC-3192 F1: `_each` starts with the run's environment (BrokerOptions.Environ: the session the run acts for, its markers), never
// this process's, which in `frostline mcp` names no session or another: each child run's calls reach custody as the run's session.
func TestGuestEachStartsTheFrontWithTheRunsEnvironment(t *testing.T) {
	t.Setenv("FROSTLINE_SESSION", "intruder")
	t.Setenv("FROSTLINE_PROCESS_ONLY", "1")
	run := []string{"FROSTLINE_SESSION=agent2", "FROSTLINE_MCP_CHILD=1", "PATH=/usr/bin:/bin"}
	_, _, front := eachScript(t, "return fl.each([d], x => 1).ok", runjson.Object{"ok": true, "devices": []any{}}, &BrokerOptions{Environ: run})
	env, _ := front.seen(t)["env"].(map[string]any)
	for key, want := range map[string]any{"FROSTLINE_SESSION": "agent2", "FROSTLINE_MCP_CHILD": "1", "FROSTLINE_PROCESS_ONLY": nil} {
		if got, given := env[key]; want == nil && given || want != nil && got != want {
			t.Errorf("_each's %s = %v, want %v (env %v)", key, got, want, env)
		}
	}
}

func TestGuestEachIsRefusedInsideFlEachAndUnderAToken(t *testing.T) {
	script := "try { fl.each([d], x => 1); return 'ran'; } catch (e) { return e.code + ': ' + e.message; }"
	out, b, _ := eachScript(t, script, runjson.Object{}, &BrokerOptions{Each: true}) // FROSTLINE_EACH_CHILD
	if !strings.Contains(out, "usage: fl.each runs from a script of your own session") {
		t.Fatalf("inside fl.each: %s", out)
	}
	if b.Outcome().FirstFailed != nil { // the script's to catch: the run goes on
		t.Fatal("the refusal ended the run")
	}
	token := runjson.Object{"scopes": []any{"drive"}, "devices": []any{"d1"}, "name": "each", "hash": strings.Repeat("5", 64)}
	out, _, front := eachScript(t, script, runjson.Object{}, &BrokerOptions{Token: token})
	if !strings.Contains(out, "not under a token") {
		t.Fatalf("under a token: %s", out)
	}
	if front.seen(t) != nil {
		t.Fatal("the front was asked")
	}
}

// REVIEW-2110 F1: the prelude's rpc is in the script's scope; any key but devices, source, args and timeout is refused, so a
// script cannot set its children's time or call share (the Go side also refuses folded spellings).
func TestGuestEachAScriptNeverSetsTheRequestsOwnKeys(t *testing.T) {
	tries := `[{"timeout_\u017f": 400}, {"call\u017f_each": 1999}, {"TIMEOUT_S": 400}, {"calls_each": 1999}, {"nonce": "00000000000000000000"}]`
	out, b, front := eachScript(t, `const seen = [];
for (const extra of `+tries+`) {
    const r = rpc('each', {devices: [null], source: 'd => 1', args: 'null', timeout: null, ...extra});
    seen.push(r.ok === false ? r.error + ': ' + r.message.slice(0, 45) : 'ran');
}
return seen;`, runjson.Object{}, &BrokerOptions{})
	refused := "usage: fl.each takes devices, fn and {args, timeout}"
	groupsWant(t, eachLast(t, out), []any{refused, refused, refused, refused, refused})
	if front.seen(t) != nil {
		t.Fatal("the front was asked")
	}
	if b.Outcome().FirstFailed != nil {
		t.Fatal("a refused key ended the run")
	}
}

// REVIEW-2110 F2: a run that ends (cancelled, timed out) kills `_each` and the child runs' launchers in its process group.
func TestGuestEachTeardownKillsARunningFlEachAndEndsItsLends(t *testing.T) {
	nodeOrSkip(t) // here, not in the goroutine below: a Skip there ends only that goroutine, and the test waits out its deadline
	state := t.TempDir()
	front := newEachFront(t, state, runjson.Object{}, true)
	b := eachBroker(t, &BrokerOptions{State: state, Front: front.path})
	done := make(chan *guestRun, 1)
	go func() {
		done <- runGuest(t, "try { fl.each([d], d => 1); return 'ran'; } catch (e) { return e.code + ': ' + e.message; }",
			b.opts.Caller, &guestOptions{broker: b})
	}()
	var pids []byte
	for deadline := time.Now().Add(20 * time.Second); time.Now().Before(deadline); time.Sleep(50 * time.Millisecond) {
		if raw, err := os.ReadFile(filepath.Join(front.dir, "pids")); err == nil && len(raw) > 0 {
			pids = raw
			break
		}
	}
	words := strings.Fields(string(pids))
	if len(words) != 2 {
		t.Fatalf("the front recorded no pids: %q", pids)
	}
	lend := filepath.Join(state, "run-dev-"+DeviceKey("d1")+".lend")
	if _, err := os.Stat(lend); err != nil {
		t.Fatalf("no lend while fl.each runs: %v", err)
	}
	b.Teardown(context.Background()) // what a run's cleanup does on SIGTERM, timeout or failure
	var run *guestRun
	select {
	case run = <-done:
	case <-time.After(20 * time.Second):
		t.Fatal("the guest outlived the teardown")
	}
	for _, word := range words {
		pid, err := strconv.Atoi(word)
		if err != nil {
			t.Fatal(err)
		}
		if !eachGone(pid, 5*time.Second) {
			t.Fatalf("process %d outlived the teardown", pid)
		}
	}
	if _, err := os.Stat(lend); !os.IsNotExist(err) {
		t.Fatalf("the lend outlived fl.each: %v", err)
	}
	if !strings.Contains(run.out, "usage: fl.each ended without its rows") {
		t.Fatalf("out %s", run.out)
	}
}

// eachGone says pid has exited (a zombie not yet reaped by its new parent counts as exited).
func eachGone(pid int, wait time.Duration) bool {
	for deadline := time.Now().Add(wait); time.Now().Before(deadline); time.Sleep(50 * time.Millisecond) {
		raw, err := os.ReadFile("/proc/" + strconv.Itoa(pid) + "/stat")
		if err != nil {
			return true
		}
		_, after, found := strings.Cut(string(raw), ")")
		if fields := strings.Fields(after); !found || len(fields) == 0 || fields[0] == "Z" {
			return true
		}
	}
	return false
}

// Acquire: a child run of fl.each takes only a slot on a device whose lock its parent holds and lends it.
func TestGuestEachALentLockIsUsedOnlyWhileItsHolderLendsItUnderThatNonce(t *testing.T) {
	state := t.TempDir()
	acquire := func(runID, lent string) (*Locks, *Busy) {
		return Acquire(context.Background(), &Admission{State: state, Device: "lx", RunID: runID, Lent: lent, DevicesUp: func() int { return 50 }})
	}
	lendPath := filepath.Join(state, "run-dev-"+DeviceKey("lx")+".lend")
	lend := func(nonce string, pid int) {
		record := runjson.Encode(runjson.Object{"run_id": nonce, "pid": pid, "started": float64(time.Now().UnixNano()) / 1e9})
		if err := os.WriteFile(lendPath, record, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	const nonce = "0123456789abcdef0123"
	parent, busy := acquire("r-parent", "")
	if parent == nil {
		t.Fatalf("parent: %+v", busy)
	}
	lend(nonce, os.Getpid())
	child, busy := acquire("r-child", nonce)
	if child == nil {
		t.Fatalf("child: %+v", busy)
	}
	if len(child.fds) != 1 { // its slot only: the device lock stays the parent's
		t.Fatalf("child holds %d locks", len(child.fds))
	}
	info := filepath.Join(state, "run-dev-"+DeviceKey("lx")+".json")
	child.Release()
	if held := readHolder(info); held == nil || held.RunID != "r-parent" { // the holder's record is the parent's still
		t.Fatalf("holder %+v", held)
	}
	if refused, why := acquire("r-other", "ffffffffffffffffffff"); refused != nil || why == nil || why.Ceiling != 0 {
		t.Fatalf("another nonce: %v %+v", refused, why)
	}
	lend(nonce, os.Getppid()) // a live process, but not the lock's holder (REVIEW-2110 F3)
	if refused, why := acquire("r-other", nonce); refused != nil || why == nil || why.Ceiling != 0 {
		t.Fatalf("a lend by another process: %v %+v", refused, why)
	}
	parent.Release()
	own, busy := acquire("r-child2", nonce) // nothing holds it: an ordinary lock
	if own == nil {
		t.Fatalf("own: %+v", busy)
	}
	if len(own.fds) != 2 {
		t.Fatalf("own holds %d locks", len(own.fds))
	}
	own.Release()
}

func TestGuestEachARecordIsWrittenWholeAt0600AndNeverThroughALink(t *testing.T) {
	folder := t.TempDir()
	target, path := filepath.Join(folder, "elsewhere"), filepath.Join(folder, "run-dev-x.lend")
	if err := os.WriteFile(target, []byte("keep"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(target, path); err != nil {
		t.Fatal(err)
	}
	if err := writeRecord(path, []byte(`{"run_id": "n"}`)); err != nil {
		t.Fatal(err)
	}
	info, err := os.Lstat(path)
	if err != nil || info.Mode()&os.ModeSymlink != 0 || info.Mode().Perm() != 0o600 {
		t.Fatalf("record %v %v", info, err)
	}
	if raw, _ := os.ReadFile(path); string(raw) != `{"run_id": "n"}` { //nolint:gosec // the test's own file
		t.Fatalf("record %s", raw)
	}
	if kept, _ := os.ReadFile(target); string(kept) != "keep" { //nolint:gosec // the test's own file
		t.Fatalf("the link's target became %q", kept)
	}
	if err = os.Symlink(target, path+"."+strconv.Itoa(os.Getpid())+".tmp"); err != nil { // a link planted at the temporary name
		t.Fatal(err)
	}
	if err = writeRecord(path, []byte(`{"run_id": "m"}`)); err == nil {
		t.Fatal("a record was written through a planted link")
	}
	if kept, _ := os.ReadFile(target); string(kept) != "keep" { //nolint:gosec // the test's own file
		t.Fatalf("the link's target became %q", kept)
	}
}

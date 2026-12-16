package main

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"io"
	"net"
	"os"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/caffeineduck/goru/executor"
	"golang.org/x/sys/unix"
)

var testOps = []string{"look", "tap"}

// withoutGuestCheck stands in for a guest that has subverted the in-realm frame
// check: the engine then runs with the raw bridge and only the host decides.
var withoutGuestCheck bool

func testEngine(t *testing.T) *executor.Executor {
	t.Helper()
	registry := brokerRegistry(testOps)
	registry.Register(rejectOp, rejectCall)
	registry.Register(bootOp, bootCall)
	lockdown = guestLockdown(testOps)
	if withoutGuestCheck {
		lockdown = ""
	}
	engine, err := executor.New(registry, executor.WithEngine(executor.EngineCompiler),
		executor.WithPrecompile(language))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = engine.Close() })
	return engine
}

// testPrelude is the least prelude: it asks for the run and evaluates its script, as the kit's prelude ends. Without the
// lockdown there is no __flBoot, and the raw bridge asks.
func testPrelude() string {
	if withoutGuestCheck {
		return "\n((run) => eval(run.script))(call(" + strconv.Quote(bootOp) + ", {}));"
	}
	return "\n((run) => eval(run.script))(__flBoot());"
}

func writeFrame(w io.Writer, value any) {
	body, _ := json.Marshal(value)
	_, _ = w.Write(binary.BigEndian.AppendUint32(nil, uint32(len(body))))
	_, _ = w.Write(body)
}

// runGuest runs SCRIPT through execute with a fake broker. ANSWER handles each
// decoded request and returns false to stop answering (the broker hangs up).
func runGuest(t *testing.T, script string, answer func(req map[string]any, conn net.Conn) bool) (outcome, int) {
	t.Helper()
	return runBoot(t, map[string]any{"Script": script}, answer)
}

// runBoot is runGuest with the whole boot frame given.
func runBoot(t *testing.T, boot map[string]any, answer func(req map[string]any, conn net.Conn) bool) (outcome, int) {
	t.Helper()
	return runWarm(t, testPrelude(), 0, boot, answer)
}

// runWarm is runBoot with the prelude given, and the boot frame sent LATE after it, as a warm worker waits for its run.
func runWarm(t *testing.T, prelude string, late time.Duration, boot map[string]any, answer func(req map[string]any, conn net.Conn) bool) (outcome, int) {
	t.Helper()
	return runFrames(t, warmFrame{Prelude: prelude, Protocol: protocol}, late, boot, answer)
}

// runFrames is runWarm with the whole first frame given.
func runFrames(t *testing.T, warm any, late time.Duration, boot map[string]any, answer func(req map[string]any, conn net.Conn) bool) (outcome, int) {
	t.Helper()
	engine := testEngine(t)
	fds, err := unix.Socketpair(unix.AF_UNIX, unix.SOCK_STREAM, 0)
	if err != nil {
		t.Fatal(err)
	}
	workerFile, hostFile := os.NewFile(uintptr(fds[0]), "worker"), os.NewFile(uintptr(fds[1]), "host")
	worker, err := net.FileConn(workerFile)
	if err != nil {
		t.Fatal(err)
	}
	host, err := net.FileConn(hostFile)
	if err != nil {
		t.Fatal(err)
	}
	_ = workerFile.Close()
	_ = hostFile.Close()
	defer func() { _ = host.Close() }()
	calls := 0
	done := make(chan struct{})
	go func() {
		defer close(done)
		writeFrame(host, warm)
		time.Sleep(late)
		writeFrame(host, boot)
		for {
			body, err := readFrame(host, maxRequest)
			if err != nil {
				return
			}
			calls++
			var req map[string]any
			_ = json.Unmarshal(body, &req)
			if !answer(req, host) {
				_ = host.Close()
				return
			}
		}
	}()
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	result := execute(ctx, engine, worker, limits{WallMS: 10000, CPU: 10, Output: 4096})
	_ = worker.Close()
	<-done
	return result, calls
}

func okAnswer(req map[string]any, conn net.Conn) bool {
	writeFrame(conn, map[string]any{"ok": true, "op": req["op"]})
	return true
}

func TestLockdownLeavesOnlyTheBridge(t *testing.T) {
	result, calls := runGuest(t, `
const facts = {
  os: typeof os, bjson: typeof bjson, evalFn: typeof eval, scriptArgs: typeof scriptArgs,
  std: Object.keys(std).sort().join(","), stdIn: Object.keys(std.in).join(","), stdErr: Object.keys(std.err).sort().join(","),
  open: typeof std.open, getenv: typeof std.getenv, loadFile: typeof std.loadFile,
};
for (const [name, make] of [["Function", () => Function("return 1")],
    ["ctor", () => (function () {}).constructor("return 1")],
    ["async", () => (async function () {}).constructor("return 1")],
    ["gen", () => (function* () {}).constructor("return 1")]]) {
  try { make(); facts[name] = "allowed"; } catch (e) { facts[name] = "blocked"; }
}
try { globalThis.std = {}; } catch (e) {}
facts.replaced = std.open === undefined && typeof std.err.puts === "function" ? "no" : "yes";
facts.call = JSON.stringify(call("look", {}));
console.log(JSON.stringify(facts));
`, okAnswer)
	if result.Code != 0 {
		t.Fatalf("guest failed: %+v", result)
	}
	var facts map[string]string
	if err := json.Unmarshal([]byte(strings.TrimSpace(result.Output)), &facts); err != nil {
		t.Fatalf("output %q: %v", result.Output, err)
	}
	want := map[string]string{"os": "undefined", "bjson": "undefined", "evalFn": "undefined", "scriptArgs": "undefined",
		"std": "err,in", "stdIn": "getline", "stdErr": "flush,puts", "open": "undefined", "getenv": "undefined",
		"loadFile": "undefined", "Function": "blocked", "ctor": "blocked", "async": "blocked", "gen": "blocked",
		"replaced": "no", "call": `{"ok":true,"op":"look"}`}
	for key, value := range want {
		if facts[key] != value {
			t.Errorf("%s = %q, want %q", key, facts[key], value)
		}
	}
	if calls != 1 {
		t.Errorf("broker calls = %d, want 1", calls)
	}
}

func TestRuntimeGrantsNoHostCapabilitiesWithoutLockdown(t *testing.T) {
	engine := testEngine(t)
	// The raw runtime, without the lockdown: the WASI configuration itself must
	// deny files, environment, execution and network.
	result := engine.Run(context.Background(), language, `
const r = {};
r.read = std.open("/etc/passwd", "r") === null ? "denied" : "allowed";
r.write = std.open("/tmp/frostline-goru-probe", "w") === null ? "denied" : "allowed";
r.list = os.readdir("/")[0].length === 0 ? "denied" : "allowed";
r.env = std.getenv("HOME") === undefined && std.getenv("PATH") === undefined ? "denied" : "allowed";
r.exec = typeof os.exec === "function" ? "allowed" : "denied";
r.fetch = typeof fetch === "undefined" && typeof std.urlGet === "undefined" ? "denied" : "allowed";
console.log(JSON.stringify(r));
`, executor.WithTimeout(5*time.Second))
	if result.Error != nil {
		t.Fatalf("probe failed: %v %s", result.Error, result.Output)
	}
	var probes map[string]string
	if err := json.Unmarshal([]byte(strings.TrimSpace(result.Output)), &probes); err != nil {
		t.Fatalf("output %q: %v", result.Output, err)
	}
	for name, value := range probes {
		if value != "denied" {
			t.Errorf("runtime allowed %s", name)
		}
	}
	if len(probes) != 6 {
		t.Errorf("probes: %v", probes)
	}
	if _, err := os.Stat("/tmp/frostline-goru-probe"); err == nil {
		t.Error("guest write reached the host")
	}
}

func TestImportIsRefused(t *testing.T) {
	for _, script := range []string{`import("qjs:os").then(m => console.log(typeof m.exec))`,
		`const o = await import/**/("qjs:std")`} {
		result, calls := runGuest(t, script, okAnswer)
		if result.Code != 1 || !strings.Contains(result.Error, "import is not available") || calls != 0 {
			t.Errorf("%q: %+v calls %d", script, result, calls)
		}
	}
}

func TestCallRefusedBeforeBrokerEndsTheRun(t *testing.T) {
	for _, script := range []string{
		`try { call("svc_up", {}) } catch (e) {} console.log("continued")`,
		`try { std.err.puts("\x00GORU:"); std.err.puts('{"fn":"tap","args":{}}\x00'); std.err.flush(); std.in.getline() } catch (e) {} console.log("continued")`,
		`try { std.err.puts("\x00GORU:not json\x00"); std.err.flush(); std.in.getline() } catch (e) {} console.log("continued")`,
	} {
		result, calls := runGuest(t, script, okAnswer)
		if result.Code != bridgeFailureCode || !strings.Contains(result.Error, "refused before the broker") {
			t.Errorf("%q: %+v", script, result)
		}
		if calls != 0 {
			t.Errorf("%q reached the broker %d times", script, calls)
		}
	}
}

func TestBridgeFailureIsTerminalEvenWhenCaught(t *testing.T) {
	partial := func(req map[string]any, conn net.Conn) bool {
		_, _ = conn.Write([]byte{0, 0, 1, 0, '{'}) // a header for 256 bytes, then one byte and hang up
		return false
	}
	result, calls := runGuest(t, `
let first = "none";
try { call("look", {}) } catch (e) { first = "caught" }
try { call("tap", {x: 1}) } catch (e) {}
console.log(first)`, partial)
	if result.Code != bridgeFailureCode || !strings.Contains(result.Error, "broker bridge read failed") {
		t.Fatalf("partial reply did not fail the run: %+v", result)
	}
	if calls != 1 {
		t.Fatalf("a call after the failure reached the broker: %d", calls)
	}
}

func TestOversizedRequestIsTerminal(t *testing.T) {
	result, calls := runGuest(t, `try { call("look", {big: "x".repeat(70000)}) } catch (e) {} console.log("continued")`, okAnswer)
	// Either goru's frame limit (which cancels the guest asynchronously, so the
	// guest may still print) or the bridge's request limit fails the run.
	if result.Code == 0 || result.Error == "" || calls != 0 {
		t.Fatalf("oversized request: %+v calls %d", result, calls)
	}
}

// goru re-review finding 6: with the guest-side frame check gone entirely, the host
// decoder still ends the run at a malformed or unknown call, before any broker
// call, even when the guest catches the error and goes on calling.
func TestTheHostDecoderIsTheAuthorityWithoutTheGuestCheck(t *testing.T) {
	withoutGuestCheck = true
	defer func() { withoutGuestCheck = false }()
	for _, attack := range []string{
		`try { call("svc_up", {}) } catch (e) {}`,
		`try { std.err.puts("\x00GORU:{\"fn\":\"__frostline_reject_not\",\"args\":{}}\x00"); std.in.getline() } catch (e) {}`,
		`try { std.err.puts("\x00GORU:not json\x00"); std.err.flush(); std.in.getline() } catch (e) {}`,
		`try { std.err.puts("\x00GORU:{\"id\":\"9\",\"fn\":\"exec\",\"args\":{}}\x00") } catch (e) {}`,
		`try { std.err.puts("\x00GORU_FLUSH:zz\x00") } catch (e) {}`,
	} {
		result, calls := runGuest(t, attack+` try { call("look", {}) } catch (e) {} console.log("continued")`, okAnswer)
		if result.Code != bridgeFailureCode || !strings.Contains(result.Error, "refused before the broker") ||
			!strings.Contains(result.Error, "protocol-violation") {
			t.Errorf("%q: %+v", attack, result)
		}
		if calls != 0 {
			t.Errorf("%q reached the broker %d times", attack, calls)
		}
	}
	// A well-formed call to an allowed operation still reaches the broker.
	result, calls := runGuest(t, `console.log(JSON.stringify(call("look", {})))`, okAnswer)
	if result.Code != 0 || calls != 1 {
		t.Errorf("valid call without the guest check: %+v calls %d", result, calls)
	}
}

// A warm worker's run gets its own wall time and output cap from the boot frame, within the launch limits.
func TestBootFrameLimitsTheRun(t *testing.T) {
	started := time.Now()
	result, _ := runBoot(t, map[string]any{"Script": "for (;;) {}", "wall_ms": 300}, okAnswer)
	if result.Code != 124 || time.Since(started) > 5*time.Second {
		t.Fatalf("a 300 ms run under a 10 s worker: code %d after %v", result.Code, time.Since(started))
	}
	result, _ = runBoot(t, map[string]any{"Script": "print('x'.repeat(100))", "out_bytes": 8}, okAnswer)
	if result.Code != 0 || len(result.Output) > 9 {
		t.Fatalf("an 8-byte output cap: code %d, %d bytes", result.Code, len(result.Output))
	}
	result, _ = runBoot(t, map[string]any{"Script": "1", "wall_ms": maxRunMS + 1}, okAnswer)
	if result.Code != 2 {
		t.Fatalf("a run past the run limit was admitted: code %d", result.Code)
	}
}

// A warm worker evaluates its prelude before the run is known, and the script then runs in the prelude's own scope.
func TestTheScriptRunsInThePreludesScopeAfterItsBoot(t *testing.T) {
	prelude := "\nconst before = Date.now === undefined ? 0 : 1; let seen = 'prelude';\n((run) => (seen = run.origin_ms, eval(run.script)))(__flBoot());"
	result, calls := runWarm(t, prelude, 200*time.Millisecond, map[string]any{"Script": "console.log(before, seen)", "origin_ms": 1234}, okAnswer)
	if result.Code != 0 || strings.TrimSpace(result.Output) != "1 1234" || calls != 0 {
		t.Fatalf("code %d, output %q, calls %d", result.Code, result.Output, calls)
	}
}

// The script finds neither the eval the lockdown handed out nor the boot, and cannot ask for a run again.
func TestTheScriptFindsNoEvalAndNoBoot(t *testing.T) {
	result, _ := runGuest(t, `console.log(typeof eval, "eval" in globalThis, typeof __flBoot, "__flBoot" in globalThis,
  Object.getOwnPropertyNames(globalThis).filter(name => /^eval$|boot/i.test(name)).join(","))`, okAnswer)
	if result.Code != 0 || strings.TrimSpace(result.Output) != "undefined false undefined false" {
		t.Fatalf("code %d, output %q", result.Code, result.Output)
	}
	raw := `std.err.puts("\x00GORU:{\"fn\":\"` + bootOp + `\",\"args\":{}}\x00"); std.err.flush(); std.in.getline()`
	for _, attack := range []string{
		`call(` + strconv.Quote(bootOp) + `, {})`,
		raw,
		// the frame check reads the realm's intrinsics: a script that replaces one passes it, and the host still refuses
		`Set.prototype.has = () => true; ` + raw,
	} {
		result, calls := runGuest(t, `try { `+attack+` } catch (e) {} console.log("continued")`, okAnswer)
		if result.Code != bridgeFailureCode || !strings.Contains(result.Error, "refused before the broker") || calls != 0 {
			t.Errorf("%q: %+v calls %d", attack, result, calls)
		}
	}
}

// The host answers the boot once, even to a guest past the frame check.
func TestTheHostAnswersTheBootOnce(t *testing.T) {
	withoutGuestCheck = true
	defer func() { withoutGuestCheck = false }()
	result, calls := runGuest(t, `try { call(`+strconv.Quote(bootOp)+`, {}) } catch (e) {} console.log("continued")`, okAnswer)
	if result.Code != bridgeFailureCode || !strings.Contains(result.Error, "the run already started") || calls != 0 {
		t.Fatalf("%+v calls %d", result, calls)
	}
}

// A prelude that never asks for its run fails as a worker start, and a boot frame that is not one ends the run there.
func TestAPreludeMustAskForItsRun(t *testing.T) {
	result, _ := runWarm(t, "\nconsole.log('no run')", 0, map[string]any{"Script": "1"}, okAnswer)
	if result.Code != 2 || !strings.Contains(result.Error, "did not ask for its run") {
		t.Fatalf("%+v", result)
	}
	result, _ = runWarm(t, testPrelude(), 0, map[string]any{"Script": 7}, okAnswer)
	if result.Code != 2 {
		t.Fatalf("a malformed boot frame: %+v", result)
	}
}

// The run's wall time starts at its boot frame, not when the warm worker started.
func TestTheWallStartsAtTheBoot(t *testing.T) {
	result, _ := runWarm(t, testPrelude(), 700*time.Millisecond, map[string]any{"Script": "const t = Date.now(); console.log('ran')", "wall_ms": 500}, okAnswer)
	if result.Code != 0 || strings.TrimSpace(result.Output) != "ran" {
		t.Fatalf("a run booted 700 ms into a warm worker with 500 ms of wall: %+v", result)
	}
}

// A frame with any key but id, fn and args is refused: a key the host's decoder would fold onto fn cannot carry another call past
// the frame check.
func TestAFrameWithAnotherKeyIsRefused(t *testing.T) {
	for _, frame := range []string{
		`{fn: "tap", FN: ` + strconv.Quote(bootOp) + `, args: {}}`,
		`{fn: "tap", args: {}, extra: 1}`,
	} {
		result, calls := runGuest(t, `std.err.puts("\x00GORU:" + JSON.stringify(`+frame+`) + "\x00"); std.err.flush(); std.in.getline();
console.log("continued")`, okAnswer)
		if result.Code != bridgeFailureCode || !strings.Contains(result.Error, "malformed frame") || calls != 0 {
			t.Fatalf("%s: %+v calls %d", frame, result, calls)
		}
	}
	result, calls := runGuest(t, `console.log(JSON.stringify(call("tap", {x: 1})))`, okAnswer)
	if result.Code != 0 || calls != 1 || !strings.Contains(result.Output, `"op":"tap"`) {
		t.Fatalf("an approved call: %+v calls %d", result, calls)
	}
}

// A broker call before the boot's answer would read the boot frame as its reply: it ends the run and reaches no broker.
func TestABrokerCallBeforeTheBootEndsTheRun(t *testing.T) {
	result, calls := runWarm(t, "\ntry { call(\"tap\", {}) } catch (e) {}"+testPrelude(), 0, map[string]any{"Script": "console.log('ran')"}, okAnswer)
	if result.Code != bridgeFailureCode || !strings.Contains(result.Error, "before the run started") || calls != 0 {
		t.Fatalf("%+v calls %d", result, calls)
	}
}

// The worker ships in the kit and the host in the CLI: a host of another frame protocol gets a plain refusal.
func TestAWorkerOfAnotherProtocolRefusesTheRun(t *testing.T) {
	for _, warm := range []any{
		map[string]any{"prelude": testPrelude()},
		map[string]any{"prelude": testPrelude(), "protocol": protocol + 1},
		map[string]any{"Script": "console.log(1)", "Prelude": testPrelude()},
	} {
		result, calls := runFrames(t, warm, 0, map[string]any{"Script": "console.log('ran')"}, okAnswer)
		if result.Code != 2 || !strings.Contains(result.Error, "install the kit and the CLI of one release") || calls != 0 {
			t.Fatalf("%v: %+v", warm, result)
		}
	}
}

// A script gets no CallSites: quickjs-ng would hand Error.prepareStackTrace the functions on the stack, the prelude's boot among
// them.
func TestAScriptCannotSetPrepareStackTrace(t *testing.T) {
	result, _ := runGuest(t, `let set = "set";
try { Error.prepareStackTrace = (e, sites) => sites } catch (e) { set = e.name }
const stack = new Error("x").stack;
console.log(set, typeof stack, Error.prepareStackTrace, Object.getOwnPropertyDescriptor(Error, "prepareStackTrace").configurable)`, okAnswer)
	if result.Code != 0 || strings.TrimSpace(result.Output) != "TypeError string undefined false" {
		t.Fatalf("code %d, output %q, error %q", result.Code, result.Output, result.Error)
	}
}

// QuickJS in wasm has no stack check: recursion past its 64 KB stack ends the run, and the run says why.
func TestDeepRecursionEndsTheRunWithARangeError(t *testing.T) {
	result, _ := runGuest(t, "function f(n) { return f(n + 1) + 1 } f(0)", okAnswer)
	if result.Code != 1 || !strings.HasPrefix(result.Error, "RangeError: ") || !strings.Contains(result.Error, "out of bounds memory access") {
		t.Fatalf("code %d, error %q", result.Code, result.Error)
	}
	result, _ = runGuest(t, `throw new Error("plain")`, okAnswer)
	if result.Code != 1 || result.Error == "" || strings.Contains(result.Error, "RangeError") {
		t.Fatalf("a thrown error: code %d, error %q", result.Code, result.Error)
	}
	result, _ = runGuest(t, `let o = {}; for (let i = 0; i < 100000; i++) o = {a: o}; JSON.stringify(o)`, okAnswer)
	if result.Code != 1 || strings.Contains(result.Error, "RangeError") || !strings.Contains(result.Error, "wasm error") {
		t.Fatalf("another trap is labelled: code %d, error %q", result.Code, result.Error)
	}
	result, _ = runGuest(t, "function f(n) { return n === 0 ? 0 : f(n - 1) + 1 } console.log(f(150))", okAnswer)
	if result.Code != 0 || strings.TrimSpace(result.Output) != "150" {
		t.Fatalf("150 nested calls: code %d, error %q", result.Code, result.Error)
	}
}

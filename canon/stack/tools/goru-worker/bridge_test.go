package main

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"io"
	"net"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/caffeineduck/goru/executor"
	"github.com/caffeineduck/goru/hostfunc"
	"github.com/caffeineduck/goru/language/javascript"
	"golang.org/x/sys/unix"
)

var testOps = []string{"look", "tap"}

// withoutGuestCheck stands in for a guest that has subverted the in-realm frame
// check: the engine then runs with the raw bridge and only the host decides.
var withoutGuestCheck bool

func testEngine(t *testing.T) *executor.Executor {
	t.Helper()
	registry := hostfunc.NewRegistry()
	for _, op := range testOps {
		registry.Register(op, func(ctx context.Context, args map[string]any) (any, error) {
			return ctx.Value(brokerKey{}).(*broker).forward(ctx, op, args)
		})
	}
	registry.Register(rejectOp, rejectCall)
	lockdown = guestLockdown(testOps)
	if withoutGuestCheck {
		lockdown = ""
	}
	engine, err := executor.New(registry, executor.WithEngine(executor.EngineCompiler),
		executor.WithPrecompile(javascript.New()))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = engine.Close() })
	return engine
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
	result := engine.Run(context.Background(), javascript.New(), `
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

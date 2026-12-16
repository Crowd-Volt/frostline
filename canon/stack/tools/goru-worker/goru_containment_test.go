// REVIEW-goru-jail containment suite, worker half (copy to canon/stack/tools/goru-worker/goru_containment_test.go).
// Hostile guest scripts and the refusal each must get. All pass on c22220f0f (amd64, Linux 6.17, Landlock ABI 6).
// Run: FROSTLINE_GORU_TEST=1 bash build.sh OUT (needs TMPDIR short enough for a Unix socket path, e.g. $HOME/t).
package main

import (
	"context"
	"encoding/json"
	"net"
	"os"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/unix"
)

// runGuestLang is runGuest with a language in the boot frame.
func runGuestLang(t *testing.T, script, lang string, answer func(req map[string]any, conn net.Conn) bool) (outcome, int) {
	return runGuestWall(t, script, lang, 10*time.Second, answer)
}

func runGuestWall(t *testing.T, script, lang string, wall time.Duration, answer func(req map[string]any, conn net.Conn) bool) (outcome, int) {
	t.Helper()
	engine := testEngine(t)
	fds, err := unix.Socketpair(unix.AF_UNIX, unix.SOCK_STREAM, 0)
	if err != nil {
		t.Fatal(err)
	}
	wf, hf := os.NewFile(uintptr(fds[0]), "w"), os.NewFile(uintptr(fds[1]), "h")
	worker, err := net.FileConn(wf)
	if err != nil {
		t.Fatal(err)
	}
	host, err := net.FileConn(hf)
	if err != nil {
		t.Fatal(err)
	}
	_ = wf.Close()
	_ = hf.Close()
	defer func() { _ = host.Close() }()
	calls := 0
	done := make(chan struct{})
	go func() {
		defer close(done)
		writeFrame(host, warmFrame{Prelude: testPrelude(), Protocol: protocol})
		writeFrame(host, map[string]string{"Script": script, "Lang": lang})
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
	ctx, cancel := context.WithTimeout(context.Background(), wall)
	defer cancel()
	result := execute(ctx, engine, worker, limits{WallMS: uint32(wall.Milliseconds()), CPU: 10, Output: 4096})
	_ = worker.Close()
	<-done
	return result, calls
}

// RVGORU-1: the guest must not reach QuickJS's native modules (qjs:os, qjs:std) by any spelling.
func TestRVGORUNoNativeModuleBySpelling(t *testing.T) {
	probe := `.then(m => console.log("REACHED " + Object.keys(m).length + " " + typeof m.readdir + " " + typeof m.evalScript), e => console.log("DENIED " + e))`
	esc := "\\" + "u0069mport"
	escU := "\\" + "u{69}mport"
	cases := []struct{ name, lang, script string }{
		{"js-escaped", "js", esc + `("qjs:os")` + probe},
		{"js-escaped-std", "js", `\u{69}mport("qjs:std")` + probe},
		{"ts-escaped", "ts", esc + `("qjs:os")` + probe},
		{"ts-escaped-std", "ts", `const k: string = "qjs:std"; ` + esc + `(k)` + probe},
		{"ts-escaped-u", "ts", escU + `("qjs:os")` + probe},
	}
	for _, c := range cases {
		result, _ := runGuestLang(t, c.script, c.lang, okAnswer)
		t.Logf("%s: code=%d out=%q err=%q", c.name, result.Code, strings.TrimSpace(result.Output), result.Error)
		if strings.Contains(result.Output, "REACHED") {
			t.Errorf("%s: guest reached a native module: %q", c.name, result.Output)
		}
	}
}

// RVGORU-2: other code-from-string sinks stay closed.
func TestRVGORUNoCodeFromString(t *testing.T) {
	result, _ := runGuestLang(t, `
const r = {};
const tryit = (k, f) => { try { const v = f(); r[k] = "allowed:" + typeof v; } catch (e) { r[k] = "blocked"; } };
tryit("asyncArrow", () => Object.getPrototypeOf(async () => {}).constructor("return 1"));
tryit("boundCtor", () => (function(){}).bind(null).constructor("return 1"));
tryit("classCtor", () => (class {}).constructor("return 1"));
tryit("reflect", () => Reflect.construct(Object.getPrototypeOf(function(){}).constructor, ["return 1"]));
tryit("setTimeoutStr", () => setTimeout("globalThis.__x = 1", 0));
tryit("evalGlobal", () => globalThis["ev" + "al"]("1"));
tryit("stdEval", () => std.evalScript("1"));
r.globals = Object.getOwnPropertyNames(globalThis).filter(n => !/^[A-Z]/.test(n)).sort().join(",");
console.log(JSON.stringify(r));
`, "js", okAnswer)
	t.Logf("code=%d out=%s err=%q", result.Code, result.Output, result.Error)
	var r map[string]string
	if err := json.Unmarshal([]byte(strings.TrimSpace(result.Output)), &r); err != nil {
		t.Fatalf("output %q: %v", result.Output, err)
	}
	for k, v := range r {
		if k != "globals" && v != "blocked" {
			t.Errorf("%s = %s", k, v)
		}
	}
}

// RVGORU-3: resource abuse stays inside the guest: a typed failure or the deadline, never a host crash or a broker call.
func TestRVGORUResourceAbuseStaysInTheGuest(t *testing.T) {
	cases := []struct {
		name, script string
		wall         time.Duration
		code         int
	}{
		{"memory", `const a = []; for (;;) a.push(new ArrayBuffer(1 << 24));`, 20 * time.Second, 1},
		{"string", `let s = "x"; for (;;) s += s;`, 20 * time.Second, 1},
		{"recursion", `const f = n => f(n + 1) + 1; f(0);`, 20 * time.Second, 1},
		{"spin", `for (;;) {}`, 1500 * time.Millisecond, 124},
		{"microtasks", `(async () => { const f = () => Promise.resolve().then(f); f(); await new Promise(() => {}); })();`, 1500 * time.Millisecond, 124},
	}
	for _, c := range cases {
		start := time.Now()
		result, calls := runGuestWall(t, c.script, "js", c.wall, okAnswer)
		t.Logf("%s: code=%d err=%q in %v", c.name, result.Code, result.Error[:min(len(result.Error), 120)], time.Since(start))
		if result.Code != c.code || calls != 0 {
			t.Errorf("%s: code %d (want %d), broker calls %d", c.name, result.Code, c.code, calls)
		}
	}
	result, _ := runGuestLang(t, `for (let i = 0; i < 100000; i++) console.log("y".repeat(100));`, "js", okAnswer)
	if len(result.Output) > 4097 {
		t.Errorf("output not capped: %d bytes", len(result.Output))
	}
}

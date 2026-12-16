//go:build linux

package run

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/codemode/runjson"
)

// Code Mode friction pass (root 11-25, from the DJ agent on 4.37.19; test_codemode_friction.py, ported): each test names the
// item it proves. The docs' wording of d.wait stays a Python test (test_codemode_friction.py), over frostline_code_mode.

const frictionCaughtThenGoOn = `let caught = null; try { d.tap("Definitely Not Here 123") } catch (e) { caught = e.code }` + "\n" +
	`const second = d.tap("Go"); return {caught, second: second.ok}`

// frictionTaps answers a tap by label with a miss, then with the tap.
func frictionTaps() *fakeDevice {
	var mu sync.Mutex
	n := 0
	return newDevice(map[string]guestReply{"tap-label": func([]string) jsonValue {
		mu.Lock()
		defer mu.Unlock()
		n++
		if n == 1 {
			return missReply()
		}
		return runjson.Object{"ok": true, "cmd": "tap-label", "label": "Go"}
	}})
}

func TestGuestFriction1CaughtFailedTapLetsTheNextCallSucceed(t *testing.T) {
	device := frictionTaps()
	run := runGuest(t, frictionCaughtThenGoOn, device, nil)
	if got := run.value(t); !jsonEqual(t, got, runjson.Object{"caught": "not-found", "second": true}) {
		t.Fatalf("got %v", got)
	}
	if run.firstFailure() != nil { // the run's result: nothing ended it
		t.Fatalf("first failure %v", run.firstFailure())
	}
	if n := device.count("tap-label"); n != 2 {
		t.Fatalf("%d taps by label", n)
	}
	// and the run's result (the worker variant) is ok, with the script's value
	result := run.result(t, nil)
	value, err := runjson.Decode([]byte(strings.TrimSpace(result["stdout"].(string)))) //nolint:forcetypeassert // the result's stdout is text
	if result["ok"] != true || err != nil || !jsonEqual(t, value, runjson.Object{"caught": "not-found", "second": true}) {
		t.Fatalf("result %v", result)
	}
}

// frictionPause is a d.wait({ms}) envelope.
func frictionPause(ms any) runjson.Object {
	return runjson.Object{"op": "device", "args": runjson.Object{"path": "wait", "options": runjson.Object{"ms": ms}}}
}

func TestGuestFriction2APauseIsAppTime(t *testing.T) {
	ctx := context.Background()
	b := guestBroker(t, newDevice(nil), &BrokerOptions{RunID: "r-fr"})
	started := time.Now()
	reply := b.HandleValue(ctx, frictionPause(120))
	if waited, _ := runjson.Number(reply["waited_ms"]); reply["ok"] != true || waited != 120 || time.Since(started) < 120*time.Millisecond {
		t.Fatalf("reply %v after %s", reply, time.Since(started))
	}
	b.mu.Lock()
	b.timeScale = 3 // a --time-scale 3 device: 50 app ms is 150 host ms
	b.mu.Unlock()
	started = time.Now()
	if reply = b.HandleValue(ctx, frictionPause(50)); reply["ok"] != true || time.Since(started) < 150*time.Millisecond {
		t.Fatalf("scaled pause %v after %s", reply, time.Since(started))
	}
	if reply = b.HandleValue(ctx, frictionPause(-1)); reply["error"] != "usage" {
		t.Fatalf("negative pause %v", reply)
	}
	if first := b.Outcome().FirstFailed; first != nil {
		t.Fatalf("first failure %v", first)
	}
}

func TestGuestFriction2APausePastTheDeadlineIsRefusedAtOnce(t *testing.T) {
	b := guestBroker(t, newDevice(nil), &BrokerOptions{RunID: "r-fr", Deadline: time.Now().Add(time.Second), Timeout: 45})
	started := time.Now()
	refused := b.HandleValue(context.Background(), frictionPause(5000))
	if time.Since(started) >= 500*time.Millisecond || refused["error"] != "timeout" ||
		!strings.Contains(refused["message"].(string), "d.wait({ms: 5000}) would end after the run's 45 s timeout") { //nolint:forcetypeassert // a refusal's message is text
		t.Fatalf("refused %v after %s", refused, time.Since(started))
	}
	if first := b.Outcome().FirstFailed; first != nil { // the script may catch it and finish
		t.Fatalf("first failure %v", first)
	}
}

func TestGuestFriction2TheFourFormsOfDWait(t *testing.T) {
	device := newDevice(map[string]guestReply{"wait": runjson.Object{"ok": true, "cmd": "wait", "label": "Home"}})
	run := runGuest(t, "const label = d.wait(\"Home\").ok; const still = d.wait({still: true}).ok;\n"+
		"const t0 = Date.now(); const pause = d.wait({ms: 150}); const paused = Date.now() - t0;\n"+
		"let n = 0; const met = d.wait(() => ++n >= 3 && {n}, {every: 0.25});\n"+
		"let caught; try { d.wait(() => d.look().verdict === 'blank' && 'blank', {timeout: 0.2, every: 0.25}) }\n"+
		"catch (e) { caught = {code: e.code, name: e.name, last: e.last, message: e.message} }\n"+
		"let bad; try { d.wait(async () => true) } catch (e) { bad = e.message }\n"+
		"return {label, still, waited: pause.waited_ms, paused, met: met.value, polls: met.polls, caught, bad}", device, nil)
	got := usabilityObject(t, run.value(t))
	if !jsonEqual(t, []any{got["label"], got["still"]}, []any{true, true}) || usabilityNumber(t, got["waited"]) != 150 {
		t.Fatalf("got %v", got)
	}
	if usabilityNumber(t, got["paused"]) < 150 || !jsonEqual(t, []any{got["met"], got["polls"]}, []any{runjson.Object{"n": 3}, 3}) {
		t.Fatalf("got %v", got)
	}
	caught := usabilityObject(t, got["caught"])
	if !jsonEqual(t, []any{caught["code"], caught["name"], caught["last"]}, []any{"timeout", "FrostlineError", false}) {
		t.Fatalf("caught %v", caught)
	}
	if message, _ := caught["message"].(string); !regexp.MustCompile(`^d\.wait gave up after 0\.2 app s and \d+ poll\(s\); the predicate last returned false`).MatchString(message) {
		t.Fatalf("message %q", message)
	}
	if bad, _ := got["bad"].(string); !strings.Contains(bad, "pass a plain function, not an async one") {
		t.Fatalf("bad %q", bad)
	}
	if device.count("wait") == 0 || run.firstFailure() != nil {
		t.Fatalf("verbs %v, first failure %v", device.asked(), run.firstFailure())
	}
}

func TestGuestFriction2TimersThrowWithTheDWaitToUse(t *testing.T) {
	for _, c := range []struct{ script, text string }{
		{"setTimeout(() => 1, 250)", "setTimeout is unavailable in Frostline scripts. Use d.wait({ms: 250}) to pause, " +
			"or d.wait(() => cond) to wait for a condition."},
		{"await new Promise(r => setTimeout(r, 500))", "setTimeout is unavailable in Frostline scripts. Use d.wait({ms: 500}) " +
			"to pause, or d.wait(() => cond) to wait for a condition."},
		{"async function pause() { await new Promise(r => setTimeout(r, 40)) } await pause()",
			"setTimeout is unavailable in Frostline scripts. Use d.wait({ms: 40}) to pause"},
		{"setTimeout(() => 1)", "setTimeout is unavailable in Frostline scripts. Use d.wait({ms: N}) to pause"},
		{"setInterval(() => 1, 100)", "setInterval is unavailable in Frostline scripts. Loop instead: " +
			"for (let i = 0; i < n; i++) { d.wait({ms: 100}); ... }, or use d.wait(() => cond)"},
	} {
		t.Run(c.script, func(t *testing.T) {
			run := runGuest(t, c.script, newDevice(nil), nil)
			if run.status == 0 || !strings.Contains(run.out, c.text) {
				t.Fatalf("exit %d:\n%s", run.status, run.out)
			}
		})
	}
}

func TestGuestFriction2APredicateWaitCannotSpendTheCallBudget(t *testing.T) {
	// #1624 review 2: refused up front when it could poll more than half the calls left; every has a 0.25 s floor
	run := runGuest(t, "const seen = [];\n"+
		"for (const options of [{timeout: 600, every: 0.25}, {every: 0.1}]) {\n"+
		"  try { d.wait(() => false, options) } catch (e) { seen.push(e.message) } }\n"+
		"return seen", newDevice(nil), nil)
	seen := usabilityList(t, run.value(t))
	budget, _ := seen[0].(string)
	floor, _ := seen[1].(string)
	if !strings.Contains(budget, "could poll 2401 times (timeout 600 s / every 0.25 s), more than half of the 2000 calls left in this run; "+
		"raise every or lower timeout") {
		t.Fatalf("budget %q", budget)
	}
	if !strings.Contains(floor, "takes every from 0.25 to 60 app seconds with a predicate") {
		t.Fatalf("floor %q", floor)
	}
	if calls := run.broker.Outcome().Calls; calls != 0 { // refused before any call
		t.Fatalf("calls %d", calls)
	}
}

func TestGuestFriction2APredicateWaitNearTheDeadlineTakesOneLastLook(t *testing.T) {
	// #1624 review 3: the pause is clamped to the time left; with none left the predicate runs once more and the error is the
	// predicate's timeout (with last), cut short by the run deadline, not a refused pause
	b := guestBroker(t, newDevice(nil), &BrokerOptions{RunID: "r-fr", Deadline: time.Now().Add(1200 * time.Millisecond), Timeout: 45})
	run := runGuest(t, "let n = 0;\n"+
		"try { d.wait(() => { n++; return null }, {timeout: 30, every: 0.5}) }\n"+
		"catch (e) { return {code: e.code, last: e.last, message: e.message, n} }", nil, &guestOptions{broker: b})
	caught := usabilityObject(t, run.value(t))
	if !jsonEqual(t, []any{caught["code"], caught["last"]}, []any{"timeout", nil}) {
		t.Fatalf("caught %v", caught)
	}
	message, _ := caught["message"].(string)
	if !regexp.MustCompile(`^d\.wait gave up after [0-9.]+ app s and \d+ poll\(s\), cut short by the run deadline; the predicate last returned null$`).MatchString(message) ||
		strings.Contains(message, "d.wait({ms") {
		t.Fatalf("message %q", message)
	}
	if usabilityNumber(t, caught["n"]) < 2 {
		t.Fatalf("n %v", caught["n"])
	}
}

func TestGuestFriction2AnAsyncPredicateIsRefusedBeforeAnyCall(t *testing.T) {
	// #1624 review 4: an async function is refused before the first call; a returned promise is caught, never left unhandled
	run := runGuest(t, "const seen = [];\n"+
		"try { d.wait(async () => true) } catch (e) { seen.push(e.message) }\n"+
		"try { d.wait(() => Promise.reject(new Error('late'))) } catch (e) { seen.push(e.message) }\n"+
		"return seen", newDevice(nil), nil)
	seen := usabilityList(t, run.value(t))
	notAsync, _ := seen[0].(string)
	promise, _ := seen[1].(string)
	if !strings.Contains(notAsync, "pass a plain function, not an async one") || !strings.Contains(promise, "runs its predicate synchronously: it returned a Promise") {
		t.Fatalf("seen %v", seen)
	}
	if _, rest, _ := strings.Cut(run.out, "\n"); strings.Contains(rest, "late") { // no unhandled rejection printed
		t.Fatalf("out %q", run.out)
	}
	if calls := run.broker.Outcome().Calls; calls != 0 {
		t.Fatalf("calls %d", calls)
	}
}

func TestGuestFriction2TheClockAdvancesWithoutCalls(t *testing.T) {
	started := time.Now()
	run := runGuest(t, "const t0 = Date.now(); let n = 0; while (Date.now() - t0 < 200 && n++ < 5e6) {} return Date.now() - t0", newDevice(nil), nil)
	if waited := usabilityNumber(t, run.value(t)); waited < 200 || time.Since(started) > 15*time.Second { // Date.now() is not frozen
		t.Fatalf("waited %v", waited)
	}
	if calls := run.broker.Outcome().Calls; calls != 0 {
		t.Fatalf("calls %d", calls)
	}
}

func TestGuestFriction5AScriptSeesWhatWasExpectedTheClosestLabelAndTheScreen(t *testing.T) {
	// the core message (test_expect.py pins its text) reaches the script whole, with the screen named once
	message := "step 'expect': expected visible 'Submit order' within 2 s of app time; not met: visible 'Submit order' " +
		"(closest on screen: 'Submit'). Screen shows: Home | Submit | Cancel"
	device := newDevice(map[string]guestReply{"expect": runjson.Object{"ok": false, "cmd": "expect", "error": "expectation", "message": message,
		"first_unmet": "visible 'Submit order'", "screen": runjson.Object{"labels": []any{"Home", "Submit", "Cancel"}}}})
	run := runGuest(t, `try { d.expect({visible: "Submit order", timeout: 2}) } catch (e) { return {code: e.code, message: e.message} }`, device, nil)
	if got := run.value(t); !jsonEqual(t, got, runjson.Object{"code": "expectation", "message": message}) {
		t.Fatalf("got %v", got)
	}
}

// frictionCanon is a file of the canon tree.
func frictionCanon(t *testing.T, path string) string {
	t.Helper()
	data, err := os.ReadFile(filepath.Join("..", "..", "..", path)) // #nosec G304 -- a file of the canon tree
	if err != nil {
		t.Fatal(err)
	}
	return string(data)
}

func TestGuestFriction3TheDefaultIs300SEverywhereAndTheMaximumStays600(t *testing.T) {
	if DefaultTimeoutS != 300 || MaxTimeoutS != 600 {
		t.Fatalf("timeouts %v %v", DefaultTimeoutS, MaxTimeoutS)
	}
	var tools []struct {
		InputSchema struct {
			Properties map[string]struct {
				Description string  `json:"description"`
				Maximum     float64 `json:"maximum"`
			} `json:"properties"`
		} `json:"inputSchema"`
		Name string `json:"name"`
	}
	if err := json.Unmarshal([]byte(frictionCanon(t, "go/codemode/testdata/mcp-tools.json")), &tools); err != nil {
		t.Fatal(err)
	}
	found := false
	for _, tool := range tools {
		if tool.Name == "execute" {
			found = true
			timeout := tool.InputSchema.Properties["timeout"]
			if timeout.Maximum != 600 || timeout.Description != "Host seconds the script may run (default 300, up to 600)." {
				t.Fatalf("execute's timeout %+v", timeout)
			}
		}
	}
	if !found {
		t.Fatal("mcp-tools.json has no execute")
	}
	var verbs struct {
		CodeMode struct {
			Surface struct {
				Conventions []string `json:"conventions"`
			} `json:"surface"`
		} `json:"code_mode"`
	}
	if err := json.Unmarshal([]byte(frictionCanon(t, "stack/tools/verbs.json")), &verbs); err != nil {
		t.Fatal(err)
	}
	limits := ""
	for _, rule := range verbs.CodeMode.Surface.Conventions {
		if strings.HasPrefix(rule, "Limits.") {
			limits = rule
			break
		}
	}
	if !strings.Contains(limits, "300 s of host time by default") {
		t.Fatalf("Limits rule %q", limits)
	}
	skill := frictionCanon(t, "docs/agent/SKILL.md")
	if !strings.Contains(skill, "A script stops after 300 s of wall time by default") || regexp.MustCompile(`stops (at|after) 60 s`).MatchString(skill) {
		t.Fatal("SKILL.md does not say the 300 s default")
	}
}

func TestGuestFriction3ATimeoutNamesTheLimitItHitAndHowToRaiseIt(t *testing.T) {
	advice := timeoutAdviceS(45)
	if want := "45 s timeout (raise it with --timeout N for frostline run, or timeout for MCP execute; default 300 s, up to 600 s)"; advice != want {
		t.Fatalf("advice %q, want %q", advice, want)
	}
	b := guestBroker(t, newDevice(nil), &BrokerOptions{RunID: "r-fr", Deadline: time.Now().Add(-time.Second), Timeout: 45})
	late := b.HandleValue(context.Background(), runjson.Object{"op": "rows"})
	if late["error"] != "timeout" || late["message"] != "the run reached its "+advice+" before this call" {
		t.Fatalf("late %v", late)
	}
	// the run that ran out says the same limit (run_script's "script ran past its {timeout_advice(timeout)}")
	kind, message := ending(&finished{req: &Request{Timeout: 45}, timedOut: true}, Outcome{}, "")
	if kind != "timeout" || message != "script ran past its "+advice {
		t.Fatalf("ending %q %q", kind, message)
	}
}

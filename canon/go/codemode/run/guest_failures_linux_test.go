//go:build linux

package run

import (
	"context"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/codemode/runjson"
)

// Code Mode failure semantics (bench 11-24, findings 1 and 2; stack/tools/tests/test_codemode_failures.py, ported).
//
// One rule: a call that does not succeed throws a FrostlineError; a call that returns has ok: true. A typed failure the script can
// act on (not found, expectation unmet, busy, a refusal, a verb's own timeout) is catchable and the run goes on. A failure that
// leaves the device unverified, or a budget or security stop, ends the run and says so. The guest is node running the real
// prelude against a real Broker (guest_bridge_linux_test.go).

// failuresPNG is a 1x1 PNG.
const failuresPNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="

// failuresMiss is MISS with its fields replaced by more.
func failuresMiss(more runjson.Object) runjson.Object {
	reply := missReply()
	for k, v := range more {
		reply[k] = v
	}
	return reply
}

// failuresRun is test_codemode_failures.run: the script on a fresh broker for device d1.
func failuresRun(t *testing.T, script string, device *fakeDevice, opts *BrokerOptions) *guestRun {
	t.Helper()
	return runGuest(t, script, device, &guestOptions{opts: opts})
}

// failuresText is the script's printed output, trimmed (Python's out.strip()), after a clean exit.
func failuresText(t *testing.T, run *guestRun) string {
	t.Helper()
	if run.status != 0 {
		t.Fatalf("the guest exited %d:\n%s", run.status, run.out)
	}
	return strings.TrimSpace(run.out)
}

func failuresWant(t *testing.T, run *guestRun, want jsonValue) {
	t.Helper()
	if got := run.value(t); !jsonEqual(t, got, want) {
		t.Fatalf("the script returned %s, want %s\n%s", runjson.Encode(got), runjson.Encode(want), run.out)
	}
}

func failuresNoFailure(t *testing.T, run *guestRun) {
	t.Helper()
	if first := run.firstFailure(); first != nil {
		t.Fatalf("the run failed: %s\n%s", runjson.Encode(first), run.out)
	}
}

func failuresVerbs(t *testing.T, device *fakeDevice, want ...string) {
	t.Helper()
	if got := device.asked(); !slices.Equal(got, want) {
		t.Fatalf("the device was asked for %q, want %q", got, want)
	}
}

// --- CatchableFailures

// The bench repro: fl.snapshot(); try { await d.tap(missing) } catch {}; fl.snapshot() crashed with a TypeError.
func TestGuestFailuresScriptCanTryCheckAndBranch(t *testing.T) {
	device := newDevice(map[string]guestReply{"tap-label": missReply()})
	run := failuresRun(t, `fl.snapshot(); let found = true; try { await d.tap("Definitely Not Here 123") } catch (e) { found = e.code }
const after = fl.snapshot(); return {found, labels: after.visible_text().items}`, device, nil)
	failuresWant(t, run, runjson.Object{"found": "not-found", "labels": []any{"Home", "Go"}})
	failuresNoFailure(t, run)
	if n := device.count("look"); n != 2 {
		t.Fatalf("look asked %d times, want 2", n)
	}
}

func TestGuestFailuresTypedFailureIsAnErrorWithItsReply(t *testing.T) {
	device := newDevice(map[string]guestReply{"tap-label": missReply()})
	run := failuresRun(t, `const kinds = []; for (const label of ["a", "b"]) { try { d.tap(label) } catch (e) {
kinds.push([e.name, e.code, e.call, e.reply.ok, e.message]) } }
d.tap({x: 1, y: 2}); return kinds`, device, nil)
	one := []any{"FrostlineError", "not-found", "tap", false, missReply()["message"]}
	failuresWant(t, run, []any{one, one})
	failuresVerbs(t, device, "tap-label", "tap-label", "tap")
	failuresNoFailure(t, run)
}

func TestGuestFailuresEveryTypedKindIsCatchable(t *testing.T) {
	for _, kind := range []string{"not-found", "expectation", "busy", "no-effect", "stale-ref", "permission", "timeout", "unsupported"} {
		t.Run(kind, func(t *testing.T) {
			device := newDevice(map[string]guestReply{"tap-label": runjson.Object{"ok": false, "cmd": "tap-label", "error": kind, "message": "said " + kind}})
			run := failuresRun(t, "try { d.tap(\"x\") } catch (e) { var got = e.code }\nd.tap({x: 1, y: 2}); return got", device, nil)
			if got := failuresText(t, run); got != kind {
				t.Fatalf("got %q, want %q", got, kind)
			}
			failuresNoFailure(t, run)
		})
	}
}

// frame.freeze said ok:false and went on while a missed tap ended the run (bench finding 2).
func TestGuestFailuresNamespaceFailureThrowsLikeACoreFailure(t *testing.T) {
	device := newDevice(map[string]guestReply{"frame": runjson.Object{"ok": false, "cmd": "frame", "error": "unsupported", "message": "frame freeze is unsupported here"}})
	run := failuresRun(t, "try { d.frame.freeze() } catch (e) { var got = [e.name, e.code, e.call, e.reply.ok] }\nreturn {got, again: d.status().ok}", device, nil)
	failuresWant(t, run, runjson.Object{"got": []any{"FrostlineError", "unsupported", "frame.freeze", false}, "again": true})
	failuresNoFailure(t, run)
}

func TestGuestFailuresReturnedReplyAlwaysHasOkTrue(t *testing.T) {
	device := newDevice(map[string]guestReply{"device": runjson.Object{"ok": true, "cmd": "device list", "devices": []any{runjson.Object{"device": "d1"}}}})
	run := failuresRun(t, "return [d.look().ok, d.frame.status().ok, d.device.list().ok, fl.snapshot().complete]", device, nil)
	failuresWant(t, run, []any{true, true, true, true})
}

func TestGuestFailuresRemovedFlHelpersThrowAUsageError(t *testing.T) {
	device := newDevice(map[string]guestReply{"tap-label": missReply()})
	run := failuresRun(t, `try { fl.tap_and_diff("x") } catch (e) { var tapped = [e.name, e.code] }
try { fl.wait_until(s => s.find({text: "Never"}).length > 0, 0) } catch (e) { var waited = e.message.slice(0, 20) }
return {tapped, waited}`, device, nil)
	// removed fl names throw a TypeError that names the successor
	failuresWant(t, run, runjson.Object{"tapped": []any{"TypeError", "usage"}, "waited": "fl.wait_until is now"})
	failuresNoFailure(t, run)
}

func TestGuestFailuresBadArgumentsAreCatchableAndPrintTheAcceptedShape(t *testing.T) {
	device := newDevice(nil)
	run := failuresRun(t, `try { d.tap("x", {count: "many"}) } catch (e) { var got = [e.name, e.code, e.message.includes("Accepted: d.tap")] }
d.look(); return got`, device, nil)
	failuresWant(t, run, []any{"TypeError", "usage", true})
	failuresNoFailure(t, run)
	failuresVerbs(t, device, "look")
}

// --- RunEndingFailures

func TestGuestFailuresUnverifiedDeviceEndsTheRunAndSaysSo(t *testing.T) {
	ending := map[string]runjson.Object{
		"timeout, reply lost":    {"ok": false, "error": "timeout", "message": "inner call reached its wait limit"},
		"client could not start": {"ok": false, "error": "cli", "message": "inner call could not start: x"},
		"reply over budget":      {"ok": false, "error": "budget", "message": "inner call reply exceeds 4 bytes"},
		"no JSON":                {"ok": false, "error": "protocol-error", "message": "bad frame"},
		"tool bug":               {"ok": false, "cmd": "tap-label", "error": "internal", "message": "boom"},
		"tool failed":            {"ok": false, "cmd": "tap-label", "error": "tool-failed", "message": "boom"},
		"device failed":          {"ok": false, "cmd": "tap-label", "error": "device-failed", "message": "boom"},
		"cleanup failed":         {"ok": false, "cmd": "tap-label", "error": "cleanup-failed", "message": "boom"},
	}
	for name, reply := range ending {
		t.Run(name, func(t *testing.T) {
			device := newDevice(map[string]guestReply{"tap-label": reply})
			run := failuresRun(t, `try { d.tap("x") } catch (e) {}
try { d.look() } catch (e) { var next = [e.code, e.reply.cause, e.message] }
try { fl.snapshot() } catch (e) { var snap = [e.name, e.code] }
return {next, snap}`, device, nil)
			got, _ := run.value(t).(runjson.Object)
			next, _ := got["next"].([]any)
			if len(next) != 3 || next[0] != "run-stopped" || next[1] != reply["error"] {
				t.Fatalf("next %v, want run-stopped caused by %v", got["next"], reply["error"])
			}
			message, _ := next[2].(string)
			if !strings.Contains(message, "tap") || !strings.Contains(message, "no later call runs") {
				t.Fatalf("message %q", message)
			}
			if !jsonEqual(t, got["snap"], []any{"FrostlineError", "run-stopped"}) { // never a TypeError
				t.Fatalf("snap %v", got["snap"])
			}
			if run.firstFailure() == nil {
				t.Fatal("no failure ended the run")
			}
			failuresVerbs(t, device, "tap-label", "look") // the failure's own screen lookup; nothing after the stop
		})
	}
}

func TestGuestFailuresTeardownThatLeftResourcesEndsTheRun(t *testing.T) {
	partial := runjson.Object{"ok": false, "cmd": "down", "error": "cleanup-failed", "teardown": "partial", "remaining_resources": []any{runjson.Object{"kind": "supervisor"}}}
	run := failuresRun(t, "try { d.down() } catch (e) { var got = [e.teardown, e.remaining_resources.length] }\n"+
		"try { d.status() } catch (e) { var next = e.code }\nreturn {got, next}", newDevice(map[string]guestReply{"down": partial}), nil)
	failuresWant(t, run, runjson.Object{"got": []any{"partial", 1}, "next": "run-stopped"})
}

func TestGuestFailuresCallLimitAndMalformedCallEndTheRun(t *testing.T) {
	run := failuresRun(t, "let n = 0; try { for (;;) { d.look(); n++ } } catch (e) { var stop = e.code } return {stop, n: n > 0}",
		newDevice(nil), &BrokerOptions{MaxCalls: 5})
	failuresWant(t, run, runjson.Object{"stop": "call-limit", "n": true})
	run = failuresRun(t, "try { call(\"exec\", {argv: [\"id\"]}) } catch (e) {}\nreturn call(\"device\", {path: \"look\", options: {}})", newDevice(nil), nil)
	got, _ := run.value(t).(runjson.Object)
	if got["error"] != "run-stopped" {
		t.Fatalf("the call after a malformed one answered %v", got)
	}
}

// --- MalformedAndLimitedCalls: a frame the prelude never sends, and the call limit, end the run (review of #1486)

func TestGuestFailuresMalformedCallEndsTheRunWhateverOpItNames(t *testing.T) {
	for _, tc := range []struct{ name, frame string }{
		{"unknown device path", `call("device", {path: "exec", options: {}})`},
		{"device path that is not a string", `call("device", {path: 7, options: {}})`},
		{"record through device", `call("device", {path: "record", options: {}})`},
		{"device frame without options", `call("device", {path: "look"})`},
		{"record action", `call("record", {action: "bogus"})`},
		{"artifacts action", `call("artifacts", {action: "bogus"})`},
	} {
		t.Run(tc.name, func(t *testing.T) {
			device := newDevice(nil)
			run := failuresRun(t, "try { "+tc.frame+" } catch (e) {}\ntry { d.look() } catch (e) { return e.code }\nreturn \"went on\"", device, nil)
			if got := failuresText(t, run); got != "run-stopped" {
				t.Fatalf("got %q, want run-stopped", got)
			}
			if run.firstFailure() == nil {
				t.Fatal("no failure ended the run")
			}
			failuresVerbs(t, device) // nothing after the malformed call reached the device
		})
	}
}

func TestGuestFailuresFrameWithExtraKeysEndsTheRun(t *testing.T) {
	b := guestBroker(t, newDevice(nil), &BrokerOptions{RunID: "r-env"})
	ctx := context.Background()
	if got := b.HandleValue(ctx, runjson.Object{"op": "device", "args": runjson.Object{"path": "look", "options": runjson.Object{}}, "x": 1}); got["error"] != "usage" {
		t.Fatalf("a frame with an extra key answered %v", got)
	}
	if got := b.HandleValue(ctx, runjson.Object{"op": "device", "args": runjson.Object{"path": "look", "options": runjson.Object{}}}); got["error"] != "run-stopped" {
		t.Fatalf("the call after it answered %v", got)
	}
}

func TestGuestFailuresScriptMistakeInAValidFrameStaysCatchable(t *testing.T) {
	run := failuresRun(t, `try { d.record({target: "Card", during: () => {}, bogus: 1}) } catch (e) { var got = e.name }
try { fl.artifacts.list({cursor: 7}) } catch (e) { var listed = e.name }
d.look(); return {got, listed}`, newDevice(nil), &BrokerOptions{CaptureImages: true})
	failuresText(t, run)
	failuresNoFailure(t, run)
}

// Deviation from the Python bridge, which kept answering after the hangup: here, as in the worker, the broker closes the stream
// after the reply that arms it, so the calls after it fail on the bridge itself (node's EPIPE; the worker's bridge error).
func TestGuestFailuresCallLimitStopsTheRunAndArmsTheHangup(t *testing.T) {
	run := failuresRun(t, `const errors = [];
for (let i = 0; i < 65; i++) { try { d.look() } catch (e) { errors.push(e.code ?? null) } }
return errors`, newDevice(nil), &BrokerOptions{MaxCalls: 5})
	errs, _ := run.value(t).([]any)
	if len(errs) != 60 || errs[0] != "call-limit" {
		t.Fatalf("errors %v", errs)
	}
	stopped := 1 + maxAfterFailure + 1 // the call limit, then every run-stopped reply up to the one that arms the hangup
	for i, code := range errs[1:stopped] {
		if code != "run-stopped" {
			t.Fatalf("error %d is %v, want run-stopped: %v", i+1, code, errs)
		}
	}
	for _, code := range errs[stopped:] {
		if code == "run-stopped" {
			t.Fatalf("a call after the hangup was answered: %v", errs)
		}
	}
	b := run.broker
	b.mu.Lock()
	limitHit, hangup := b.limitHit, b.hangup
	b.mu.Unlock()
	if !limitHit || !hangup {
		t.Fatalf("limit hit %v, hangup %v", limitHit, hangup)
	}
	if first := run.firstFailure(); first == nil || first["error"] != "call-limit" {
		t.Fatalf("first failure %v", first)
	}
}

func TestGuestFailuresDeadlineEndsTheRunAndTheNextCallSaysRunStopped(t *testing.T) {
	b := guestBroker(t, newDevice(nil), &BrokerOptions{RunID: "r-late", Deadline: time.Now().Add(-time.Second)})
	run := runGuest(t, "const codes = [];\nfor (let i = 0; i < 2; i++) { try { d.look() } catch (e) { codes.push(e.code) } }\nreturn codes",
		nil, &guestOptions{broker: b})
	failuresWant(t, run, []any{"timeout", "run-stopped"})
}

// --- BrokerFailedItsOwnChecks: a failure the broker itself produces (a lost, malformed or oversized reply) is never the script's
// to catch.

func failuresEnds(t *testing.T, call string, replies map[string]guestReply) *guestRun {
	t.Helper()
	return failuresRun(t, "try { "+call+" } catch (e) { var first = e.code }\n"+
		"try { d.logs() } catch (e) { return [first, e.code] }\nreturn [first, \"went on\"]", newDevice(replies), nil)
}

func TestGuestFailuresReplyThatIsNotAnObjectEndsTheRun(t *testing.T) {
	run := failuresEnds(t, "d.frame.freeze()", map[string]guestReply{"frame": func([]string) jsonValue { return nil }})
	failuresWant(t, run, []any{"protocol-error", "run-stopped"})
	if run.firstFailure() == nil {
		t.Fatal("no failure ended the run")
	}
}

// Python patched MAX_CALL_REPLY_BYTES down to 400; the Go limit is a constant, so the reply here is past the real one.
func TestGuestFailuresOversizedReplyEndsTheRun(t *testing.T) {
	run := failuresEnds(t, "d.frame.freeze()", map[string]guestReply{"frame": runjson.Object{"ok": true, "cmd": "frame", "pad": strings.Repeat("x", MaxCallReplyBytes+10)}})
	failuresWant(t, run, []any{"budget", "run-stopped"})
}

func TestGuestFailuresReplyTheBrokerRejectsAfterTheVerbAnsweredEndsTheRun(t *testing.T) {
	for _, tc := range []struct {
		replies map[string]guestReply
		call    string
	}{
		{map[string]guestReply{"autopsy": runjson.Object{"ok": true, "cmd": "autopsy", "redacted": false}}, "d.autopsy()"},
		{map[string]guestReply{"logs": runjson.Object{"ok": true, "cmd": "logs", "cursor": "bad", "lines": []any{}, "truncated": false}}, "d.logs()"},
		{map[string]guestReply{"devices": runjson.Object{"ok": true, "cmd": "devices", "devices": "not a list"}}, "d.device.list()"},
	} {
		t.Run(tc.call, func(t *testing.T) {
			run := failuresEnds(t, tc.call, tc.replies)
			got, _ := run.value(t).([]any)
			if len(got) != 2 || got[1] != "run-stopped" {
				t.Fatalf("got %v\n%s", got, run.out)
			}
			if run.firstFailure() == nil {
				t.Fatal("no failure ended the run")
			}
		})
	}
}

const failuresTakeScript = `try { d.record({target: "Card", during: () => {}}) } catch (e) { var first = e.code }
try { d.look() } catch (e) { return [first, e.code] }
return [first, "went on"]`

func TestGuestFailuresTakeWhoseDeviceBrokeOrWhoseReplyWasLostEndsTheRun(t *testing.T) {
	for name, reply := range map[string]runjson.Object{
		"device failed": {"ok": false, "cmd": "record", "error": "device-failed", "message": "gone"},
		"lost":          {"ok": false, "error": "timeout", "message": "inner call reached its wait limit"},
	} {
		t.Run(name, func(t *testing.T) {
			run := failuresRun(t, failuresTakeScript, newDevice(map[string]guestReply{"record": reply}), &BrokerOptions{CaptureImages: true})
			failuresWant(t, run, []any{"capture-start", "run-stopped"})
			if run.firstFailure() == nil {
				t.Fatal("no failure ended the run")
			}
		})
	}
}

func TestGuestFailuresTakeThatGotNoReplyAtAllEndsTheRun(t *testing.T) {
	run := failuresRun(t, failuresTakeScript, newDevice(map[string]guestReply{"record": func([]string) jsonValue { return nil }}), &BrokerOptions{CaptureImages: true})
	failuresWant(t, run, []any{"capture-start", "run-stopped"})
}

func TestGuestFailuresTakeTheVerbRefusedIsCatchableAndAnUncaughtOneIsTheRuns(t *testing.T) {
	refused := runjson.Object{"ok": false, "cmd": "record", "error": "not-found", "message": "Card is not visible"}
	run := failuresRun(t, "try { d.record({target: \"Card\", during: () => {}}) } catch (e) {}\nreturn d.look().ok",
		newDevice(map[string]guestReply{"record": refused}), &BrokerOptions{CaptureImages: true})
	if got := failuresText(t, run); got != "true" {
		t.Fatalf("got %q", got)
	}
	failuresNoFailure(t, run)
	run = failuresRun(t, `d.record({target: "Card", during: () => {}})`, newDevice(map[string]guestReply{"record": refused}), &BrokerOptions{CaptureImages: true})
	if run.status == 0 {
		t.Fatalf("the script ended well:\n%s", run.out)
	}
	if !run.broker.AdoptUncaught(context.Background()) {
		t.Fatalf("the uncaught take was not adopted:\n%s", run.out)
	}
	if c, _ := run.firstFailure()["call"].(runjson.Object); c["verb"] != "record" {
		t.Fatalf("first failure %v", run.firstFailure())
	}
}

// What the script did and read before its fourth picture is not lost with it.
func TestGuestFailuresAFourthPictureDoesNotEndTheScript(t *testing.T) {
	run := failuresRun(t, "const got = []; for (let i = 0; i < 4; i++) { const seen = d.look({image: true}); got.push(seen.image_attached ? 'shown' : seen.image_reason) }\nreturn got",
		newDevice(map[string]guestReply{"look": runjson.Object{"ok": true, "cmd": "look", "rows": []any{}, "png_b64": failuresPNG}}), &BrokerOptions{CaptureImages: true})
	got, _ := run.value(t).([]any)
	if len(got) != 4 || got[2] != "shown" || got[3] != imageInFile {
		t.Fatalf("got %v", got)
	}
	failuresNoFailure(t, run)
}

// --- UncaughtFailures: a script that dies of a failure it did not catch fails the run with that call's typed error and evidence.

// failuresFinish runs the script and adopts its uncaught error as run_script does (run.adopted).
func failuresFinish(t *testing.T, script string, device *fakeDevice) *guestRun {
	t.Helper()
	run := failuresRun(t, script, device, nil)
	run.adopted = run.broker.AdoptUncaught(context.Background())
	return run
}

func failuresFirstID(t *testing.T, run *guestRun) int64 {
	t.Helper()
	first := run.firstFailure()
	if first == nil {
		t.Fatalf("no failure:\n%s", run.out)
	}
	id, _ := runjson.Int(first["id"])
	return id
}

func TestGuestFailuresUncaughtRunFailsWithTheCallThatKilledIt(t *testing.T) {
	run := failuresFinish(t, `await d.tap("Definitely Not Here 123")`, newDevice(map[string]guestReply{"tap-label": missReply()}))
	if run.status == 0 || !run.adopted {
		t.Fatalf("status %d adopted %v:\n%s", run.status, run.adopted, run.out)
	}
	first := run.firstFailure()
	c, _ := first["call"].(runjson.Object)
	if first["error"] != "not-found" || c["verb"] != "tap" {
		t.Fatalf("first failure %v", first)
	}
	if rows, _ := first["rows"].([]any); len(rows) != 0 {
		t.Fatalf("rows %v, want none (the screen has no rows)", rows)
	}
}

func TestGuestFailuresUncaughtExpectationKeepsItsUnmetConditionAndScreen(t *testing.T) {
	screen := runjson.Object{"labels": []any{"Home", "Go"}, "diff": nil}
	device := newDevice(map[string]guestReply{"expect": runjson.Object{"ok": false, "cmd": "expect", "error": "expectation", "first_unmet": "visible 'Done'", "screen": screen}})
	run := failuresFinish(t, `d.expect({visible: "Done"})`, device)
	if !run.adopted {
		t.Fatalf("not adopted:\n%s", run.out)
	}
	first := run.firstFailure()
	if first["first_unmet"] != "visible 'Done'" || !jsonEqual(t, first["screen"], screen) {
		t.Fatalf("first failure %v", first)
	}
}

func TestGuestFailuresUncaughtCaughtFailureIsNotTheRuns(t *testing.T) {
	run := failuresFinish(t, "try { d.tap(\"x\") } catch (e) {}\nthrow new Error(\"my own bug\")", newDevice(map[string]guestReply{"tap-label": missReply()}))
	if run.status == 0 || run.adopted || run.firstFailure() != nil {
		t.Fatalf("status %d adopted %v first %v", run.status, run.adopted, run.firstFailure())
	}
}

func TestGuestFailuresUncaughtScreenRowsAreFetchedOnce(t *testing.T) {
	device := newDevice(map[string]guestReply{"tap-label": missReply(), "look": runjson.Object{"ok": true, "cmd": "look", "rows": []any{runjson.Object{"label": "Home"}}}})
	run := failuresFinish(t, "for (const l of [\"a\", \"b\", \"c\"]) { try { d.tap(l) } catch (e) {} }\nd.tap(\"d\")", device)
	if !run.adopted {
		t.Fatalf("not adopted:\n%s", run.out)
	}
	if n := device.count("look"); n != 1 { // caught misses cost no diagnostic lookup
		t.Fatalf("look asked %d times, want 1", n)
	}
	if rows := run.firstFailure()["rows"]; !jsonEqual(t, rows, []any{runjson.Object{"label": "Home"}}) {
		t.Fatalf("rows %v", rows)
	}
}

// The message of a caught miss appeared inside the script's own error text, and the run adopted the miss.
func TestGuestFailuresUncaughtOwnErrorIsNotTheFailureItCaughtEarlier(t *testing.T) {
	miss := runjson.Object{"ok": false, "cmd": "tap-label", "error": "not-found", "message": "missing"}
	run := failuresFinish(t, "try { d.tap(\"x\") } catch (e) {}\nd.look(); throw new Error(\"config key missing\")", newDevice(map[string]guestReply{"tap-label": miss}))
	if run.status == 0 || run.adopted || run.firstFailure() != nil {
		t.Fatalf("status %d adopted %v first %v", run.status, run.adopted, run.firstFailure())
	}
}

func TestGuestFailuresUncaughtMultilineMessageIsStillTheFailure(t *testing.T) {
	message := "line one\nline  two"
	run := failuresFinish(t, `d.tap("x")`, newDevice(map[string]guestReply{"tap-label": failuresMiss(runjson.Object{"message": message})}))
	if !run.adopted || run.firstFailure()["message"] != message {
		t.Fatalf("adopted %v first %v", run.adopted, run.firstFailure())
	}
}

func TestGuestFailuresErrorKeepsTheVerbsMessageAsWritten(t *testing.T) {
	message := "line one\nline  two"
	run := failuresRun(t, `try { d.tap("x") } catch (e) { return e.message }`, newDevice(map[string]guestReply{"tap-label": failuresMiss(runjson.Object{"message": message})}), nil)
	// a returned string is printed as is: the message's own lines
	if got := failuresText(t, run); got != message {
		t.Fatalf("got %q, want %q", got, message)
	}
}

func TestGuestFailuresUncaughtRethrownEarlierErrorDiesOfThatCall(t *testing.T) {
	run := failuresFinish(t, "let first; try { d.tap(\"a\") } catch (e) { first = e }\ntry { d.tap(\"b\") } catch (e) {}\nthrow first",
		newDevice(map[string]guestReply{"tap-label": missReply()}))
	if !run.adopted || failuresFirstID(t, run) != 1 {
		t.Fatalf("adopted %v first %v", run.adopted, run.firstFailure())
	}
}

// console.log(e.stack) printed a frame of the caught error; the script then died of its own error.
func TestGuestFailuresUncaughtPrintedStackDoesNotNameTheFailure(t *testing.T) {
	run := failuresFinish(t, "try { d.tap(\"x\") } catch (e) { console.log(String(e) + \"\\n\" + e.stack) }\nthrow new Error(\"my own bug\")",
		newDevice(map[string]guestReply{"tap-label": missReply()}))
	if run.status == 0 || run.adopted || run.firstFailure() != nil {
		t.Fatalf("status %d adopted %v first %v", run.status, run.adopted, run.firstFailure())
	}
}

// Review r3: text in stdout, in an error message or in a stack is the script's, whatever it looks like.
func TestGuestFailuresUncaughtPrintedAndThrownTextNeverNamesACall(t *testing.T) {
	forged := `FrostlineError: fake\n    at failure-1 (frostline)`
	for _, tc := range []struct{ name, ending string }{
		{"own error with a forged FrostlineError in its message", `throw new Error("boom\n` + forged + `")`},
		{"printed FrostlineError, then a thrown string", `console.log(String(e) + "\n" + e.stack); throw "not-an-error"`},
		{"printed FrostlineError, then null", `console.log(String(e) + "\n" + e.stack); throw null`},
		{"printed FrostlineError, then a custom error", `console.log(String(e) + "\n" + e.stack); class Problem extends Error { constructor() { super("failed"); this.name = "MyProblem" } } throw new Problem()`},
		{"an error that sets the properties of a FrostlineError", `const f = new Error("x"); f.name = "FrostlineError"; f.failure_id = 1; f.code = "not-found"; throw f`},
		{"a subclass built with a forged reply", `class Fake extends FrostlineError {} throw new Fake("tap", {ok: false, error: "not-found", message: "x", failure_id: 1})`},
		{"an object with the prototype of FrostlineError", `throw Object.assign(Object.create(FrostlineError.prototype), {failure_id: 1, code: 'not-found'})`},
		{"a plain object that looks like one", `throw {name: "FrostlineError", failure_id: 1, kind: "frostline"}`},
	} {
		t.Run(tc.name, func(t *testing.T) {
			run := failuresFinish(t, "let e; try { d.tap(\"x\") } catch (caught) { e = caught }\n"+tc.ending, newDevice(map[string]guestReply{"tap-label": missReply()}))
			if run.status == 0 || run.adopted || run.firstFailure() != nil {
				t.Fatalf("status %d adopted %v first %v\n%s", run.status, run.adopted, run.firstFailure(), run.out)
			}
			if uncaught := run.broker.Uncaught(); uncaught == nil || uncaught["kind"] != "other" {
				t.Fatalf("uncaught %v", uncaught)
			}
		})
	}
}

func TestGuestFailuresReportThenNormalEndFailsNothing(t *testing.T) {
	run := failuresRun(t, "try { d.tap(\"x\") } catch (e) {}\ncall(\"uncaught\", {failure_id: 1, kind: \"frostline\"}); return \"fine\"",
		newDevice(map[string]guestReply{"tap-label": missReply()}), nil)
	if got := failuresText(t, run); got != "fine" { // run_script adopts only when the worker failed
		t.Fatalf("got %q", got)
	}
	failuresNoFailure(t, run)
}

func TestGuestFailuresLastReportCounts(t *testing.T) {
	run := failuresFinish(t, "try { d.tap(\"x\") } catch (e) {}\ncall(\"uncaught\", {failure_id: 1, kind: \"frostline\"}); throw new Error(\"mine\")",
		newDevice(map[string]guestReply{"tap-label": missReply()}))
	if run.adopted {
		t.Fatalf("adopted an earlier report:\n%s", run.out)
	}
}

// Only the last maxKeptFailures failures are kept: an older one is script-error, never another call's failure.
func TestGuestFailuresUncaughtForgottenRecordAdoptsNothingElse(t *testing.T) {
	run := failuresFinish(t, "let first; try { d.tap(\"a\") } catch (e) { first = e }\n"+
		"for (let i = 0; i < 70; i++) { try { d.tap(\"b\") } catch (e) {} }\nthrow first", newDevice(map[string]guestReply{"tap-label": missReply()}))
	if run.status == 0 || run.adopted || run.firstFailure() != nil {
		t.Fatalf("status %d adopted %v first %v", run.status, run.adopted, run.firstFailure())
	}
}

func TestGuestFailuresReportNamingACallThatNeverFailedAdoptsNothing(t *testing.T) {
	b := guestBroker(t, newDevice(nil), &BrokerOptions{RunID: "r-un"})
	ctx := context.Background()
	b.HandleValue(ctx, runjson.Object{"op": "uncaught", "args": runjson.Object{"failure_id": 99, "kind": "frostline"}})
	if b.AdoptUncaught(ctx) {
		t.Fatal("adopted a failure that never happened")
	}
}

func TestGuestFailuresMalformedReportIsRefusedAndEndsNothing(t *testing.T) {
	b := guestBroker(t, newDevice(nil), &BrokerOptions{RunID: "r-un"})
	for _, args := range []string{
		`{"failure_id": 1}`,
		`{"failure_id": "1", "kind": "frostline"}`,
		`{"failure_id": null, "kind": "frostline"}`,
		`{"failure_id": 1, "kind": "other"}`,
		`{"failure_id": 1, "kind": "frostline", "extra": 1}`,
		`null`,
	} {
		decoded, err := runjson.Decode([]byte(args))
		if err != nil {
			t.Fatal(err)
		}
		if got := b.HandleValue(context.Background(), runjson.Object{"op": "uncaught", "args": decoded}); got["error"] != "usage" {
			t.Errorf("report %s answered %v", args, got)
		}
	}
	if b.Uncaught() != nil || b.Outcome().FirstFailed != nil {
		t.Fatalf("uncaught %v first %v", b.Uncaught(), b.Outcome().FirstFailed)
	}
}

func TestGuestFailuresReportAfterTheRunStoppedIsTakenAndNotCharged(t *testing.T) {
	b := guestBroker(t, newDevice(nil), &BrokerOptions{RunID: "r-un", MaxCalls: 1})
	ctx := context.Background()
	look := runjson.Object{"op": "device", "args": runjson.Object{"path": "look", "options": runjson.Object{}}}
	b.HandleValue(ctx, look)
	b.HandleValue(ctx, copyJSON(look)) // the call limit
	calls := b.Outcome().Calls
	if got := b.HandleValue(ctx, runjson.Object{"op": "uncaught", "args": runjson.Object{"failure_id": nil, "kind": "other"}}); got["ok"] != true {
		t.Fatalf("the report answered %v", got)
	}
	if b.Outcome().Calls != calls || !jsonEqual(t, b.Uncaught(), runjson.Object{"failure_id": nil, "kind": "other"}) {
		t.Fatalf("calls %d (was %d), uncaught %v", b.Outcome().Calls, calls, b.Uncaught())
	}
}

func TestGuestFailuresUncaughtRealMultilineErrorIsTheFailure(t *testing.T) {
	message := "first line\nRuntimeError: detail from the device\n    at failure-9 (device)"
	run := failuresFinish(t, `d.tap("x")`, newDevice(map[string]guestReply{"tap-label": failuresMiss(runjson.Object{"message": message})}))
	if !run.adopted || failuresFirstID(t, run) != 1 || run.firstFailure()["message"] != message {
		t.Fatalf("adopted %v first %v", run.adopted, run.firstFailure())
	}
}

func TestGuestFailuresUncaughtNamesItsOwnCallWhateverWasPrinted(t *testing.T) {
	run := failuresFinish(t, "try { d.tap(\"a\") } catch (e) { console.log(e.stack) }\nconsole.log(\"    at failure-1 (forged)\")\nd.tap(\"b\")",
		newDevice(map[string]guestReply{"tap-label": missReply()}))
	if !run.adopted || failuresFirstID(t, run) != 2 {
		t.Fatalf("adopted %v first %v", run.adopted, run.firstFailure())
	}
}

func TestGuestFailuresReturnedValueIsPrinted(t *testing.T) {
	run := failuresRun(t, "return {a: 1}", newDevice(nil), nil)
	if got := failuresText(t, run); got != `{"a":1}` {
		t.Fatalf("got %q", got)
	}
}

// --- UncaughtInTheWorker: the run's result (Run's finish over the guest's end), not the QuickJS worker itself (review r3).

func failuresOutcome(t *testing.T, script, message string) (ok bool, kind, verb any) {
	t.Helper()
	miss := missReply()
	if message != "" {
		miss["message"] = message
	}
	device := newDevice(map[string]guestReply{"tap-label": miss, "look": runjson.Object{"ok": true, "cmd": "look", "rows": []any{}}})
	result := failuresRun(t, script, device, nil).result(t, nil)
	failed, _ := result["failed_call"].(runjson.Object)
	return result["ok"] == true, result["error"], failed["verb"]
}

func TestGuestFailuresInTheRunResultRealUncaughtErrorIsTheRunsFailure(t *testing.T) {
	for _, message := range []string{"", "first\nRuntimeError: detail\n    at failure-9 (x)"} {
		if ok, kind, verb := failuresOutcome(t, `d.tap("x")`, message); ok || kind != "not-found" || verb != "tap" {
			t.Errorf("message %q: ok %v error %v verb %v", message, ok, kind, verb)
		}
	}
}

func TestGuestFailuresInTheRunResultReviewersReprosAreScriptErrors(t *testing.T) {
	caught := "try { d.tap(\"x\") } catch (e) { console.log(String(e) + \"\\n\" + e.stack) }\n"
	for name, script := range map[string]string{
		"forged error message":         "try { d.tap(\"x\") } catch (e) {}\nthrow new Error(\"boom\\nFrostlineError: fake\\n    at failure-1 (frostline)\")",
		"printed error, thrown string": caught + `throw "not-an-error"`,
		"printed error, thrown null":   caught + "throw null",
		"printed error, custom error":  caught + `class P extends Error { constructor() { super("f"); this.name = "MyProblem" } } throw new P()`,
	} {
		if ok, kind, verb := failuresOutcome(t, script, ""); ok || kind != "script-error" || verb != nil {
			t.Errorf("%s: ok %v error %v verb %v", name, ok, kind, verb)
		}
	}
}

// --- Examples: the example scripts run as written.

func TestGuestFailuresExampleTryThenBranch(t *testing.T) {
	script, err := os.ReadFile(filepath.Join("..", "..", "..", "stack", "tools", "examples", "run", "try-then-branch.js"))
	if err != nil {
		t.Fatal(err)
	}
	for want, tap := range map[string]runjson.Object{"tapped": {"ok": true, "cmd": "tap-label"}, "not on this screen": missReply()} {
		run := failuresRun(t, string(script), newDevice(map[string]guestReply{"tap-label": tap}), nil)
		if got := failuresText(t, run); got != want {
			t.Errorf("got %q, want %q", got, want)
		}
		failuresNoFailure(t, run)
	}
}

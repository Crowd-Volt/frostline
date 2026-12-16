//go:build linux

package run

import (
	"context"
	"slices"
	"strings"
	"sync"
	"testing"

	"frostline/codemode/runjson"
)

// d.when(event, handler): events are checked after each call on the run's device returns, through the real prelude and broker
// (stack/tools/tests/test_codemode_events.py, ported). The guest is node running the real prelude against a real Broker
// (guest_bridge_linux_test.go).

// eventsNode is a visible label node; more replaces its fields.
func eventsNode(i int, label string, more runjson.Object) runjson.Object {
	n := runjson.Object{"i": i, "p": -1, "cls": "UILabel", "label": label, "vis": true, "c": []any{100, i*15 + 25}}
	for k, v := range more {
		n[k] = v
	}
	return n
}

// eventsTree is a raw ui tree of these nodes.
func eventsTree(nodes ...runjson.Object) runjson.Object {
	list := make([]any, len(nodes))
	for i, n := range nodes {
		list[i] = n
	}
	return runjson.Object{"ok": true, "nodes": list, "truncated": false}
}

// eventsAlert is a screen with an alert that asks for access and offers Allow.
func eventsAlert() runjson.Object {
	return eventsTree(eventsNode(1, "Allow access?", runjson.Object{"cls": "UIAlertController"}),
		eventsNode(2, "Allow", runjson.Object{"p": 1, "button": true}))
}

// eventsPlain is a screen with no alert.
func eventsPlain() runjson.Object { return eventsTree(eventsNode(1, "Home", nil)) }

// eventsChanged is an action's reply that changed the screen.
func eventsChanged() runjson.Object {
	return runjson.Object{"ok": true, "effect": runjson.Object{"screen_changed": true}}
}

// queueDevice is a fake CLI: each verb answers from its queue, else a default; every argv past --json --device NAME is kept. A
// raw tree read is the verb "look --raw".
type queueDevice struct {
	queues   map[string][]runjson.Object
	defaults map[string]runjson.Object // a verb's answer once its queue is empty; replaces the events defaults
	argvs    [][]string
	mu       sync.Mutex
}

func newQueueDevice(queues map[string][]runjson.Object) *queueDevice {
	return &queueDevice{queues: queues}
}

func queueVerb(rest []string) string {
	if len(rest) >= 2 && rest[0] == "look" && rest[1] == "--raw" {
		return "look --raw"
	}
	if len(rest) == 0 {
		return ""
	}
	return rest[0]
}

func (d *queueDevice) Call(_ context.Context, argv []string, _ CallOptions) jsonValue {
	verb, rest := verbOf(argv)
	rest = append([]string{verb}, rest...)
	d.mu.Lock()
	defer d.mu.Unlock()
	d.argvs = append(d.argvs, rest)
	verb = queueVerb(rest)
	if queue := d.queues[verb]; len(queue) > 0 {
		d.queues[verb] = queue[1:]
		return copyJSON(queue[0])
	}
	if reply, ok := d.defaults[verb]; ok {
		return copyJSON(reply)
	}
	switch verb {
	case "look --raw":
		return eventsPlain()
	case "look":
		return runjson.Object{"ok": true, "rows": []any{runjson.Object{"ref": "e2~s9", "label": "Allow", "c": []any{100, 55}}}}
	case "logs":
		return runjson.Object{"ok": true, "cursor": "1:2:3", "lines": []any{}, "truncated": false}
	case "status":
		return runjson.Object{"ok": true, "state": "ready", "app_alive": true}
	}
	return runjson.Object{"ok": true, "effect": runjson.Object{"screen_changed": false}}
}

// calls is every argv the device was given, from the verb on.
func (d *queueDevice) calls() [][]string {
	d.mu.Lock()
	defer d.mu.Unlock()
	return slices.Clone(d.argvs)
}

// verbs is every verb the device was asked for, in order.
func (d *queueDevice) verbs() []string {
	var out []string
	for _, argv := range d.calls() {
		out = append(out, queueVerb(argv))
	}
	return out
}

func (d *queueDevice) count(verb string) int {
	n := 0
	for _, v := range d.verbs() {
		if v == verb {
			n++
		}
	}
	return n
}

func eventsVerbs(t *testing.T, device *queueDevice, want ...string) {
	t.Helper()
	if got := device.verbs(); !slices.Equal(got, want) {
		t.Fatalf("the device was asked for %q, want %q", got, want)
	}
}

// eventsWant runs script and checks its returned value.
func eventsWant(t *testing.T, script string, device *queueDevice, want jsonValue) {
	t.Helper()
	run := runGuest(t, script, device, nil)
	if got := run.value(t); !jsonEqual(t, got, want) {
		t.Fatalf("the script returned %s, want %s\n%s", runjson.Encode(got), runjson.Encode(want), run.out)
	}
}

// eventsSays runs script and checks the last line it printed (a returned string prints bare).
func eventsSays(t *testing.T, script string, device *queueDevice, want string) {
	t.Helper()
	text := failuresText(t, runGuest(t, script, device, nil))
	if at := strings.LastIndexByte(text, '\n'); at >= 0 {
		text = text[at+1:]
	}
	if text != want {
		t.Fatalf("the script printed %q last, want %q", text, want)
	}
}

// --- Events

func TestGuestEventsNoHandlerReadsNothingMore(t *testing.T) {
	device := newQueueDevice(map[string][]runjson.Object{"tap": {eventsChanged()}})
	if run := runGuest(t, `d.tap("Next"); d.tap("Next")`, device, nil); run.status != 0 {
		t.Fatalf("the guest exited %d:\n%s", run.status, run.out)
	}
	eventsVerbs(t, device, "tap", "tap")
}

func TestGuestEventsAnAlertFiresOnceAndItsHandlerTapsAButton(t *testing.T) {
	device := newQueueDevice(map[string][]runjson.Object{
		"tap":        {eventsChanged(), eventsChanged(), eventsChanged()},
		"look --raw": {eventsPlain(), eventsAlert(), eventsAlert(), eventsPlain()},
	})
	eventsWant(t, `const seen = []; const sub = d.when("alert", e => { seen.push([e.call, e.alert.title]); e.tap("Allow"); });`+
		` d.tap("Ask"); d.tap("Ask"); return {seen, fired: sub.fired}`, device,
		runjson.Object{"seen": []any{[]any{"tap", "Allow access?"}}, "fired": 1})
	// on (no alert yet), Ask (alert: handler taps Allow, which raises no event), Ask again (the same alert: not again)
	eventsVerbs(t, device, "look --raw", "tap", "look --raw", "look", "tap", "tap", "look --raw")
	if argv := device.calls()[4]; argv[len(argv)-1] != "@e2~s9" {
		t.Fatalf("the handler tapped %q", argv)
	}
}

// a UIKit alert button holds a label view with the same text and center: one action, so e.tap finds it
func TestGuestEventsAUIKitAlertListsEachButtonOnce(t *testing.T) {
	device := newQueueDevice(map[string][]runjson.Object{
		"look":       {{"ok": true, "rows": []any{runjson.Object{"ref": "e2~s9", "label": "Allow", "c": []any{275, 497}}}}},
		"look --raw": {alertsUIKit()},
	})
	eventsWant(t, `let labels; d.when("alert", e => { labels = e.alert.actions.map(a => a.label); e.tap("Allow"); }); return labels`,
		device, []any{"Allow", "Don't Allow"})
	if verbs := device.verbs(); len(verbs) == 0 || verbs[len(verbs)-1] != "tap" {
		t.Fatalf("the last verb was not a tap: %q", verbs)
	}
}

func TestGuestEventsAnAlertAlreadyUpFiresAtOnce(t *testing.T) {
	device := newQueueDevice(map[string][]runjson.Object{"look --raw": {eventsAlert()}})
	eventsWant(t, `let n = 0; d.when("alert", () => { n++; }); return n`, device, 1)
}

func TestGuestEventsAFailedWaitIsTriedOnceMoreAfterAnAlertHandlerActed(t *testing.T) {
	missing := runjson.Object{"ok": false, "error": "not-found", "message": "Done is not on screen"}
	device := newQueueDevice(map[string][]runjson.Object{
		"wait":       {missing, {"ok": true}},
		"look --raw": {eventsPlain(), eventsAlert()},
	})
	eventsSays(t, `d.when("alert", e => e.tap("Allow")); d.wait("Done"); return "waited"`, device, "waited")
	eventsVerbs(t, device, "look --raw", "wait", "wait", "look --raw", "look", "tap", "wait", "wait")
}

func TestGuestEventsAFailedTapIsNeverTriedAgain(t *testing.T) {
	missing := runjson.Object{"ok": false, "error": "not-found", "message": "Save is not on screen"}
	device := newQueueDevice(map[string][]runjson.Object{
		"tap":        {missing},
		"look --raw": {eventsPlain(), eventsAlert()},
	})
	eventsWant(t, `d.when("alert", e => e.tap("Allow")); try { d.tap("Save"); } catch (e) { return [e.code, e.events]; }`,
		device, []any{"not-found", []any{"alert"}})
	if n := device.count("tap"); n != 2 { // Save, then the handler's Allow; Save is not sent again
		t.Fatalf("tap asked %d times, want 2", n)
	}
}

func TestGuestEventsScreenFiresOnlyWhenACallSaysTheScreenChanged(t *testing.T) {
	device := newQueueDevice(map[string][]runjson.Object{
		"tap": {eventsChanged(), {"ok": true, "effect": runjson.Object{"screen_changed": false}}},
	})
	eventsWant(t, `const calls = []; d.when("screen", e => calls.push(e.call)); d.tap("A"); d.tap("B"); return calls`, device, []any{"tap"})
	eventsVerbs(t, device, "tap", "tap") // screen costs no read
}

func TestGuestEventsAnUnsettledActionsChangeComesWithTheNextReply(t *testing.T) {
	later := runjson.Object{"ok": true, "rows": []any{}, "previous_input": runjson.Object{"effect": runjson.Object{"screen_changed": true}}}
	device := newQueueDevice(map[string][]runjson.Object{
		"tap":  {{"ok": true, "settled": false}},
		"look": {later},
	})
	eventsWant(t, `const calls = []; d.when("screen", e => calls.push(e.call)); d.tap("A"); d.look(); return calls`, device, []any{"look"})
}

func TestGuestEventsAHandlersOwnCallsRaiseNoEvents(t *testing.T) {
	device := newQueueDevice(map[string][]runjson.Object{"tap": {eventsChanged(), eventsChanged(), eventsChanged()}})
	eventsWant(t, `let n = 0; d.when("screen", () => { n++; d.tap("Back"); }); d.tap("Go"); return n`, device, 1)
}

func TestGuestEventsACrashFiresOnceWithTheCallThatSawIt(t *testing.T) {
	dead := runjson.Object{"ok": true, "state": "ready", "app_alive": false}
	device := newQueueDevice(map[string][]runjson.Object{
		"tap":    {eventsChanged(), eventsChanged()},
		"status": {{"ok": true, "app_alive": true}, dead, dead},
	})
	eventsWant(t, `const seen = []; d.when("crash", e => seen.push([e.call, e.app_alive])); d.tap("Crash"); d.tap("Again"); return seen`,
		device, []any{[]any{"tap", false}})
	eventsVerbs(t, device, "status", "tap", "status", "tap")
}

func TestGuestEventsLogLinesFireFromACursorOfTheirOwn(t *testing.T) {
	logs := func(cursor string, lines ...any) runjson.Object {
		if lines == nil {
			lines = []any{}
		}
		return runjson.Object{"ok": true, "cursor": cursor, "lines": lines, "truncated": false}
	}
	device := newQueueDevice(map[string][]runjson.Object{
		"logs": {logs("0:0:1", "old"), logs("0:0:3", "boom", "boom 2"), logs("0:0:4", "mine"), logs("0:0:4")},
	})
	eventsWant(t, `const lines = []; d.when("log", e => lines.push(e.line), {source: "native", grep: "boom"});`+
		` d.tap("Go"); const own = d.logs({source: "native", sinceLast: true}); return [lines, own.lines]`,
		device, []any{[]any{"boom", "boom 2"}, []any{"mine"}})
	var windows []string
	for _, argv := range device.calls() {
		if argv[0] != "logs" {
			continue
		}
		for _, arg := range argv {
			if strings.HasPrefix(arg, "--broker-window=") {
				windows = append(windows, arg)
			}
		}
	}
	// the handler's priming read and its read after the tap; then the script's own sinceLast starts from nothing
	want := []string{"--broker-window=", "--broker-window=0:0:1", "--broker-window=", "--broker-window=0:0:3"}
	if !slices.Equal(windows, want) {
		t.Fatalf("windows %q, want %q", windows, want)
	}
}

func TestGuestEventsOnceAndOff(t *testing.T) {
	device := newQueueDevice(map[string][]runjson.Object{"tap": {eventsChanged(), eventsChanged(), eventsChanged()}})
	eventsWant(t, `let a = 0, b = 0; d.when("screen", () => a++, {once: true}); const sub = d.when("screen", () => b++);`+
		` d.tap("1"); sub.off(); d.tap("2"); return [a, b, sub.fired]`, device, []any{1, 1, 1})
}

func TestGuestEventsRefusalsNameTheFix(t *testing.T) {
	for _, c := range []struct{ script, words string }{
		{`d.when("buyer")`, `another device is d.on("buyer")`},
		{`d.when("alret", () => {})`, `did you mean "alert"?`},
		{`d.when("alert")`, "takes a handler function second"},
		{`d.when("alert", () => {}, {grep: "x"})`, `refused grep for "alert"`},
		{`d.on("b").when("alert", () => {})`, "runs on the run's own device"},
	} {
		t.Run(c.script, func(t *testing.T) {
			run := runGuest(t, `try { `+c.script+`; return "ran"; } catch (e) { return [e.name, e.message]; }`, newQueueDevice(nil), nil)
			got, _ := run.value(t).([]any)
			if len(got) != 2 || got[0] != "TypeError" {
				t.Fatalf("got %v\n%s", got, run.out)
			}
			if message, _ := got[1].(string); !strings.Contains(message, c.words) {
				t.Fatalf("message %q does not say %q", message, c.words)
			}
		})
	}
}

// --- ReviewFindings: REVIEW-2228, each finding as a test that failed before its fix.

func TestGuestEventsAStatusThatCannotSayIsNoCrash(t *testing.T) {
	unknown := runjson.Object{"ok": true, "state": "ready"} // no app_alive: before the first frame
	device := newQueueDevice(map[string][]runjson.Object{"status": {unknown, unknown}, "tap": {eventsChanged()}})
	eventsWant(t, `let n = 0; d.when("crash", () => n++); d.tap("A"); return n`, device, 0)
}

func TestGuestEventsARelaunchRearmsCrash(t *testing.T) {
	dead, alive := runjson.Object{"ok": true, "app_alive": false}, runjson.Object{"ok": true, "app_alive": true}
	device := newQueueDevice(map[string][]runjson.Object{"status": {alive, dead, alive, dead}, "tap": {eventsChanged(), eventsChanged()}})
	// the second crash, after the relaunch, is reported too
	eventsWant(t, `const c = []; d.when("crash", e => c.push(e.call)); d.tap("Crash"); d.relaunch(); d.tap("Crash"); return c`,
		device, []any{"tap", "tap"})
}

func TestGuestEventsAFailedEventReadNeverFailsTheCall(t *testing.T) {
	device := newQueueDevice(map[string][]runjson.Object{
		"tap":        {eventsChanged()},
		"look --raw": {eventsPlain(), {"ok": false, "error": "not-found", "message": "no tree"}},
	})
	eventsWant(t, `d.when("alert", () => {}); const r = d.tap("Go"); return [r.ok, r.event_failures.map(f => f.event)]`,
		device, []any{true, []any{"alert"}})
	if n := device.count("tap"); n != 1 {
		t.Fatalf("tap asked %d times, want 1", n)
	}
}

func TestGuestEventsAFailedCallsOwnErrorSurvivesAFailedEventRead(t *testing.T) {
	device := newQueueDevice(map[string][]runjson.Object{
		"expect": {{"ok": false, "error": "expectation", "message": "Done is not visible"}},
		"logs": {
			{"ok": true, "cursor": "0:0:1", "lines": []any{}, "truncated": false},
			{"ok": false, "error": "not-found", "message": "no logs"},
		},
	})
	eventsWant(t, `d.when("log", () => {}); try { d.expect({visible: "Done"}); } catch (e) { return [e.code, e.event_failures.map(f => f.event)]; }`,
		device, []any{"expectation", []any{"log"}})
}

func TestGuestEventsAWhenInsideAHandlerKeepsItsCallsQuiet(t *testing.T) {
	device := newQueueDevice(map[string][]runjson.Object{"tap": {eventsChanged(), eventsChanged(), eventsChanged()}})
	eventsWant(t, `let n = 0; d.when("screen", () => { n++; d.when("log", () => {}); d.tap("Back"); }); d.tap("Go"); return n`, device, 1)
}

func TestGuestEventsANewAlertHandlerDoesNotRefireTheOthers(t *testing.T) {
	device := newQueueDevice(map[string][]runjson.Object{"look --raw": {eventsAlert(), eventsAlert()}})
	eventsWant(t, `let a = 0, b = 0; d.when("alert", () => a++); d.when("alert", () => b++); return [a, b]`, device, []any{1, 1})
}

// the alert came up during a call that read nothing; a handler added then must not hide it from the first one
func TestGuestEventsANewHandlersFirstReadStillReachesTheOthers(t *testing.T) {
	device := newQueueDevice(map[string][]runjson.Object{"look --raw": {eventsPlain(), eventsAlert()}})
	eventsWant(t, `let a = 0, b = 0; d.when("alert", () => a++); d.wait({ms: 10}); d.when("alert", () => b++); return [a, b]`,
		device, []any{1, 1})
}

func TestGuestEventsAnExpectForChangeIsNotRetried(t *testing.T) {
	device := newQueueDevice(map[string][]runjson.Object{
		"expect":     {{"ok": false, "error": "expectation", "message": "nothing changed"}, {"ok": true}},
		"look --raw": {eventsPlain(), eventsAlert()},
	})
	eventsWant(t, `d.when("alert", e => e.tap("Allow")); try { d.expect({change: true}); return ["passed"]; } catch (e) { return [e.code]; }`,
		device, []any{"expectation"})
	if n := device.count("expect"); n != 1 {
		t.Fatalf("expect asked %d times, want 1", n)
	}
}

// --- Examples: the shipped event examples (stack/tools/examples/run).

func TestGuestEventsExampleAllowPrompts(t *testing.T) {
	missing := runjson.Object{"ok": false, "error": "not-found", "message": "Location shared is not on screen"}
	device := newQueueDevice(map[string][]runjson.Object{
		"wait":       {missing, {"ok": true}},
		"look --raw": {eventsPlain(), eventsAlert()},
	})
	eventsSays(t, usabilityExample(t, "allow-prompts.js"), device, "shared")
	if n := device.count("tap"); n != 2 {
		t.Fatalf("tap asked %d times, want 2", n)
	}
}

func TestGuestEventsExampleReportACrash(t *testing.T) {
	device := newQueueDevice(map[string][]runjson.Object{
		"tap":    {eventsChanged(), eventsChanged()},
		"status": {{"ok": true, "app_alive": true}, {"ok": true, "app_alive": true}, {"ok": true, "app_alive": false}},
	})
	eventsWant(t, usabilityExample(t, "report-a-crash.js"), device, []any{runjson.Object{"after": "tap", "code": nil}})
	eventsVerbs(t, device, "status", "tap", "status", "tap", "status") // stops after Save
}

func TestGuestEventsExamplePinchRotateSwipe(t *testing.T) {
	device := newQueueDevice(nil)
	eventsSays(t, usabilityExample(t, "pinch-rotate-swipe.js"), device, "done")
	var heads [][]string
	for _, argv := range device.calls() {
		heads = append(heads, argv[:min(2, len(argv))])
	}
	want := [][]string{{"gesture", "pinch"}, {"gesture", "rotate"}, {"swipe", "200.0"}, {"gesture", "multitouch"}}
	if !slices.EqualFunc(heads, want, slices.Equal) {
		t.Fatalf("calls %q, want %q", heads, want)
	}
}

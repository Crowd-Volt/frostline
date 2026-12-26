//go:build linux

package run

import (
	"context"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/codemode"
	"frostline/codemode/runjson"
	"frostline/codemode/typecheck"
)

// test_run_js_reducers.py's JavaScriptReducers and JavaScriptHelpers: scripts run in a real contained goru worker
// (FROSTLINE_TEST_GORU names a built frostline-goru with its .sha256 pin) against the Go broker and a fake device, so the
// prelude's reducers, the broker's argv and the run's reply are checked together.

// tyGoru is the worker under test, or a skip.
func tyGoru(t *testing.T) string {
	t.Helper()
	goru := os.Getenv("FROSTLINE_TEST_GORU")
	if goru == "" {
		t.Skip("requires a built frostline-goru worker (FROSTLINE_TEST_GORU)")
	}
	return goru
}

// tyNode is an accessibility row: a visible UILabel at (100, i*15+25), with fields over it (key, value, ...).
func tyNode(i int, label string, fields ...any) runjson.Object {
	row := runjson.Object{"i": i, "p": -1, "cls": "UILabel", "label": label, "vis": true, "c": []any{100, i*15 + 25}}
	for k := 0; k+1 < len(fields); k += 2 {
		row[fmt.Sprint(fields[k])] = fields[k+1]
	}
	return row
}

// tyTree is a look --raw reply of nodes, with extra fields (key, value, ...).
func tyTree(nodes []runjson.Object, extra ...any) runjson.Object {
	list := make([]any, len(nodes))
	for i, n := range nodes {
		list[i] = n
	}
	tree := runjson.Object{"ok": true, "nodes": list, "truncated": false}
	for k := 0; k+1 < len(extra); k += 2 {
		tree[fmt.Sprint(extra[k])] = extra[k+1]
	}
	return tree
}

// tyWith is row with fields (key, value, ...) over it.
func tyWith(row runjson.Object, fields ...any) runjson.Object {
	out, _ := runjson.Obj(runjson.Clone(row))
	for k := 0; k+1 < len(fields); k += 2 {
		out[fmt.Sprint(fields[k])] = fields[k+1]
	}
	return out
}

// tyCommand is the CLI command of a device call: its first word, or two where the second names the operation.
func tyCommand(argv []string) string {
	if len(argv) >= 2 && (argv[0] == "look" && argv[1] == "--raw" || slices.Contains([]string{"device", "net", "wait"}, argv[0])) {
		return argv[0] + " " + argv[1]
	}
	return argv[0]
}

func tyCommands(events [][]string) []string {
	out := make([]string, len(events))
	for i, e := range events {
		out[i] = tyCommand(e)
	}
	return out
}

// tyDevice is phone-a: it answers each device call (its argv after --json --device phone-a) and keeps them.
type tyDevice struct {
	t      *testing.T
	answer func(argv []string, seen [][]string) runjson.Object
	events [][]string
	mu     sync.Mutex
}

func (d *tyDevice) front(_ context.Context, argv, _ []string, _ []byte, stdout io.Writer) int {
	if len(argv) >= 2 && argv[0] == "_dispatch" && argv[1] == "--" {
		argv = argv[2:]
	}
	if len(argv) < 4 || !slices.Equal(argv[:3], []string{"--json", "--device", "phone-a"}) {
		d.t.Errorf("a call not for phone-a: %q", argv)
		return 2
	}
	d.mu.Lock()
	d.events = append(d.events, slices.Clone(argv[3:]))
	seen := slices.Clone(d.events)
	d.mu.Unlock()
	_, _ = stdout.Write(append(runjson.Encode(d.answer(argv[3:], seen)), '\n'))
	return 0
}

func (d *tyDevice) seen() [][]string {
	d.mu.Lock()
	defer d.mu.Unlock()
	return slices.Clone(d.events)
}

// tyRun runs script on phone-a in a fresh contained worker and answers the run's reply and the device calls it made. mutate,
// when given, rewrites the prelude the worker boots with (a planted regression); the run is then driven step by step as Run
// drives it. started counts the workers taken.
func tyRun(t *testing.T, script, lang string, answer func([]string, [][]string) runjson.Object, mutate func(string) string, started *int) (runjson.Object, [][]string) {
	t.Helper()
	goru := tyGoru(t)
	device := &tyDevice{t: t, answer: answer}
	state := t.TempDir()
	exec := &Exec{Front: device.front}
	req := &Request{Script: script, Lang: lang, Device: "phone-a", Timeout: 60, OutTokens: DefaultOutTokens}
	take := func(_ context.Context, prelude string) (*Worker, error) {
		if started != nil {
			*started++
		}
		return Start(goru, prelude)
	}
	if mutate == nil {
		env := &Env{State: state, Policy: filepath.Join(state, "policy"), Exec: exec, DevicesUp: func() int { return 1 }, Take: take,
			Checked: NewChecked(func(context.Context, *typecheck.Request) ([]byte, error) { return []byte(`{"reply": {}}`), nil })}
		return Run(context.Background(), env, req), device.seen()
	}
	ctx := context.Background()
	broker, err := NewBroker(&BrokerOptions{Caller: exec, RunID: "r-mutant", Device: "phone-a", Timeout: req.Timeout})
	if err != nil {
		t.Fatal(err)
	}
	began := time.Now()
	deadline := began.Add(time.Duration(req.Timeout) * time.Second)
	exec.Start(deadline, "r-mutant")
	broker.opts.Deadline = deadline
	runCtx, cancel := context.WithDeadline(ctx, deadline)
	defer cancel()
	surface, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	worker, err := take(runCtx, mutate(surface.Prelude()))
	if err != nil {
		t.Fatal(err)
	}
	defer worker.Kill()
	if err = worker.Contained(runCtx); err != nil {
		t.Fatal(err)
	}
	boot := &Boot{Script: codemode.GuestBody(script), OriginMS: began.UnixMilli(), Lang: lang,
		WallMS: int(time.Until(deadline).Milliseconds()), Output: DefaultOutTokens}
	pumped := make(chan Pumped, 1)
	go func() { pumped <- Pump(runCtx, worker, boot, broker) }()
	timedOut := Wait(runCtx, worker)
	ended := <-pumped
	broker.Teardown(ctx)
	status, stdout, truncated, stderr := worker.Result()
	result := finish(ctx, &Env{State: state}, broker, &finished{runID: "r-mutant", req: req, started: began, status: status, stdout: stdout,
		truncated: truncated, stderr: stderr, timedOut: timedOut, ended: ended, outCap: DefaultOutTokens, maxCalls: MaxCalls})
	return result, device.seen()
}

// tyValue is the script's printed JSON value, checking that the run went well and made one call per device call.
func tyValue(t *testing.T, result runjson.Object, events [][]string) jsonValue {
	t.Helper()
	tyCalls(t, result, events)
	if result["ok"] != true || result["truncated"] != false {
		t.Fatalf("the run failed: %s", runjson.Encode(result))
	}
	value, err := runjson.Decode([]byte(runjson.Text(result["stdout"])))
	if err != nil {
		t.Fatalf("stdout %q: %v", result["stdout"], err)
	}
	return value
}

func tyCalls(t *testing.T, result runjson.Object, events [][]string) {
	t.Helper()
	if calls, _ := runjson.Int(result["calls"]); int(calls) != len(events) {
		t.Fatalf("the run counts %v calls for %d device calls: %s", result["calls"], len(events), runjson.Encode(result))
	}
}

// tySame says got is the JSON value want (compared as encoded, keys sorted).
func tySame(t *testing.T, got jsonValue, want string) {
	t.Helper()
	expected, err := runjson.Decode([]byte(want))
	if err != nil {
		t.Fatalf("want %s: %v", want, err)
	}
	if g, w := string(runjson.Encode(got)), string(runjson.Encode(expected)); g != w {
		t.Fatalf("got  %s\nwant %s", g, w)
	}
}

// tyHelper answers a helper script's device calls: look --raw from frames in turn (then an empty tree), look from button rows
// in turn, logs from logs[source], and the diagnostic verbs' fixed replies.
func tyHelper(frames []runjson.Object, buttons [][]any, logs map[string]runjson.Object) func([]string, [][]string) runjson.Object {
	looks, rows := 0, 0
	return func(argv []string, _ [][]string) runjson.Object {
		switch {
		case len(argv) >= 2 && argv[0] == "look" && argv[1] == "--raw":
			looks++
			if looks <= len(frames) {
				return frames[looks-1]
			}
			return tyTree(nil)
		case argv[0] == "look":
			rows++
			if rows <= len(buttons) {
				return runjson.Object{"ok": true, "rows": buttons[rows-1]}
			}
			return runjson.Object{"ok": true, "rows": []any{}}
		case argv[0] == "logs":
			reply := runjson.Object{"ok": true, "cursor": "1:2:3", "lines": []any{}, "truncated": false}
			for k, v := range logs[strings.TrimPrefix(argv[1], "--")] {
				reply[k] = v
			}
			return reply
		case len(argv) >= 2 && argv[0] == "device" && argv[1] == "open-url":
			return runjson.Object{"ok": true, "delivered": true}
		case argv[0] == "net":
			return runjson.Object{"ok": true, "http_status": 204}
		case argv[0] == "autopsy":
			return runjson.Object{"ok": true, "redacted": true, "truncated": false, "verdict": runjson.Object{"kind": "crash"}}
		}
		return runjson.Object{"ok": true}
	}
}

// tyExecute runs a helper script in JavaScript and answers its printed value and the device calls.
func tyExecute(t *testing.T, script string, frames []runjson.Object, buttons [][]any) (jsonValue, [][]string) {
	t.Helper()
	result, events := tyRun(t, script, "js", tyHelper(frames, buttons, nil), nil, nil)
	return tyValue(t, result, events), events
}

func tyVerbs(t *testing.T, events [][]string, verbs ...string) {
	t.Helper()
	if got := tyCommands(events); !slices.Equal(got, verbs) {
		t.Fatalf("device calls %q, want %q (%q)", got, verbs, events)
	}
}

func TestReducersThreeReplaysMatchTheirCallsAndObservations(t *testing.T) {
	tyGoru(t)
	examples := filepath.Join("..", "..", "..", "stack", "tools", "examples", "run")
	delivery := []runjson.Object{tyNode(1, "Delivery today", "cls", "UIButton", "button", true), tyNode(2, "Delivery tomorrow", "cls", "UIButton", "button", true)}
	var labels []runjson.Object
	for i := range 36 {
		labels = append(labels, tyNode(i, fmt.Sprintf("Visible label %02d", i)))
	}
	title, body := "Allow Notifications?", "This app would like to send you notifications. Notifications can include alerts, sounds, and icon badges."
	buttons := []any{"Don't Allow", "Allow"}
	alert := runjson.Object{"title": title, "message": body, "buttons": buttons, "serial": 42}
	var prompt []runjson.Object
	for i, label := range []string{title, body, "Don't Allow", "Allow"} {
		prompt = append(prompt, tyNode(i, label, "cls", "FrostlineSystemAlert", "synthetic", "system-alert", "button", i >= 2))
	}
	workers := 0
	for _, c := range []struct {
		fixture  string
		commands []string
		calls    int
	}{
		{"find", []string{"look --raw"}, 1},
		{"save", []string{"look --raw", "tap", "look --raw"}, 3},
		{"notifications", []string{"look --raw", "look --raw"}, 3}, // d.wait counts as a call
	} {
		script, err := os.ReadFile(filepath.Join(examples, c.fixture+"-after.js")) // #nosec G304 -- the repository's example
		if err != nil {
			t.Fatal(err)
		}
		for repeat := 1; repeat <= 2; repeat++ {
			answer := func(argv []string, seen [][]string) runjson.Object {
				verb := tyCommand(argv)
				looks := 0
				for _, e := range seen {
					if tyCommand(e) == "look --raw" {
						looks++
					}
				}
				switch {
				case c.fixture == "notifications" && looks == 2:
					return tyTree(prompt, "system_alert", alert)
				case c.fixture == "notifications":
					return tyTree(nil)
				case c.fixture == "find":
					return tyTree(delivery)
				case verb == "tap":
					return runjson.Object{"ok": true}
				case len(seen) == 1:
					return tyTree(labels)
				}
				return tyTree(append(slices.Clone(labels[:len(labels)-1]), tyWith(labels[len(labels)-1], "label", "Saved")))
			}
			result, events := tyRun(t, string(script), "js", answer, nil, &workers)
			if result["ok"] != true || result["truncated"] != false {
				t.Fatalf("%s: %s", c.fixture, runjson.Encode(result))
			}
			if calls, _ := runjson.Int(result["calls"]); int(calls) != c.calls {
				t.Fatalf("%s: %v calls, want %d", c.fixture, result["calls"], c.calls)
			}
			tyVerbs(t, events, c.commands...)
			switch c.fixture {
			case "save":
				delta, err := runjson.Decode([]byte(runjson.Text(result["stdout"])))
				if err != nil {
					t.Fatal(err)
				}
				d, _ := runjson.Obj(delta)
				tySame(t, d["added"], `[{"role": "text", "label": "Saved"}]`)
				tySame(t, d["removed"], `[{"role": "text", "label": "Visible label 35"}]`)
			case "find":
				if result["stdout"] != "Delivery today\n" {
					t.Fatalf("find printed %q", result["stdout"])
				}
			default:
				if result["stdout"] != "Don't Allow\n" {
					t.Fatalf("notifications printed %q", result["stdout"])
				}
			}
			size := runjson.Size(result)
			if size > DefaultOutTokens {
				t.Fatalf("%s: %d bytes", c.fixture, size)
			}
			t.Logf("measured %s repeat %d: %v calls %d bytes", c.fixture, repeat, result["calls"], size)
		}
	}
	if workers != 6 {
		t.Fatalf("%d workers for six runs", workers)
	}
}

func TestReducersAllIsBoundedReadOnlyAndSafeForArrayReducers(t *testing.T) {
	raw := []runjson.Object{
		tyNode(1, "fixture password", "cls", "UISecureTextField", "id", "password", "value", "fixture value", "placeholder", "fixture placeholder"),
		tyNode(2, "", "cls", "UIKeyboard"),
		tyNode(3, "Done", "p", 2, "button", true, "selected", true, "checked", false, "header", true),
		tyNode(4, "Hidden", "vis", false),
		tyNode(5, "Disabled", "disabled", true),
	}
	for i := 6; i < 209; i++ {
		raw = append(raw, tyNode(i, fmt.Sprintf("Label %d", i)))
	}
	result, events := tyExecute(t, `
const snap = fl.snapshot();
const all = snap.all();
const first = all[0];
const keys = all.filter(row => row.keyboard).sort((a, b) => a.c[1] - b.c[1]);
console.log(JSON.stringify({
    first, frozen: [all, first, first.c].every(Object.isFrozen), n: all.length, cap: snap.all(999).length,
    firstTwo: snap.all(2).map(row => row.label), hasHidden: all.some(row => row.label === "Hidden"),
    selectedKeys: keys.reduce((count, row) => count + Number(row.selected && row.heading && row.checked === false), 0)
}));
`, []runjson.Object{tyTree(raw)}, nil)
	tyVerbs(t, events, "look --raw")
	tySame(t, result, `{"first": {"role": "field", "label": "<secure field>", "id": "password", "c": [100, 40], "disabled": false,
		"selected": false, "checked": null, "heading": false, "keyboard": false, "value": null, "placeholder": null},
		"frozen": true, "n": 200, "cap": 200, "firstTwo": ["<secure field>", "Done"], "hasHidden": false, "selectedKeys": 1}`)
}

func TestReducersFindCombinesExactIDFoldedTextRegexAndAllBooleanTraits(t *testing.T) {
	label := "Let’s Straße"
	traits := []any{"cls", "UISwitch", "id", "target", "selected", true, "checked", false, "p", 1}
	switched := func(i int, text string, over ...any) runjson.Object {
		return tyWith(tyNode(i, text, traits...), over...)
	}
	frame := tyTree([]runjson.Object{
		tyNode(1, "", "cls", "UIKeyboard"),
		switched(2, label),
		switched(3, label, "id", "TARGET"),
		switched(4, label, "selected", false),
		switched(5, label, "checked", true),
		switched(6, label, "p", -1),
		switched(7, label, "disabled", true),
		switched(8, label, "checked", nil),
		switched(9, strings.ToUpper(label)),
		switched(10, "Other", "text", label),
	})
	result, events := tyExecute(t, `
const snap = fl.snapshot();
const opts = {role: "switch", id: "target", text: "let's strasse", contains: "T'S STRAẞ",
              text_re: "Straße$", selected: true, checked: false, disabled: false, keyboard: true};
console.log(JSON.stringify({
    hits: snap.find(opts).map(row => row.label),
    unselected: snap.find({selected: false, disabled: true}).length,
    disabled: snap.find({disabled: true, selected: true}).length,
    checked: snap.find({checked: true, keyboard: true}).length,
    offKeyboard: snap.find({keyboard: false, checked: false}).length,
    noMixedNames: snap.find({text: "Other", contains: "strasse"}).length
}));
`, []runjson.Object{frame}, nil)
	tyVerbs(t, events, "look --raw")
	tySame(t, result, `{"hits": ["`+label+`", "Other"], "unselected": 0, "disabled": 1, "checked": 1, "offKeyboard": 1, "noMixedNames": 0}`)
}

// Options are the last argument of a swipe as they are of a tap. One that both objects have is a mistake.
func TestASwipeTakesItsOptionsBehindItsPoints(t *testing.T) {
	result, events := tyExecute(t, `const travel = {x1: 200, y1: 600, x2: 200, y2: 300};
d.swipe(travel, {ms: 120});
let said = "";
try { d.swipe({...travel, ms: 5}, {ms: 6}); } catch (error) { said = error.message.split(".")[0] + "|" + error.name; }
console.log(JSON.stringify([travel.ms ?? null, said]));`, nil, nil)
	if len(events) != 1 || !slices.Equal(events[0], []string{"swipe", "200.0", "600.0", "200.0", "300.0", "120"}) {
		t.Fatalf("device calls %q", events)
	}
	tySame(t, result, `[null, "d|TypeError"]`)
}

// d.swipe("up") was the first thing that six of fifty fresh agents typed to move a list.
func TestASwipeTakesTheWayTheFingerGoes(t *testing.T) {
	result, events := tyExecute(t, `d.swipe("up");
d.swipe("left", {fingers: 2, settle: true});
const said = [];
for (const wrong of [["upwards"], ["up", 300], ["up", {}, 1]]) {
    try { d.swipe(...wrong); said.push("taken"); } catch (error) { said.push(error.name + ": " + error.message.split(". ")[0]); }
}
console.log(JSON.stringify(said));`, nil, nil)
	if len(events) != 2 || !slices.Equal(events[0], []string{"swipe", "--toward", "up"}) || !slices.Equal(events[1], []string{"swipe", "--settle", "--toward", "left", "--fingers", "2"}) {
		t.Fatalf("device calls %q", events)
	}
	tySame(t, result, `["TypeError: d.swipe takes \"up\", \"down\", \"left\" or \"right\" as its first word, the way the finger goes",
		"TypeError: d.swipe takes a named options object", "TypeError: d.swipe takes a direction and optional options"]`)
}

func TestReducersScrollChecksTheInitialFrameThenStopsOnAMatch(t *testing.T) {
	screen := []any{402, 874}
	initial := tyTree([]runjson.Object{tyNode(1, "Top")}, "screen", screen)
	middle := tyTree([]runjson.Object{tyNode(1, "Top", "c", []any{100, 47})}, "screen", screen)
	end := tyTree([]runjson.Object{tyNode(1, "Target")}, "screen", screen)
	script := `console.log(JSON.stringify(fl.scroll_until(s => s.find({text: "Target"})[0])?.label));`
	result, events := tyExecute(t, script, []runjson.Object{initial, middle, end}, nil)
	tySame(t, result, `"Target"`)
	tyVerbs(t, events, "look --raw", "swipe", "wait --still", "look --raw", "swipe", "wait --still", "look --raw")
	if !slices.Equal(events[1], []string{"swipe", "201.0", "655.5", "201.0", "218.5", "300"}) {
		t.Fatalf("swipe %q", events[1])
	}
	if !slices.Equal(events[2], []string{"wait", "--still", "--ms", "app:250ms", "--or-after", "app:0.250s"}) {
		t.Fatalf("settle %q", events[2])
	}
	result, events = tyExecute(t, script, []runjson.Object{end}, nil)
	tySame(t, result, `"Target"`)
	tyVerbs(t, events, "look --raw")
}

func TestReducersScrollStopsOnTheSameObservationOrItsCapWithoutRetrying(t *testing.T) {
	script := `
let visits = 0;
const match = fl.scroll_until(() => { visits++; return false; }, {dir: "right", max_swipes: 2, settle_ms: 0});
console.log(JSON.stringify([match, visits]));
`
	screen := []any{874, 402}
	frame := tyTree([]runjson.Object{tyNode(1, "Same")}, "screen", screen)
	for _, c := range []struct {
		second   runjson.Object
		expected int
	}{
		{tyWith(frame, "visited", 99), 2},
		{tyTree([]runjson.Object{tyNode(1, "Changed")}, "screen", screen), 3},
	} {
		result, events := tyExecute(t, script, []runjson.Object{frame, c.second, frame}, nil)
		tySame(t, result, fmt.Sprintf("[null, %d]", c.expected))
		verbs := []string{"look --raw"}
		for range c.expected - 1 {
			verbs = append(verbs, "swipe", "look --raw")
		}
		tyVerbs(t, events, verbs...)
		if !slices.Equal(events[1], []string{"swipe", "655.5", "201.0", "218.5", "201.0", "300"}) {
			t.Fatalf("swipe %q", events[1])
		}
	}
	result, events := tyExecute(t, "console.log(JSON.stringify(fl.scroll_until(() => false, {max_swipes: 0})));", []runjson.Object{tyTree(nil)}, nil)
	tySame(t, result, "null")
	if len(events) != 1 || !slices.Equal(events[0], []string{"look", "--raw", "--broker-frame"}) {
		t.Fatalf("device calls %q", events)
	}
}

// tyAlert is a frame with an alert titled title and one button.
func tyAlert(title, action string, extra ...any) runjson.Object {
	return tyTree([]runjson.Object{tyNode(1, title, "cls", "UIAlertController"), tyNode(2, action, "p", 1, "button", true)}, extra...)
}

// tyButton is a look --only buttons row.
func tyButton(ref, label string) runjson.Object {
	return runjson.Object{"ref": ref, "label": label, "c": []any{100, 55}}
}

func TestReducersDismissAlertsUsesOneFreshButtonRefPerDistinctPrompt(t *testing.T) {
	frames := []runjson.Object{tyAlert("Permission", "Allow"), tyAlert("Next", "OK"), tyAlert("Third", "Not Now")}
	buttons := [][]any{{tyButton("e2~s9", "Allow")}, {tyButton("e2~g10", "OK")}, {tyButton("e2~s11", "Not Now")}}
	result, events := tyExecute(t, "console.log(JSON.stringify(fl.dismiss_alerts(undefined, 2)));", frames, buttons)
	tySame(t, result, `["Allow", "OK"]`)
	tyVerbs(t, events, "look --raw", "look", "tap", "look --raw", "look", "tap")
	if !slices.Equal(events[1], []string{"look", "--only", "buttons", "--broker-frame"}) {
		t.Fatalf("button read %q", events[1])
	}
	if got := []string{events[2][len(events[2])-1], events[5][len(events[5])-1]}; !slices.Equal(got, []string{"@e2~s9", "@e2~s10"}) {
		t.Fatalf("tapped %q", got)
	}
	result, events = tyExecute(t, `console.log(JSON.stringify(fl.dismiss_alerts(["Allow"])));`, []runjson.Object{frames[0], frames[0]}, buttons)
	tySame(t, result, `["Allow"]`)
	tyVerbs(t, events, "look --raw", "look", "tap", "look --raw")
}

func TestReducersDismissAlertsRefusesUnapprovedIncompleteAndUnverifiedActions(t *testing.T) {
	script := "console.log(JSON.stringify(fl.dismiss_alerts()));"
	for _, frame := range []runjson.Object{
		tyAlert("Permission", "Don't Allow"),
		tyAlert("Permission", "Allow", "truncated", true),
		tyTree(nil, "system_alert", runjson.Object{"title": "Permission", "buttons": []any{"Allow"}}),
	} {
		result, events := tyExecute(t, script, []runjson.Object{frame}, nil)
		tySame(t, result, "[]")
		if len(events) != 1 || !slices.Equal(events[0], []string{"look", "--raw", "--broker-frame"}) {
			t.Fatalf("device calls %q", events)
		}
	}
	good := tyButton("e2~s9", "Allow")
	for _, rows := range [][]any{
		{good, tyWith(good, "ref", "e3~s9")},
		{tyWith(good, "ref", "e2")},
		{tyWith(good, "c", []any{100, 56})},
	} {
		result, events := tyRun(t, script, "js", tyHelper([]runjson.Object{tyAlert("Permission", "Allow")}, [][]any{rows}, nil), nil, nil)
		tyCalls(t, result, events)
		if result["ok"] != false || !strings.Contains(string(runjson.Encode(result)), "expected one fresh button row") {
			t.Fatalf("rows %s: %s", runjson.Encode(rows), runjson.Encode(result))
		}
		tyVerbs(t, events, "look --raw", "look")
	}
}

// tyClean is fl.assert_clean's answer without its elapsed time.
func tyClean(t *testing.T, value jsonValue) runjson.Object {
	t.Helper()
	answer, ok := runjson.Obj(value)
	if !ok {
		t.Fatalf("assert_clean answered %s", runjson.Encode(value))
	}
	delete(answer, "elapsed_ms")
	return answer
}

func TestReducersAssertCleanLooksForVisibleContentAndErrorDialogs(t *testing.T) {
	script := "console.log(JSON.stringify(fl.assert_clean()));"
	for _, c := range []struct {
		frame      runjson.Object
		issues     string
		incomplete string
	}{
		{tyAlert("Permission", "Allow"), `[]`, `[]`},
		{tyTree([]runjson.Object{tyNode(1, "Account", "vis", false), tyNode(2, "   ")}), `["No visible content"]`, `[]`},
		{tyTree([]runjson.Object{tyNode(1, "", "cls", "RCTRedBox"), tyNode(2, "Opaque developer overlay", "p", 1)}), `["Opaque developer overlay"]`, `[]`},
		{tyTree([]runjson.Object{tyNode(1, "Feed"), tyNode(2, "", "cls", "LogBoxView")}), `["Error dialog"]`, `[]`},
		{tyAlert("Something went wrong", "OK"), `["Something went wrong"]`, `[]`},
		{tyTree([]runjson.Object{tyNode(1, "Feed")}, "ax_budget_hit", true),
			`["Observation incomplete: the accessibility read hit its time budget"]`, `["the accessibility read hit its time budget"]`},
	} {
		result, events := tyExecute(t, script, []runjson.Object{c.frame}, nil)
		tySame(t, tyClean(t, result), fmt.Sprintf(`{"ok": %v, "issues": %s, "incomplete": %s}`, c.issues == "[]", c.issues, c.incomplete))
		tyVerbs(t, events, "look --raw")
	}
}

func TestReducersFourCallsRunInOneTypeScriptScript(t *testing.T) {
	result, events := tyRun(t, `
const url: string = "demo:/detail";
console.log(JSON.stringify([
    d.device.openUrl({url}).delivered,
    d.net.probe({url: "https://example.test/health"}).http_status,
    d.logs().lines.length,
    d.autopsy().verdict.kind,
]));
`, "ts", tyHelper(nil, nil, nil), nil, nil)
	tySame(t, tyValue(t, result, events), `[true, 204, 0, "crash"]`)
	tyVerbs(t, events, "device open-url", "net probe", "logs", "autopsy")
}

// tyMutant rewrites the prelude's one old to new.
func tyMutant(t *testing.T, old, replacement string) func(string) string {
	t.Helper()
	return func(prelude string) string {
		if n := strings.Count(prelude, old); n != 1 {
			t.Fatalf("the prelude has %q %d times", old, n)
		}
		return strings.Replace(prelude, old, replacement, 1)
	}
}

func TestReducersAssertCleanChecksFatalLogsAndPlantedRegressions(t *testing.T) {
	script := "console.log(JSON.stringify(fl.assert_clean({check_logs: true})));"
	frames := []runjson.Object{tyTree([]runjson.Object{tyNode(1, "Feed")})}
	logs := map[string]runjson.Object{
		"js":     {"lines": []any{runjson.Object{"message": "crash", "level": "fatal"}}, "truncated": false},
		"native": {"lines": []any{"Terminated by SIGABRT"}, "truncated": true},
	}
	result, events := tyRun(t, script, "js", tyHelper(frames, nil, logs), nil, nil)
	incomplete := "the logs were truncated, so older entries were not inspected"
	tySame(t, tyClean(t, tyValue(t, result, events)), `{"ok": false, "incomplete": ["`+incomplete+`"],
		"issues": ["JS errors in device logs", "Fatal errors in native logs", "Observation incomplete: `+incomplete+`"]}`)
	tyVerbs(t, events, "look --raw", "logs", "logs")
	good := map[string]runjson.Object{
		"js":     {"lines": []any{runjson.Object{"message": "slow request", "level": "warn"}}, "truncated": false},
		"native": {"lines": []any{"Recovered after timeout"}, "truncated": false},
	}
	result, events = tyRun(t, script, "js", tyHelper(frames, nil, good), nil, nil)
	clean := tyClean(t, tyValue(t, result, events))
	tySame(t, runjson.Object{"ok": clean["ok"], "issues": clean["issues"], "incomplete": clean["incomplete"]}, `{"ok": true, "issues": [], "incomplete": []}`)
	for _, c := range []struct{ old, replacement, missed string }{
		{"if (check_logs)", "if (false)", "JS errors in device logs"},
		{"SIG(?:SEGV|ABRT|BUS|ILL|TRAP)", "SIG(?:SEGV|BUS|ILL|TRAP)", "Fatal errors in native logs"},
		{"js?.truncated || native?.truncated", "js?.truncated", "Observation incomplete: " + incomplete},
	} {
		result, events = tyRun(t, script, "js", tyHelper(frames, nil, logs), tyMutant(t, c.old, c.replacement), nil)
		mutated := tyClean(t, tyValue(t, result, events))
		issues, _ := mutated["issues"].([]any)
		if slices.Contains(issues, any(c.missed)) {
			t.Errorf("the mutant %q still finds %q", c.old, c.missed)
		}
	}
}

func TestReducersChecksDetectPlantedRegressions(t *testing.T) {
	normal := tyTree([]runjson.Object{tyNode(1, "Normal")}, "screen", []any{402, 874})
	secure := tyTree([]runjson.Object{tyNode(1, "Hidden password", "secure", true)})
	rows := [][]any{{tyButton("e2", "Allow")}}
	for _, c := range []struct {
		old, replacement, script string
		frames                   []runjson.Object
		buttons                  [][]any
		value                    string
		verbs                    []string
	}{
		{"const visibleNames = names(raw);", "const visibleNames = [raw.label];", "console.log(JSON.stringify(fl.snapshot().all()[0].label));",
			[]runjson.Object{secure}, nil, `"<secure field>"`, []string{"look --raw"}},
		{"if (Snapshot.fingerprint(snap) === before)", "if (false)",
			"console.log(JSON.stringify(fl.scroll_until(() => false, {settle_ms: 0, max_swipes: 2})));",
			[]runjson.Object{normal, normal, normal}, nil, "null", []string{"look --raw", "swipe", "look --raw"}},
		{" || !freshRef.test(hits[0].ref?.trim())", "", `try { fl.dismiss_alerts(); } catch { console.log(JSON.stringify("refused")); }`,
			[]runjson.Object{tyAlert("Permission", "Allow")}, rows, `"refused"`, []string{"look --raw", "look"}},
	} {
		value, events := tyExecute(t, c.script, c.frames, c.buttons)
		tySame(t, value, c.value)
		tyVerbs(t, events, c.verbs...)
		result, events := tyRun(t, c.script, "js", tyHelper(c.frames, c.buttons, nil), tyMutant(t, c.old, c.replacement), nil)
		if result["ok"] != true {
			t.Fatalf("the mutant %q failed its run: %s", c.old, runjson.Encode(result))
		}
		if runjson.Text(result["stdout"]) == c.value+"\n" && slices.Equal(tyCommands(events), c.verbs) {
			t.Errorf("the mutant %q went unnoticed", c.old)
		}
	}
}

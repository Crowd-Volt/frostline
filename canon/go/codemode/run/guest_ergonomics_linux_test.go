//go:build linux

package run

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"slices"
	"sort"
	"strings"
	"testing"

	"frostline/codemode"
	"frostline/codemode/runjson"
	"frostline/codemode/runverbs"
)

// Code mode answers the way agents write (agent-checks round 2: the five costliest patterns in the three-arm eval;
// test_codemode_ergonomics.py, ported):
//  1. a malformed CLI step names the argument and prints the accepted shape;
//  2. every call is declared, with its declaration in a refusal;
//  3. top-level return and await work (the script is an async function body);
//  4. d.* calls are synchronous, their results can be awaited or chained, and an unknown name answers with the one to use.
// The catalog-only checks (descriptions, short forms in prelude.js, suggested names) stay in the Python test.

// ergonomicsDeclaration is the declaration of d.PATH (frostline_run.call_declaration).
func ergonomicsDeclaration(t *testing.T, path string) string {
	t.Helper()
	surface, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	for _, entry := range surface.Entries() {
		if entry.Path == "d."+path {
			return entry.Signature
		}
	}
	t.Fatalf("no declaration of d.%s", path)
	return ""
}

func ergonomicsTranslate(t *testing.T, name string, args string) ([]string, error) {
	t.Helper()
	decoded, err := runjson.Decode([]byte(args))
	if err != nil {
		t.Fatalf("decode %s: %v", args, err)
	}
	_, argv, err := runverbs.Translate(name, decoded, runverbs.Area{Root: t.TempDir()}, nil, nil)
	return argv, err
}

func ergonomicsRefused(t *testing.T, name string, args string) *runverbs.VerbArgsError {
	t.Helper()
	_, err := ergonomicsTranslate(t, name, args)
	var refused *runverbs.VerbArgsError
	if !errors.As(err, &refused) {
		t.Fatalf("translate(%s, %s) = %v, want a VerbArgsError", name, args, err)
	}
	return refused
}

func TestGuestErgonomicsFlagsWhereAgentsPutThem(t *testing.T) {
	want, err := ergonomicsTranslate(t, "tap", `{"pos": ["Save"], "flags": {"wait": 5, "expect-visible": ["Saved"]}}`)
	if err != nil {
		t.Fatal(err)
	}
	for _, written := range []string{
		`{"pos": ["Save"], "wait": 5, "expect-visible": "Saved"}`,          // top level, one string for a list flag
		`{"pos": ["Save"], "wait": 5, "expect_visible": ["Saved"]}`,        // snake_case
		`{"pos": ["Save"], "opts": {"wait": 5, "expectVisible": "Saved"}}`, // opts, camelCase
		`{"pos": "Save", "wait": "5", "expect-visible": "Saved"}`,          // a bare pos and a quoted number
	} {
		got, err := ergonomicsTranslate(t, "tap", written)
		if err != nil || !slices.Equal(got, want) {
			t.Errorf("translate(tap, %s) = %q %v, want %q", written, got, err, want)
		}
	}
	list, err1 := ergonomicsTranslate(t, "tap", `["Save"]`)
	object, err2 := ergonomicsTranslate(t, "tap", `{"pos": ["Save"]}`)
	if err1 != nil || err2 != nil || !slices.Equal(list, object) {
		t.Fatalf("a bare list %q %v, the pos object %q %v", list, err1, object, err2)
	}
}

func TestGuestErgonomicsARefusalNamesTheArgumentAndTheShape(t *testing.T) {
	refused := ergonomicsRefused(t, "tap", `{"pos": ["Save"], "expect_visble": "Saved"}`)
	if refused.Argument != "expect_visble" || !slices.Contains(refused.DidYouMean, `flags["expect-visible"]`) {
		t.Fatalf("refusal %+v", refused)
	}
	if !strings.HasPrefix(refused.Accepted, "tap step: {pos: [number | string?, number?], flags?: {") ||
		!strings.Contains(refused.Accepted, `"wait"?: number`) || !strings.Contains(refused.Error(), "Accepted:") {
		t.Fatalf("refusal %q accepted %q", refused.Error(), refused.Accepted)
	}
	if refused = ergonomicsRefused(t, "tapp", `{"pos": ["Save"]}`); !slices.Contains(refused.DidYouMean, "tap") {
		t.Fatalf("tapp: %+v", refused)
	}
	if refused = ergonomicsRefused(t, "swipe", `{"pos": ["soon"]}`); refused.Argument != "pos[0]" {
		t.Fatalf("swipe: %+v", refused)
	}
}

func TestGuestErgonomicsAGuestValueIsNeverEchoed(t *testing.T) {
	refused := ergonomicsRefused(t, "tap", `{"pos": ["Save"], "--secret=hunter2 x": 1}`)
	if strings.Contains(refused.Error(), "hunter2") || refused.Argument != "<an option>" {
		t.Fatalf("refusal %q argument %q", refused.Error(), refused.Argument)
	}
}

func TestGuestErgonomicsUntypedBridgeOperationIsRejected(t *testing.T) {
	device := newDevice(nil)
	b := newTestBroker(t, device, nil)
	reply := b.HandleValue(context.Background(), runjson.Object{"op": "verb", "args": runjson.Object{"name": "tap"}})
	if reply["error"] != "usage" || len(device.calls()) != 0 {
		t.Fatalf("reply %v calls %q", reply, device.calls())
	}
}

// REVIEW-1795 N4: each search() starts a front process, so a loop of them must run into the run's call limit.
func TestGuestErgonomicsEveryScriptSearchCountsTowardTheCallLimit(t *testing.T) {
	b, err := NewBroker(&BrokerOptions{Caller: newDevice(nil), RunID: "r-test", MaxCalls: 3})
	if err != nil {
		t.Fatal(err)
	}
	var kinds []any
	for range 5 {
		reply := b.HandleValue(context.Background(), runjson.Object{"op": "search", "args": runjson.Object{"query": "tap"}})
		kinds = append(kinds, reply["error"])
	}
	if !slices.Equal(kinds, []any{nil, nil, nil, "call-limit", "run-stopped"}) {
		t.Fatalf("errors %v", kinds)
	}
	if MaxCalls != 2000 {
		t.Fatalf("MaxCalls %d", MaxCalls)
	}
}

// task 36 wrote `motion start|stop`; both moved to d.record({layers: true, during}) (DESIGN-8d), as did `watch`.
func TestGuestErgonomicsMotionAsAgentsWriteIt(t *testing.T) {
	for _, c := range [][2]string{{"motion", `{"pos": ["stop"]}`}, {"motion", `{"pos": ["start"]}`}, {"watch", `{"pos": ["Card"]}`}} {
		if refused := ergonomicsRefused(t, c[0], c[1]); refused.Argument == "" {
			t.Fatalf("%s %s: %v names no argument", c[0], c[1], refused)
		}
	}
	argv, err := ergonomicsTranslate(t, "wait", `{"pos": ["Home"], "timeout": 5}`)
	if err != nil || !slices.Equal(argv, []string{"wait", "--timeout=5", "Home"}) {
		t.Fatalf("wait = %q %v", argv, err)
	}
}

func TestGuestErgonomicsUnknownKeysAreNamedWithTheDeclaration(t *testing.T) {
	b := newTestBroker(t, &fakeCaller{reply: func([]string) jsonValue { return runjson.Object{"ok": true} }}, nil)
	reply := b.HandleValue(context.Background(), runjson.Object{"op": "device",
		"args": runjson.Object{"path": "type", "options": runjson.Object{"text": "hi", "target": "Name"}}})
	if reply["error"] != "usage" || reply["argument"] != "target" || reply["accepted"] != ergonomicsDeclaration(t, "type") {
		t.Fatalf("reply %v", reply)
	}
}

func TestGuestErgonomicsScriptErrorMessage(t *testing.T) {
	out := "Possibly unhandled promise rejection: TypeError: d.tapLabel is not a device operation; use d.tap({label}).\n" +
		"    at get (<run>:2:9)\n"
	want := "TypeError: d.tapLabel is not a device operation; use d.tap({label}). at <run>:2:9"
	if got := ScriptErrorMessage(out); got != want {
		t.Fatalf("ScriptErrorMessage = %q", got)
	}
	if got := ScriptErrorMessage("Error: checking banner\n" + out); got != want {
		t.Fatalf("after a banner = %q", got)
	}
	if got := ScriptErrorMessage("all fine\n"); got != "" {
		t.Fatalf("no error = %q", got)
	}
}

// d.up(app, {requires}) is up --requires: the core refuses before the launch. d.look({now: true}) is look --now:
// the core reads the screen without the settle wait (agent-loop-2).
func TestGuestErgonomicsUpRequiresAndLookNow(t *testing.T) {
	b := newTestBroker(t, &fakeCaller{reply: func([]string) jsonValue { return nil }}, nil)
	translate := func(op string, args runjson.Object) ([]string, error) {
		argv, _, _, err := b.translate(&step{c: &call{}}, op, true, args)
		return argv, err
	}
	if argv, err := translate("up", runjson.Object{"app": "Demo", "requires": "push,keychain"}); err != nil ||
		!slices.Equal(argv, []string{"up", "--requires", "push,keychain", "Demo"}) {
		t.Fatalf("up = %q %v", argv, err)
	}
	for app, want := range map[string]string{ // a path is told the two steps that open it
		"./build/Demo.app": "not a path. Add the build first, in a shell: frostline app add ./build/Demo.app   then d.up({app: \"Demo\"})",
		"/x/" + strings.Repeat("deep/", 60) + "D.app": "not a path: add the build first (frostline app add, in a shell), then start it by its name",
		"/x/My Builds/D.app":                          "frostline app add '/x/My Builds/D.app'   then d.up({app: \"D\"})",
		"./My App.app":                                "frostline app add './My App.app'   then d.up({app: \"My App\"})",
		"build/Demo.app":                              "frostline app add build/Demo.app   then",
		"../../etc":                                   "up starts an added app by its name (d.app.list() has them)",
		"--app=/x/Demo.app":                           "up starts an added app by its name (d.app.list() has them)",
	} {
		if _, err := translate("up", runjson.Object{"app": app}); err == nil || !isValueError(err) || !strings.HasSuffix(err.Error(), want) && !strings.Contains(err.Error(), want) {
			t.Errorf("%s: %v", app, err)
		}
	}
	long := "./" + strings.Repeat("b", 110) + "/Demo.app"
	reply := handled(t, b, `{"op": "device", "args": {"path": "up", "options": {"app": "`+long+`"}}}`)
	if said := runjson.Text(reply["message"]); !strings.Contains(said, "frostline app add "+long+"   then d.up({app: \"Demo\"})") {
		t.Errorf("the script reads %s", runjson.Encode(reply))
	}
	for given, name := range map[string]string{"Demo.app": "Demo", "My App": "My App", "My App.app": "My App", "ana/Über uns": "ana/Über uns", "com.example.app-x": "com.example.app-x"} {
		if argv, err := translate("up", runjson.Object{"app": given}); err != nil || !slices.Equal(argv, []string{"up", name}) {
			t.Errorf("%s: %q %v", given, argv, err)
		}
	}
	for _, given := range []string{"", "-x", "--app=x", ".hidden", "a/b/c", "a/../b", "../x", "a/.b", "two\nlines", "/abs", "a/"} {
		if argv, err := translate("up", runjson.Object{"app": given}); err == nil {
			t.Errorf("%q became %q", given, argv)
		}
	}
	if _, err := translate("up", runjson.Object{"app": "Demo", "requires": []any{"push"}}); err == nil || !isValueError(err) {
		t.Fatalf("up with a list of requires = %v, want a value error", err)
	}
	for _, c := range []struct {
		args runjson.Object
		want []string
	}{
		{runjson.Object{"now": true}, []string{"look", "--now"}},
		{runjson.Object{"raw": true, "now": true}, []string{"look", "--raw", "--now"}},
		{runjson.Object{}, []string{"look"}},
	} {
		if argv, err := translate("look", c.args); err != nil || !slices.Equal(argv, c.want) {
			t.Errorf("look %v = %q %v, want %q", c.args, argv, err, c.want)
		}
	}
}

// ergonomicsShim is the GuestPrelude test's bridge: a fake `call` that records each frame (but uncaught and clock) and
// answers ok, a look with no rows.
const ergonomicsShim = `const frames = []; globalThis.call = (op, args) => { if (op !== 'uncaught' && op !== 'clock') frames.push([op, args]);` +
	` return args.path === 'look' ? {ok: true, rows: []} : {ok: true, op: args.path || op}; };` +
	` process.on('exit', () => process.stdout.write('\nFRAMES ' + JSON.stringify(frames)));` + "\n"

// ergonomicsFrames runs the prelude and script body as the worker joins them over the recording bridge: node's exit status,
// its output, and the frames the script sent.
func ergonomicsFrames(t *testing.T, script string) (int, string, []any) {
	t.Helper()
	node := nodeOrSkip(t)
	surface, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	command := exec.CommandContext(t.Context(), node, "-") // #nosec G204 -- the test's own node
	command.Stdin = strings.NewReader(ergonomicsShim + guestBoot(script, 1700000000000) + surface.Prelude())
	var stdout, stderr strings.Builder
	command.Stdout, command.Stderr = &stdout, &stderr
	err = command.Run()
	status := 0
	var exit *exec.ExitError
	switch {
	case errors.As(err, &exit):
		status = exit.ExitCode()
	case err != nil:
		t.Fatalf("node: %v", err)
	}
	out, recorded, _ := strings.Cut(stdout.String(), "\nFRAMES ")
	var frames []any
	if recorded != "" {
		decoded, err := runjson.Decode([]byte(recorded))
		if err != nil {
			t.Fatalf("frames %q: %v", recorded, err)
		}
		frames, _ = decoded.([]any)
	}
	return status, out + stderr.String(), frames
}

// ergonomicsFramesAre compares recorded frames with their JSON.
func ergonomicsFramesAre(t *testing.T, frames []any, want string) {
	t.Helper()
	decoded, err := runjson.Decode([]byte(want))
	if err != nil {
		t.Fatalf("want %s: %v", want, err)
	}
	if !jsonEqual(t, frames, decoded) {
		t.Fatalf("frames %s\nwant   %s", runjson.Encode(frames), runjson.Encode(decoded))
	}
}

func TestGuestErgonomicsReturnAndAwaitAtTheTopLevel(t *testing.T) {
	code, out, frames := ergonomicsFrames(t, "const r = await d.look();\nreturn {rows: r.rows.length}")
	if code != 0 || strings.TrimSpace(out) != `{"rows":0}` {
		t.Fatalf("exit %d: %s", code, out)
	}
	ergonomicsFramesAre(t, frames, `[["device", {"path": "look", "options": {}}]]`)
}

func TestGuestErgonomicsShortFormsAndAliases(t *testing.T) {
	code, out, frames := ergonomicsFrames(t, `d.tap("Save"); d.tap(120, 300); d.type("hi", {into: "Name", submit: true}); d.wait("Done", {timeout: 30});`+
		` d.key("return"); d.type({text: "x", into: "Name", submit: false}); d.wait({text: "Done"});`)
	if code != 0 {
		t.Fatalf("exit %d: %s", code, out)
	}
	ergonomicsFramesAre(t, frames, `[
		["device", {"path": "tap", "options": {"target": "Save"}}],
		["device", {"path": "tap", "options": {"target": {"x": 120, "y": 300}}}],
		["device", {"path": "type", "options": {"text": "hi", "submit": true, "into": "Name"}}],
		["device", {"path": "wait", "options": {"label": "Done", "timeout": 30}}],
		["device", {"path": "key", "options": {"name": "return"}}],
		["device", {"path": "type", "options": {"text": "x", "submit": false, "into": "Name"}}],
		["device", {"path": "wait", "options": {"label": "Done"}}]]`)
}

func TestGuestErgonomicsSavedCheckShortFormsPreserveOptions(t *testing.T) {
	code, out, frames := ergonomicsFrames(t, `d.up("App", {minutes: 2}); d.look(); d.tap("Go", {wait: 3});`+
		` d.type("hello", {into: "Name"}); d.type("hi", {clear: true});`+
		` d.wait("Ready", {timeout: 4}); d.key("return", {count: 2});`+
		` d.swipe(10, 20, 30, 40, 250);`+
		` d.record({target: "Card", during: () => d.tap(10, 20)}); d.down();`)
	if code != 0 {
		t.Fatalf("exit %d: %s", code, out)
	}
	ergonomicsFramesAre(t, frames, `[
		["device", {"path": "up", "options": {"app": "App", "minutes": 2}}],
		["device", {"path": "look", "options": {}}],
		["device", {"path": "tap", "options": {"target": "Go", "wait": 3}}],
		["device", {"path": "type", "options": {"text": "hello", "into": "Name"}}],
		["device", {"path": "type", "options": {"text": "hi", "clear": true}}],
		["device", {"path": "wait", "options": {"label": "Ready", "timeout": 4}}],
		["device", {"path": "key", "options": {"name": "return", "count": 2}}],
		["device", {"path": "swipe", "options": {"x1": 10, "y1": 20, "x2": 30, "y2": 40, "ms": 250}}],
		["record", {"target": "Card", "action": "start"}],
		["device", {"path": "tap", "options": {"target": {"x": 10, "y": 20}}}],
		["record", {"action": "stop"}],
		["device", {"path": "down", "options": {}}]]`)
}

func TestGuestErgonomicsRetiredDispatchPointsToSearch(t *testing.T) {
	code, out, frames := ergonomicsFrames(t, `d["verb"]()`)
	if code == 0 || !strings.Contains(out, `Use search("query") to find a typed method`) || strings.Contains(out, "Accepted: d.key") || len(frames) != 0 {
		t.Fatalf("exit %d frames %v: %s", code, frames, out)
	}
}

func TestGuestErgonomicsResultsAwaitAndChain(t *testing.T) {
	code, out, _ := ergonomicsFrames(t, `const a = await d.tap({label: "A"}); const b = await d.tap({label: "B"}).catch(e => null);`+
		` const c = await d.tap({label: "C"}).then(r => r.op); return [a.op, b.op, c, JSON.stringify(a)]`)
	value, err := runjson.Decode([]byte(strings.TrimSpace(out)))
	if code != 0 || err != nil || !jsonEqual(t, value, []any{"tap", "tap", "tap", `{"ok":true,"op":"tap"}`}) {
		t.Fatalf("exit %d: %s", code, out)
	}
}

// The DJ team, 11-29: a wrong name listed declarations but not what to write. CLI verbs have other names in a script.
func TestGuestErgonomicsAnUnknownNameAnswersWithTheOneToUse(t *testing.T) {
	for _, c := range []struct{ name, meant, declared string }{
		{"wait_stable", "d.wait({still: true})", "wait"},
		{"waitStable", "", "wait"}, // a removed name (removed_verbs.json code_mode) says what does its job now
		{"waitFor", "", "wait"},
		{"screenshot", "", "look"},
		{"openUrl", `d.device.openUrl("URL")`, "device.openUrl"},
		{"openurll", "d.device.openUrl", "device.openUrl"},
		{"lok", "d.look", "look"},
		{"probe", "d.net.probe", "net.probe"},
		{"frame.stpe", "d.frame.step", "frame.step"},
		{"device.open_url", "d.device.openUrl", "device.openUrl"},
	} {
		t.Run(c.name, func(t *testing.T) {
			code, out, frames := ergonomicsFrames(t, "d."+c.name+"()")
			want := "d." + c.name + " is now d." + c.declared
			if c.meant != "" {
				want = "d." + c.name + " is not a device method; did you mean " + c.meant
			}
			if code == 0 || !strings.Contains(out, want) || !strings.Contains(out, "Accepted: "+ergonomicsDeclaration(t, c.declared)) || len(frames) != 0 {
				t.Fatalf("exit %d frames %v, want %q:\n%s", code, frames, want, out)
			}
		})
	}
	if _, out, _ := ergonomicsFrames(t, "d.frame.foo()"); !strings.Contains(out,
		`d.frame.foo is not a device method; d.frame has freeze, step, resume, status, stats; search("foo")`) {
		t.Fatalf("d.frame.foo: %s", out)
	}
	if _, out, _ := ergonomicsFrames(t, "d.quux()"); !strings.Contains(out, `TypeError: d.quux is not a device method; search("quux") finds typed methods`+"\n") {
		t.Fatalf("d.quux: %s", out)
	}
	_, out, _ := ergonomicsFrames(t, "return [typeof d.then, typeof d.toJSON, Object.keys(d).includes('tap')]")
	if value, err := runjson.Decode([]byte(strings.TrimSpace(out))); err != nil || !jsonEqual(t, value, []any{"undefined", "undefined", true}) {
		t.Fatalf("d's keys: %s", out)
	}
}

// ergonomicsCatalog is the part of stack/tools/verbs.json the one-string rule reads: each method's args and capability, and
// the surface's named types (frostline_code_mode.surface()).
type ergonomicsCatalog struct {
	CodeMode struct {
		Surface struct {
			Types map[string]json.RawMessage `json:"types"`
		} `json:"surface"`
	} `json:"code_mode"`
	Operations map[string]struct {
		Agent *struct {
			Path       string          `json:"path"`
			Args       json.RawMessage `json:"args"`
			Capability json.RawMessage `json:"capability"`
		} `json:"agent"`
	} `json:"operations"`
}

// ergonomicsText says a shape is a string: "string", a literal, a named type that is one, or a union of them.
func ergonomicsText(shape json.RawMessage, types map[string]json.RawMessage) bool {
	var parts []json.RawMessage
	if json.Unmarshal(shape, &parts) == nil {
		for _, part := range parts {
			if !ergonomicsText(part, types) {
				return false
			}
		}
		return true
	}
	var name string
	if json.Unmarshal(shape, &name) != nil {
		return false
	}
	named, ok := types[name]
	return name == "string" || strings.HasPrefix(name, `"`) || ok && ergonomicsText(named, types)
}

// The DJ team, 11-29: key took a string, openUrl only an object. One rule, applied to every method of the catalog: where one
// required option is a string, that string can come first.
func TestGuestErgonomicsOneRequiredStringCanComeFirstOnEveryMethod(t *testing.T) {
	text, err := os.ReadFile("../../../stack/tools/verbs.json")
	if err != nil {
		t.Fatal(err)
	}
	var catalog ergonomicsCatalog
	if err = json.Unmarshal(text, &catalog); err != nil {
		t.Fatal(err)
	}
	rule := map[string]string{}
	for _, operation := range catalog.Operations {
		agent := operation.Agent
		if agent == nil || agent.Capability != nil || agent.Path == "on" {
			continue
		}
		var args map[string]json.RawMessage
		if json.Unmarshal(agent.Args, &args) != nil || args == nil {
			continue
		}
		var required []string
		for key := range args {
			if !strings.HasSuffix(key, "?") {
				required = append(required, key)
			}
		}
		if len(required) == 1 && ergonomicsText(args[required[0]], catalog.CodeMode.Surface.Types) {
			rule[agent.Path] = required[0]
		}
	}
	if len(rule) <= 12 {
		t.Fatalf("the rule covers %d methods: %v", len(rule), rule)
	}
	paths := make([]string, 0, len(rule))
	for path := range rule {
		paths = append(paths, path)
	}
	sort.Strings(paths)
	var script strings.Builder
	var want []any
	for _, path := range paths {
		script.WriteString("d." + path + `("v"); d.` + path + "({" + rule[path] + `: "v"});`)
		frame := []any{"device", runjson.Object{"path": path, "options": runjson.Object{rule[path]: "v"}}}
		want = append(want, frame, frame)
	}
	code, out, frames := ergonomicsFrames(t, script.String())
	if code != 0 {
		t.Fatalf("exit %d: %s", code, out)
	}
	if !jsonEqual(t, frames, want) {
		t.Fatalf("frames %s\nwant   %s", runjson.Encode(frames), runjson.Encode(want))
	}
	code, out, frames = ergonomicsFrames(t, `d.device.openUrl("app://x", {wait: 2}); d.net.probe("https://h/", {timeout: 5});`)
	if code != 0 {
		t.Fatalf("exit %d: %s", code, out)
	}
	ergonomicsFramesAre(t, frames, `[["device", {"path": "device.openUrl", "options": {"url": "app://x", "wait": 2}}],
		["device", {"path": "net.probe", "options": {"url": "https://h/", "timeout": 5}}]]`)
}

func TestGuestErgonomicsWrongShapesFailWithTheDeclarationNotAMalformedFrame(t *testing.T) {
	code, out, frames := ergonomicsFrames(t, `d.tap("Save", [])`)
	if code == 0 || !strings.Contains(out, "Accepted: "+ergonomicsDeclaration(t, "tap")) || len(frames) != 0 {
		t.Fatalf("exit %d frames %v: %s", code, frames, out)
	}
	if _, out, _ = ergonomicsFrames(t, "setInterval(() => 1, 100)"); !strings.Contains(out,
		"Loop instead: for (let i = 0; i < n; i++) { d.wait({ms: 100}); ... }") {
		t.Fatalf("setInterval: %s", out)
	}
}

func TestGuestErgonomicsRecordTakesASynchronousCallback(t *testing.T) {
	code, out, frames := ergonomicsFrames(t, `return d.record({target: "Card", during: () => d.tap({label: "Go"})}).ok`)
	if code != 0 || strings.TrimSpace(out) != "true" {
		t.Fatalf("exit %d: %s", code, out)
	}
	var ops []any
	for _, frame := range frames {
		if row, ok := frame.([]any); ok && len(row) > 0 {
			ops = append(ops, row[0])
		}
	}
	if !slices.Equal(ops, []any{"record", "device", "record"}) {
		t.Fatalf("ops %v", ops)
	}
	if _, out, _ = ergonomicsFrames(t, `d.record({target: "Card", during: async () => { await d.tap({label: "Go"}); }})`); !strings.Contains(out,
		"runs its callback synchronously") {
		t.Fatalf("an async callback: %s", out)
	}
}

// The worker's script body (WorkerScriptBody, run under FROSTLINE_TEST_GORU in Python), through the guest bridge and the run's
// own result: node's uncaught text has no "<run>:N" line, so that one assertion is not ported.
func TestGuestErgonomicsReturnAndUnknownNamesInTheRun(t *testing.T) {
	reply := func([]string) jsonValue { return runjson.Object{"ok": true, "rows": []any{}} }
	run := runGuest(t, "const r = d.look();\nreturn {n: r.rows.length}", &fakeCaller{reply: reply}, nil)
	result := run.result(t, nil)
	if result["ok"] != true || strings.TrimSpace(result["stdout"].(string)) != `{"n":0}` { //nolint:forcetypeassert // the run's stdout is text
		t.Fatalf("result %s", runjson.Encode(result))
	}
	run = runGuest(t, "\nd.tapLabel({label: 'x'})", &fakeCaller{reply: reply}, nil)
	result = run.result(t, nil)
	if result["ok"] != false || result["error"] != "usage" || result["accepted"] != ergonomicsDeclaration(t, "tap") {
		t.Fatalf("result %s", runjson.Encode(result))
	}
}

func TestGuestErgonomicsDirectNamespaceFailuresAreRecoverable(t *testing.T) {
	var calls []string
	caller := &fakeCaller{reply: func(argv []string) jsonValue {
		verb, rest := verbOf(argv)
		if (verb == "net" || verb == "device") && len(rest) > 0 {
			calls = append(calls, verb+" "+rest[0])
		} else {
			calls = append(calls, verb)
		}
		if verb == "status" {
			return runjson.Object{"ok": true, "state": "ready"}
		}
		return runjson.Object{"ok": false, "cmd": verb, "error": "timeout"}
	}}
	run := runGuest(t, `
            const errors = [];
            for (const call of [
                () => d.net.probe({url:"https://example.test"}), () => d.device.rotate({orientation:"portrait"}),
                () => d.device.appearance({style:"dark"}), () => d.device.openUrl({url:"example:fixture"}),
                () => d.device.list()
            ]) { try { call() } catch (e) { errors.push(e.code) } }
            return {errors, state: d.status().state};
            `, caller, nil)
	result := run.result(t, nil)
	if result["ok"] != true {
		t.Fatalf("result %s", runjson.Encode(result))
	}
	value, err := runjson.Decode([]byte(strings.TrimSpace(result["stdout"].(string)))) //nolint:forcetypeassert // the run's stdout is text
	timeouts := []any{"timeout", "timeout", "timeout", "timeout", "timeout"}
	if err != nil || !jsonEqual(t, value, runjson.Object{"errors": timeouts, "state": "ready"}) {
		t.Fatalf("stdout %v", result["stdout"])
	}
	if !slices.Equal(calls, []string{"net probe", "device rotate", "device appearance", "device open-url", "device list", "status"}) {
		t.Fatalf("calls %q", calls)
	}
}

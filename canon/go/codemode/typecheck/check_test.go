package typecheck

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

// fake answers a check with fixed output, and keeps the files the check folder held.
type fake struct {
	files  map[string]string
	err    error
	output string
	args   []string
	status int
}

func (f *fake) Run(_ context.Context, folder string, args []string) (output []byte, status int, err error) {
	f.args, f.files = args, map[string]string{}
	entries, readErr := os.ReadDir(folder)
	if readErr != nil {
		return nil, 0, readErr
	}
	for _, entry := range entries {
		content, fileErr := os.ReadFile(filepath.Join(folder, entry.Name())) //nolint:gosec // the check folder
		if fileErr != nil {
			return nil, 0, fileErr
		}
		f.files[entry.Name()] = string(content)
	}
	return []byte(f.output), f.status, f.err
}

func TestTheCompilerGetsTheScriptAndTheRunsDevices(t *testing.T) {
	tsc := &fake{}
	devices := []string{"buyer", "bad name", "buyer"}
	request := &Request{Script: `d.on("new", {create: true}).up("A")`, Lang: "js", Device: "a-1", Devices: &devices}
	if report := Check(t.Context(), request, &Surface{Declarations: "decls"}, tsc); report.Verdict != Passed {
		t.Fatalf("%+v", report)
	}
	want := map[string]string{
		"fl.check.d.ts": "decls",
		"session.d.ts":  "type DeviceName = \"a-1\" | \"buyer\" | \"new\";\n",
		"script.js":     "async function __flScript() {\nd.on(\"new\", {create: true}).up(\"A\")\n}\n",
	}
	for name, content := range want {
		if tsc.files[name] != content {
			t.Errorf("%s = %q", name, tsc.files[name])
		}
	}
	for _, flag := range []string{"--noResolve", "--ignoreConfig", "--allowJs", "--checkJs"} {
		if !slices.Contains(tsc.args, flag) {
			t.Errorf("%s is not passed", flag)
		}
	}
	request.Devices, request.Lang = nil, "ts"
	if report := Check(t.Context(), request, &Surface{}, tsc); report.Verdict != Passed {
		t.Fatalf("%+v", report)
	}
	if tsc.files["session.d.ts"] != "type DeviceName = string;\n" || tsc.files["script.ts"] == "" || slices.Contains(tsc.args, "--allowJs") {
		t.Errorf("an unread list or a .ts script: %q %q", tsc.files["session.d.ts"], tsc.args)
	}
}

func TestACheckThatCannotBeMadeNeverBlocks(t *testing.T) {
	for name, tsc := range map[string]*fake{
		"no compiler":                 {err: errors.New("missing")},
		"a crash":                     {output: "panic: oh no", status: 2},
		"a silent failure":            {status: 1},
		"diagnostics and success":     {output: "script.js(2,1): error TS1005: x", status: 0},
		"a status that is no verdict": {output: "script.js(2,1): error TS1005: x", status: 3},
		"only the declarations":       {output: "fl.check.d.ts(2,1): error TS2300: Duplicate", status: 2},
	} {
		report := Check(t.Context(), &Request{Script: "d.look()", Lang: "js"}, &Surface{}, tsc)
		if report.Verdict != Unavailable || report.Reason == "" {
			t.Errorf("%s: %+v", name, report)
		}
	}
}

func TestTheFirstLineSkipsTheCheck(t *testing.T) {
	for script, want := range map[string]Verdict{
		"// @ts-nocheck\nd.nope()":      Skipped,
		"\ufeff  //@ts-nocheck: why\nx": Skipped,
		"d.look()\n// @ts-nocheck":      Passed,
		"// @ts-nochecks\nd.look()":     Passed,
		"/* @ts-nocheck */\nd.look()":   Passed,
	} {
		if report := Check(t.Context(), &Request{Script: script, Lang: "js"}, &Surface{}, &fake{}); report.Verdict != want {
			t.Errorf("%q: %s", script, report.Verdict)
		}
	}
}

func TestWhichCallHoldsAnArgument(t *testing.T) {
	for script, want := range map[string]string{
		`d.tap("a", {§expct: 1})`:                           "d tap",
		`d.on("b").tap({label: §x})`:                        "d on() tap",
		`fl.snapshot().find({§rol: 1})`:                     "fl snapshot() find",
		`d.tap(label(§5))`:                                  "label",
		`d.record({during: () => { const n = 1; §n.x() }})`: "n x",
		`d.record({during: () => { x = §y }})`:              "",
		`if (§x) {}`:                                        "",
		`d.§autopsy(1)`:                                     "d autopsy",
		`d.type(` + "`a ${b} c`" + `, {§intoo: 1})`:         "d type",
		`d.tap(/)/.source, {§x: 1})`:                        "d tap",
		`d.wait("a)", /* ) */ {§gonee: 1})`:                 "d wait",
		`fl.scroll_until<string>(s => 1, {§dirr: 1})`:       "fl scroll_until",
		`d.tap({expect: {visible: [§1]}})`:                  "d tap",
	} {
		offset := strings.Index(script, "§")
		got := strings.Join(enclosingCall(tokenize(strings.Replace(script, "§", "", 1)), offset), " ")
		if got != want {
			t.Errorf("%s: %q, want %q", script, got, want)
		}
	}
}

func TestDevicesTheScriptNames(t *testing.T) {
	found := tokenize(`const b = d.on("buyer", {create: true}); const c = b; d.on({name: "x", create: true}); d.on("old"); on("no", {create: true});
d.fork({url: "u", name: "copy"}); d.on("buyer").fork({name: "c2", ends: "session"}); d.fork(); d.fork("positional"); fork({name: "no"})`)
	if got := createdNames(found); !slices.Equal(got, []string{"buyer", "x", "copy", "c2"}) {
		t.Errorf("created %q", got)
	}
	handles := deviceVariables(found)
	if !handles["b"] || !handles["c"] || handles["x"] {
		t.Errorf("handles %v", handles)
	}
}

func TestALongDeviceListIsCut(t *testing.T) {
	s := &script{devices: []string{"a", "b", "c", "d", "e", "f", "g", "h", "i", "j"}}
	if got := s.deviceMessage("x", ""); !strings.Contains(got, "(a, b, c, d, e, f, g, h and 2 more: d.device.list())") {
		t.Error(got)
	}
}

func TestTheBrokerReadsOneOfTwoAnswers(t *testing.T) {
	finding := Diagnostic{Line: 2, Column: 3, Code: "TS1", Message: "m", DidYouMean: "n"}
	for _, tc := range []struct {
		want   string
		report Report
	}{
		{report: Report{Verdict: Passed}, want: `{"reply":{}}`},
		{report: Report{Verdict: Passed, Warnings: []Diagnostic{finding}},
			want: `{"reply":{"warnings":[{"code":"TS1","message":"m","did_you_mean":"n","line":2,"column":3}]}}`},
		{report: Report{Verdict: Skipped}, want: `{"reply":{"typecheck":"skipped"}}`},
		{report: Report{Verdict: Unavailable, Reason: "why"}, want: `{"reply":{"typecheck":"unavailable","typecheck_reason":"why"}}`},
		{report: Report{Verdict: Refused, Diagnostics: []Diagnostic{finding}},
			want: `{"refused":{"error":"type","message":"1 type error, so nothing ran: script.ts(2,3): m","next":"` + skipHint +
				`","typecheck":"refused","diagnostics":[{"code":"TS1","message":"m","did_you_mean":"n","line":2,"column":3}]}}`},
		{report: Report{Verdict: Refused, Diagnostics: []Diagnostic{{Line: 1, Column: 3, Code: "TS2", Message: "no lok.", Accepted: "d.look()"}}},
			want: `{"refused":{"error":"type","message":"1 type error, so nothing ran: script.ts(1,3): no lok. Accepted: d.look()","next":"` + skipHint +
				`","accepted":"d.look()","typecheck":"refused","diagnostics":[{"code":"TS2","message":"no lok.","accepted":"d.look()","line":1,"column":3}]}}`},
		{report: Report{Verdict: Refused, Diagnostics: []Diagnostic{{Line: 1, Column: 10, Code: "TS2339", Message: "no analyze.", DidYouMean: "frostline record analyze CAPTURE"}}},
			want: `{"refused":{"error":"type","message":"1 type error, so nothing ran: script.ts(1,10): no analyze. It was removed from Code Mode: ` +
				"run `frostline record analyze CAPTURE` in a shell" + `","next":"` + skipHint +
				`","typecheck":"refused","diagnostics":[{"code":"TS2339","message":"no analyze.","did_you_mean":"frostline record analyze CAPTURE","line":1,"column":10}]}}`},
	} {
		got, err := tc.report.Broker("ts")
		if err != nil || string(got) != tc.want {
			t.Errorf("%s: %s %v", tc.report.Verdict, got, err)
		}
	}
}

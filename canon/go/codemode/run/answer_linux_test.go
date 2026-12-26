//go:build linux

package run

import (
	"encoding/json"
	"fmt"
	"os"
	"slices"
	"strings"
	"testing"

	"frostline/codemode/runjson"
	"frostline/codemode/runverbs"
)

// answerSaid is what the core answers to a tap whose expectation did not come true.
const answerSaid = "expected 'Sent to Ada', the screen says 'Sent to undefined'. Waited 10 s, for the last 9.6 s nothing on the screen moved. " +
	"Screen shows: Sent to undefined | It arrives on Friday."

func answerUnmet() runjson.Object {
	return runjson.Object{"ok": false, "cmd": "tap-label", "error": "expectation", "message": answerSaid, "first_unmet": "visible 'Sent to Ada'",
		"screen": runjson.Object{"labels": []any{"Sent to undefined"}, "diff": runjson.Object{"added": []any{"Sent to undefined"}}}, "closest": []any{"Sent to undefined"}, "still_app_ms": 9600,
		"next": "frostline look", "hint": "see what is on the screen now; what only comes later needs a longer timeout", "png_b64": failuresPNG}
}

// answerDevice answers a tap as said and everything else with ok; its look has one row.
func answerDevice(t *testing.T, tap runjson.Object) *mcpDevice {
	return &mcpDevice{t: t, reply: func(argv []string) runjson.Object {
		switch {
		case slices.Contains(argv, "tap-label") || slices.Contains(argv, "tap"):
			return tap
		case slices.Contains(argv, "look"):
			return runjson.Object{"ok": true, "cmd": "look", "rows": []any{runjson.Object{"ref": "@e1", "label": "Sent to undefined", "role": "text"}}}
		}
		return runjson.Object{"ok": true, "cmd": argv[0]}
	}}
}

const answerFilm = "d.relaunch();\nd.expect({visible: \"For Ada\"});\nd.tap(\"Send\", {expect: {visible: \"Sent to Ada\"}});\n"

// The first line of a failed run says which step failed, where in the script, what was expected and what is there instead; it says each
// once, and the script's output has only what the script printed.
func TestAFailedAnswerBeginsWithTheStep(t *testing.T) {
	out := mcpRun(t, `console.log("before");`+answerFilm, nil, true, answerDevice(t, answerUnmet()))
	const first = `{"message":"Step 3 (line 3) failed: tapped 'Send', ` + answerSaid + `","ok":false,"error":"expectation",` +
		`"failed_call":{"step":3,"line":3,"verb":"tap","target":"Send","ok":false,"ms":`
	line := string(EncodeAnswer(out))
	if !strings.HasPrefix(line, first) {
		t.Fatalf("the answer begins\n%s\nwant\n%s", clipRunes(line, 500), first)
	}
	if strings.Count(line, "Sent to Ada") != 2 { // the line, and first_unmet for programs
		t.Errorf("the expectation stands there %d times: %s", strings.Count(line, "Sent to Ada"), line)
	}
	if out["stdout"] != "before\n" {
		t.Errorf("stdout %q", out["stdout"])
	}
	if calls, _ := runjson.Int(out["calls"]); calls != 3 || len(out["trace"].([]any)) != 3 { //nolint:forcetypeassert // the run's own list
		t.Errorf("calls %v, trace %v", out["calls"], out["trace"])
	}
	paths, _ := out["image_paths"].([]any)
	if len(paths) != 1 || out["image_attached"] != true || strings.Index(line, `"image_paths"`) > strings.Index(line, `"stdout"`) {
		t.Errorf("the picture: %v in %s", paths, line)
	}
	if has(out, "next") || !strings.HasPrefix(runjson.Text(out["hint"]), "the app shows another text") {
		t.Errorf("what to do next: %v, %v", out["next"], out["hint"])
	}
	if !jsonEqual(t, out["screen"], runjson.Object{"labels": []any{"Sent to undefined"}}) || has(out, "image_reasons") || has(out, "rows") {
		t.Errorf("the screen is there twice: %s", line)
	}
	if decoded, ok := runjson.DecodeObject([]byte(line)); !ok || !jsonEqual(t, decoded, out) {
		t.Errorf("the ordered answer is another one: %s", line)
	}
}

// A caller that takes no picture gets its file: the one that the expectation kept, or one of the run's own.
func TestAFailedExpectationNamesItsPicture(t *testing.T) {
	kept := answerUnmet()
	delete(kept, "png_b64")
	kept["screenshot"] = "/run/expect/001-step.png"
	out := mcpRun(t, answerFilm, nil, false, answerDevice(t, kept))
	if !jsonEqual(t, out["image_paths"], []any{"/run/expect/001-step.png"}) {
		t.Errorf("the kept picture: %v", out["image_paths"])
	}
	out = mcpRun(t, answerFilm, nil, false, answerDevice(t, answerUnmet()))
	paths, _ := out["image_paths"].([]any)
	if len(paths) != 1 {
		t.Fatalf("the run's own picture: %v", out["image_paths"])
	}
	if info, err := os.Stat(runjson.Text(paths[0])); err != nil || info.Size() == 0 {
		t.Errorf("%v: %v", paths[0], err)
	}
}

// The line is the script's own, also when it is TypeScript, when a function of the script made the call and when the script printed more
// than the answer holds; a call that the script caught has none.
func TestTheLineOfAFailedCall(t *testing.T) {
	missing := runjson.Object{"ok": false, "cmd": "tap-label", "error": "not-found", "message": "no visible node labelled 'Sned'. Did you mean 'Send'?"}
	broken := runjson.Object{"ok": false, "cmd": "tap-label", "error": "device-failed", "message": "gone"}
	const said = "d.tap: no visible node labelled 'Sned'. Did you mean 'Send'?"
	for name, c := range map[string]struct {
		tap          runjson.Object
		script, want string
	}{
		"a helper":      {missing, "function open(name) {\n  d.tap(name);\n}\nd.look();\nopen(\"Sned\");", "Step 2 (line 2, called from line 5) failed: " + said},
		"much printed":  {missing, "for (let i = 0; i < 90; i++) console.log(\"0123456789012345678901234567890123456789\" + i);\n\nd.tap(\"Sned\")", "Step 1 (line 3) failed: " + said},
		"it was caught": {broken, "try { d.tap(\"Sned\") } catch (e) {}\nd.look();", "Step 1 failed: d.tap: gone"},
	} {
		t.Run(name, func(t *testing.T) {
			out := mcpRun(t, c.script, nil, false, answerDevice(t, c.tap))
			if out["message"] != c.want {
				t.Errorf("message %q, want %q", out["message"], c.want)
			}
			if strings.Contains(runjson.Text(out["stdout"]), "FrostlineError") || strings.Contains(string(EncodeAnswer(out)), "Possibly unhandled") {
				t.Errorf("the error is in the script's output: %s", out["stdout"])
			}
		})
	}
	typed := hdRun(t, hdWorker(t), "// a comment that the compiler drops\n\ninterface A { b: string }\nconst a: A = {b: \"x\"};\nd.tap(a.b);", "ts", 20,
		hdFront(string(runjson.Encode(missing))))
	if !strings.HasPrefix(runjson.Text(typed["message"]), "Step 1 (line 5) failed: d.tap: ") {
		t.Errorf("TypeScript: %q", typed["message"])
	}
}

// An error of the script's own names its line first; the call it follows is the last one that went well.
func TestAnErrorOfTheScriptBeginsWithItsLine(t *testing.T) {
	out := mcpRun(t, "d.look();\nconst last = undefined;\nconsole.log(\"here\");\nlast.name;", nil, false, answerDevice(t, answerUnmet()))
	if out["message"] != "Line 4 failed after step 1: TypeError: cannot read property 'name' of undefined" || out["error"] != "script-error" ||
		out["stdout"] != "here\n" {
		t.Errorf("%s", EncodeAnswer(out))
	}
	if line, _ := runjson.Int(out["line"]); line != 4 {
		t.Errorf("line %v", out["line"])
	}
	out = mcpRun(t, "d.look();\nd.swipe(\"sideways\");", nil, false, answerDevice(t, answerUnmet()))
	if out["error"] != "usage" || !strings.HasPrefix(runjson.Text(out["message"]), "Line 2 failed after step 1: ") {
		t.Errorf("a refused call: %s", EncodeAnswer(out))
	}
	// Refused by the phone's side: that call is a step, and it is the one that failed.
	wrong := runjson.Object{"ok": false, "cmd": "tap-label", "error": "usage", "message": "'Email' is on the screen but is not a text field"}
	out = mcpRun(t, "try { d.tap(\"x\", {count: 99}) } catch (e) {}\nconst fill = (n) => d.tap(n);\nd.look();\nfill(\"Email\");", nil, false, answerDevice(t, wrong))
	call, _ := out["failed_call"].(map[string]any)
	if out["error"] != "usage" || !strings.HasSuffix(runjson.Text(out["message"]), " (line 2, called from line 4) failed: d.tap: 'Email' is on the screen but is not a text field") ||
		call["verb"] != "tap" || fmt.Sprint(call["line"]) != "2" || !strings.HasPrefix(runjson.Text(out["accepted"]), "d.tap(") || !strings.Contains(FormatHuman(out), "\n  Accepted:  d.tap(") {
		t.Errorf("a call that the phone's side refused: %s", EncodeAnswer(out))
	}
}

// What a script throws is told whole, whatever it is: the script's output does not have it, so an answer without it has lost it.
func TestWhatAScriptThrowsIsToldWhole(t *testing.T) {
	for script, want := range map[string]string{
		`throw "3 plants expected, 2 there";`:                                  "Line 1 failed: 3 plants expected, 2 there",
		"d.look();\nthrow new Error(\"plants differ:\\n- Aloe\\n+ Basil\");":   "Line 2 failed after step 1: Error: plants differ:\n- Aloe\n+ Basil",
		`const e = new Error("no plants"); e.name = "PlantsMissing"; throw e;`: "Line 1 failed: PlantsMissing: no plants",
	} {
		if out := mcpRun(t, script, nil, false, answerDevice(t, answerUnmet())); out["message"] != want || out["error"] != "script-error" || out["stdout"] != "" {
			t.Errorf("%s: %s, want %q", script, EncodeAnswer(out), want)
		}
	}
}

// The line is the callback's, not the one of the forEach around it, and in fl.each no line of the script that Frostline makes of a callback.
func TestTheLineOfACallInACallback(t *testing.T) {
	missing := runjson.Object{"ok": false, "cmd": "tap-label", "error": "not-found", "message": "no visible node labelled 'Aloe'"}
	for script, want := range map[string]string{
		"[\"Aloe\"].forEach(\n  name => {\n    d.tap(name);\n  });": "Step 1 (line 3, called from line 2) failed: ",
		`["Aloe"].forEach(name => d.tap(name));`:                    "Step 1 (line 1) failed: ",
		eachCallback + "(d, args) => {\n  d.tap(\"Aloe\");\n}\n);\nreturn JSON.stringify({\"fl.each\": (await __flEach(d, null)) ?? null});": "Step 1 (line 2) failed: ",
	} {
		if out := mcpRun(t, script, nil, false, answerDevice(t, missing)); !strings.HasPrefix(runjson.Text(out["message"]), want) {
			t.Errorf("%s: %q, want %q", script, out["message"], want)
		}
	}
}

// A step has the number of its row in the list of the calls, also when the run was charged for more than the script's own.
func TestAStepHasTheNumberOfItsRow(t *testing.T) {
	missing := runjson.Object{"ok": false, "cmd": "tap-label", "error": "not-found", "message": "no visible node labelled 'Aloe'"}
	out := mcpRun(t, `d.record({during: () => { d.tap("Aloe"); }});`, nil, false, answerDevice(t, missing))
	call, _ := out["failed_call"].(map[string]any)
	if !strings.HasPrefix(runjson.Text(out["message"]), "Step 1 (line 1) failed: d.tap: ") || fmt.Sprint(call["step"]) != "1" || !strings.Contains(FormatHuman(out), "\n    1  d.tap Aloe ") {
		t.Errorf("%s\n%s", EncodeAnswer(out), FormatHuman(out))
	}
}

// Every call is named as a script writes it: a name that no script can write sends an agent to a search.
func TestACallHasTheNameThatAScriptWrites(t *testing.T) {
	for _, path := range runverbs.Methods().Keys() {
		spec, _ := runverbs.Method(path)
		verb := firstOf(spec.Text("direct"), spec.Text("custom"), spec.Text("route"))
		if verb == "frame" || verb == "artifacts" || verb == "machine" { // one verb of several methods, or a refusal in words of its own
			continue
		}
		if got := scriptPath(verb); got != path {
			t.Errorf("d.%s is called d.%s", path, got)
		}
	}
	if got := failedStep(map[string]any{"verb": "inspect"}, "no-session", "inspect failed (no-session)", 1, nil); got != "Step 1 failed: d.status failed (no-session)" {
		t.Error(got)
	}
	if got := failedStep(map[string]any{"verb": "wait"}, "expectation", "stopped waiting for 'Done' after 0.4 s", 1, nil); got != "Step 1 failed: stopped waiting for 'Done' after 0.4 s" {
		t.Error(got)
	}
}

func TestAGoodAnswerSaysSoFirst(t *testing.T) {
	out := mcpRun(t, "d.look();\nd.relaunch();\nreturn \"seen\"", nil, false, answerDevice(t, answerUnmet()))
	line := string(EncodeAnswer(out))
	if !strings.HasPrefix(line, `{"message":"Done: 2 steps in `) || !strings.Contains(line, ` s","ok":true,"stdout":"seen\n",`) {
		t.Fatalf("%s", line)
	}
}

// What to do after an unmet expectation follows from the screen; a way of its own stays.
func TestTheWayOnFromAnUnmetExpectation(t *testing.T) {
	for want, first := range map[string]runjson.Object{
		"the app shows another text":    {"closest": []any{"Sent"}, "still_app_ms": json.Number("0")},
		"the screen stands still":       {"still_app_ms": json.Number("4000")},
		"the screen was still changing": {"still_app_ms": json.Number("200")},
		"the screen is in this answer":  {}, // nobody knows whether it stood still: no word of it
	} {
		for _, look := range []string{"frostline look", "frostline --device post look"} { // as the core says it, without a phone and with one
			result := runjson.Object{"error": "expectation", "screen": runjson.Object{}, "next": look, "hint": "see what is on the screen now; what only comes later needs a longer timeout"}
			screenWay(result, first)
			if has(result, "next") || !strings.HasPrefix(runjson.Text(result["hint"]), want) || !strings.HasSuffix(runjson.Text(result["hint"]), "needs a longer timeout") {
				t.Errorf("%s: %v", want, result)
			}
		}
	}
	own := runjson.Object{"error": "expectation", "screen": runjson.Object{}, "next": "frostline wait Done --timeout 40", "hint": "the slow part is read again in 30 s"}
	screenWay(own, runjson.Object{})
	if own["next"] != "frostline wait Done --timeout 40" {
		t.Errorf("its own way is gone: %v", own)
	}
}

// A label that was not there: the answer has the screen, in the words of d.look, and no command that would fetch it once more. A name that two
// things have keeps its own way, for that answer names no references.
func TestAMissingLabelIsToldWithTheScreen(t *testing.T) {
	missing := runjson.Object{"ok": false, "cmd": "tap-label", "error": "not-found", "message": "no visible node labelled 'Continue'", "next": "frostline --device mine look",
		"hint": "look shows the visible labels; for a label that comes late there is wait, with --timeout", "or": []any{"frostline --device mine wait Continue --timeout 10"}}
	rows := []any{runjson.Object{"label": "3 of 3 bars", "value": "SSID, 3 of 3 bars"}, runjson.Object{"label": "Email", "value": "ada@"}, runjson.Object{"label": "One moment", "c": []any{1, 2}},
		runjson.Object{"label": "One moment"}, runjson.Object{"desc": "UIButton"}, runjson.Object{"label": "On", "value": "On"}, runjson.Object{"label": "Bold", "value": "1", "checked": true}}
	device := &mcpDevice{t: t, reply: func(argv []string) runjson.Object {
		if slices.Contains(argv, "look") {
			return runjson.Object{"ok": true, "cmd": "look", "rows": rows}
		}
		return missing
	}}
	out := mcpRun(t, `d.tap("Continue");`, nil, false, device)
	if !jsonEqual(t, out["screen"], runjson.Object{"labels": []any{"3 of 3 bars", "Email = ada@", "One moment", "UIButton", "On", "Bold = on"}}) || has(out, "rows") {
		t.Errorf("the screen: %s", EncodeAnswer(out))
	}
	if has(out, "next") || has(out, "or") || !strings.HasPrefix(runjson.Text(out["hint"]), "the screen is in this answer") {
		t.Errorf("what to do next: %s", EncodeAnswer(out))
	}
	if shown := FormatHuman(out); !strings.Contains(shown, "\n  Screen shows:  3 of 3 bars | Email = ada@ | One moment") {
		t.Errorf("for a person:\n%s", shown)
	}
	missing["hint"], missing["or"] = "then tap the reference of the one you mean", nil
	if out = mcpRun(t, `d.tap("Continue");`, nil, false, device); out["next"] != "frostline --device mine look" {
		t.Errorf("two of that name: %s", EncodeAnswer(out))
	}
}

// A list that is not the whole screen says so, and the look stays the way on: a label that is not in it may be there all the same.
func TestALongScreenIsNotToldAsTheWhole(t *testing.T) {
	missing := runjson.Object{"ok": false, "cmd": "tap-label", "error": "not-found", "message": "no visible node labelled 'Zoe'", "next": "frostline --device mine look",
		"hint": "look shows the visible labels; for a label that comes late there is wait, with --timeout"}
	for rows, total := range map[int]any{40: nil, 41: 41} {
		screen := make([]any, rows)
		for i := range screen {
			screen[i] = runjson.Object{"label": fmt.Sprint("row ", i)}
		}
		out := mcpRun(t, `d.tap("Zoe");`, nil, false, &mcpDevice{t: t, reply: func(argv []string) runjson.Object {
			if slices.Contains(argv, "look") {
				return runjson.Object{"ok": true, "cmd": "look", "rows": screen}
			}
			return missing
		}})
		seen, _ := out["screen"].(map[string]any)
		if labels, _ := seen["labels"].([]any); len(labels) != 40 || fmt.Sprint(seen["labels_total"]) != fmt.Sprint(total) || has(out, "next") != (total != nil) {
			t.Errorf("%d rows: %s", rows, EncodeAnswer(out))
		}
	}
}

// A page of long texts is over the answer's limit: its screen gets shorter and says so, and neither it nor the calls go away.
func TestAPageOfLongTextsKeepsItsScreen(t *testing.T) {
	unmet := answerUnmet()
	labels := make([]any, 40)
	for i := range labels {
		labels[i] = fmt.Sprintf("%02d %s", i, strings.Repeat("a long text ", 6))
	}
	unmet["screen"] = runjson.Object{"labels": labels}
	out := mcpRun(t, answerFilm, nil, false, answerDevice(t, unmet))
	seen, _ := out["screen"].(map[string]any)
	kept, _ := seen["labels"].([]any)
	trace, _ := out["trace"].([]any)
	if len(kept) < 12 || len(kept) == 40 || fmt.Sprint(seen["labels_total"]) != "40" || len(trace) != 3 || runjson.Size(out) > DefaultOutTokens {
		t.Errorf("%d labels, %d calls: %s", len(kept), len(trace), EncodeAnswer(out))
	}
}

// What a call did before its expectation failed stands in words of its own, and no verb is named twice.
func TestTheWordsOfAStep(t *testing.T) {
	for want, c := range map[string][4]string{
		"Step 2 failed: typed into 'Email', expected 'B'":       {"type", "Email", "expectation", "expected 'B'"},
		"Step 2 failed: typed, expected 'B'":                    {"type", "<focused>", "expectation", "expected 'B'"},
		"Step 2 failed: swiped, expected 'B'":                   {"swipe", "up", "expectation", "expected 'B'"},
		"Step 2 failed: pressed 'home', expected 'B'":           {"key", "home", "expectation", "expected 'B'"},
		"Step 2 failed: started the app again, expected 'B'":    {"relaunch", "", "expectation", "expected 'B'"},
		"Step 2 failed: started the app, expected 'B'":          {"up", "", "expectation", "expected 'B'"},
		"Step 2 failed: after d.device.openUrl, expected 'B'":   {"device_open_url", "", "expectation", "expected 'B'"},
		"Step 2 failed: d.tap needs (x, y), ref, or label":      {"tap", "", "usage", "tap needs (x, y), ref, or label"},
		"Step 2 failed: d.tap refused expect.visibel":           {"tap", "", "usage", "d.tap refused expect.visibel"},
		"Step 2 failed: d.relaunch: no current device session.": {"relaunch", "", "no-session", "no current device session."},
	} {
		if got := failedStep(map[string]any{"verb": c[0], "target": c[1]}, c[2], c[3], 2, nil); got != want {
			t.Errorf("said %q, want %q", got, want)
		}
	}
	if got := stepsText(1, "1240"); got != "Done: 1 step in 1.2 s" {
		t.Error(got)
	}
}

// The calls keep their numbers when the first ones were left out, and their order of fields in the trace too.
func TestTheListOfTheCalls(t *testing.T) {
	out := runjson.Object{"ok": true, "message": "Done", "trace_omitted": json.Number("5"), "trace": []any{map[string]any{"ms": json.Number("20"), "ok": true, "target": "Send", "verb": "tap"}}}
	if shown := FormatHuman(out); !strings.Contains(shown, "\n    6  d.tap Send ") {
		t.Errorf("shown:\n%s", shown)
	}
	if line := string(EncodeAnswer(out)); !strings.Contains(line, `"trace":[{"verb":"tap","target":"Send","ok":true,"ms":20}]`) {
		t.Error(line)
	}
}

// Of two errors that nobody caught the last one ended the run; the one before stays where it was printed.
func TestOnlyTheLastErrorEndedTheRun(t *testing.T) {
	own, died := lastWords("a\n" + diedOf + "Error: one\n\n" + diedOf + "Error: two\n    at <anonymous> (<run>:2:1)\n")
	if !strings.Contains(own, "Error: one") || thrown(died) != "Error: two" {
		t.Errorf("own %q, died %q", own, died)
	}
}

// A plain d.expect hands on what the screen has instead, as a tap with an expectation does; a child of fl.each hands on the rows.
func TestWhatAFailureHandsOn(t *testing.T) {
	out := mcpRun(t, `d.expect({visible: "Sent to Ada"});`, nil, false, &mcpDevice{t: t, reply: func([]string) runjson.Object { return answerUnmet() }})
	if !strings.HasPrefix(runjson.Text(out["hint"]), "the app shows another text") {
		t.Errorf("%s", EncodeAnswer(out))
	}
	result := map[string]any{"error": "not-found", "message": "no 'A'"}
	first := map[string]any{"id": 1, "call": map[string]any{"verb": "tap"}, "rows": []any{map[string]any{"label": "Home"}}}
	(&finished{req: &Request{Each: true}}).failedCall(result, first, nil, "", 1)
	if !has(result, "rows") {
		t.Errorf("a child: %v", result)
	}
}

func TestAPersonReadsTheSameLine(t *testing.T) {
	shown := FormatHuman(mcpRun(t, `console.log("before");`+answerFilm, nil, false, answerDevice(t, answerUnmet())))
	if !strings.HasPrefix(shown, "before\nx Step 3 (line 3) failed: tapped 'Send', "+answerSaid+"\n    1  d.relaunch ") ||
		!strings.Contains(shown, "    3  d.tap Send ") || strings.Count(shown, "FAILED") != 1 || !strings.Contains(shown, "\n  Picture:  /") {
		t.Fatalf("shown:\n%s", shown)
	}
}

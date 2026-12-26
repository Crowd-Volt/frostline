//go:build linux

package run

import (
	"context"
	"os"
	"regexp"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/codemode/runjson"
	"frostline/internal/metrolog"
)

const calmPage = "expected 'Today', the screen has nothing like it. Screen shows: Aloe | Water now"

// sharedLog is metroWrites for a log that phone b shares.
func sharedLog(t *testing.T, was, then string) func(context.Context, string) metrolog.Source {
	t.Helper()
	one := metroWrites(t, was, then)
	return func(ctx context.Context, device string) metrolog.Source {
		source := one(ctx, device)
		source.Phones = []string{"d2", "b"}
		return source
	}
}

// Two phones that show one project have one Metro log. A failed step names an error only when it is its own phone's: by its log, by its
// screen, or by what its app says that it printed. Of any other the answer says whose it may be, and what to do next is about the step.
func TestAFailedStepDoesNotNameTheErrorOfAnotherPhone(t *testing.T) {
	const error1 = " ERROR  [TypeError: x is undefined]\n"
	own := func(context.Context, string) []metrolog.Own {
		return []metrolog.Own{{Message: "TypeError: x is undefined", Place: func(context.Context) (string, string) { return "src/a.ts:21", "go();" }}}
	}
	line := runjson.Object{"message": "[TypeError: x is undefined]", "level": "error"}
	for name, c := range map[string]struct {
		own    func(context.Context, string) []metrolog.Own
		page   string
		at     string
		lines  []any
		logged int
		mine   bool
	}{
		"nobody but the log has it": {nil, "Aloe|Water now", "", nil, 1, false},
		"the phone's own log":       {nil, "Aloe|Water now", "", []any{line}, 1, true},
		"its screen":                {nil, "Aloe|Water now|!|!, x is undefined|x is undefined", "", nil, 0, true},
		"its app":                   {own, "Aloe|Water now", "src/a.ts:21", nil, 0, true},
	} {
		device := answerDevice(t, unmetOn(c.page, calmPage))
		device.own = c.own
		other, looked, logged := device.reply, 0, 0
		device.reply = func(argv []string) runjson.Object {
			if slices.Contains(argv, "look") {
				looked++
			}
			if slices.Contains(argv, "logs") {
				logged++
				return runjson.Object{"ok": true, "lines": c.lines}
			}
			return other(argv)
		}
		out := mcpRunWith(t, "d.tap(\"Water now\", {expect: {visible: \"Today\"}});", device, sharedLog(t, fernLog+fernLog, error1))
		said, _ := out["js_error"].(map[string]any)
		unsure, _ := out["unsure_js_error"].(map[string]any)
		if (said != nil) != c.mine || (unsure != nil) == c.mine || runjson.Text(said["at"]) != c.at {
			t.Errorf("%s: %s", name, EncodeAnswer(out))
		}
		if looked != 1 || logged != c.logged { // the step's own look at the screen, which the failed call has
			t.Errorf("%s: %d looks at the screen, %d at its log", name, looked, logged)
		}
		if hint := runjson.Text(out["hint"]); strings.Contains(hint, "JavaScript error") != c.mine {
			t.Errorf("%s: %s", name, hint)
		}
		if c.mine {
			continue
		}
		if answer := string(EncodeAnswer(out)); !strings.Contains(answer, `,"unsure_js_error":{"why_unsure":"the project's JavaScript log is shared by 2 phones (d2, b), and neither`) || !strings.Contains(answer, `another phone's","message":"TypeError: x is undefined"},"stdout"`) {
			t.Errorf("%s: %s", name, answer)
		}
		if shown := FormatHuman(out); !strings.Contains(shown, "  JavaScript error, not surely of this step:  TypeError: x is undefined (the project's JavaScript log is shared") {
			t.Errorf("for a person: %s", shown)
		}
	}
	// a load of the app by the other phone takes the error away from nobody
	device := answerDevice(t, unmetOn("Aloe|Water now|!, x is undefined", calmPage))
	out := mcpRunWith(t, "d.tap(\"Water now\", {expect: {visible: \"Today\"}});", device, sharedLog(t, fernLog+fernLog, error1+"iOS Bundled 30ms index.ts (1 module)\n"))
	if said, _ := out["js_error"].(map[string]any); said["message"] != "TypeError: x is undefined" {
		t.Errorf("the other phone loaded the app: %s", EncodeAnswer(out))
	}
}

// Where an answer has little room, an error that need not be the cause goes before the step's own words.
func TestAnUnsureErrorGoesBeforeTheStep(t *testing.T) {
	const step = "Step 1 (line 1) failed: expected 'Today', the screen has nothing like it."
	out := CapResult(runjson.Object{"ok": false, "message": step, "hint": "look again", "unsure_js_error": map[string]any{"why_unsure": "it may be another phone's", "message": strings.Repeat("x", 400)}}, 256)
	if out["message"] != step || out["hint"] != "look again" || has(out, "unsure_js_error") {
		t.Errorf("%s", runjson.Encode(out))
	}
}

// Both phones have the same error: this one had it before the script began, and the other one has it while a step fails here. The app says when.
func TestTheSameErrorOnTheOtherPhoneIsNotOfThisStep(t *testing.T) {
	const one = " ERROR  [TypeError: x is undefined]\n"
	anHour := regexp.MustCompile(`^it was there (1h0m|59m5)\d?s before this script began`) // the app is asked a moment after the script began, a longer one on a busy machine
	for _, ago := range []time.Duration{time.Hour, -time.Hour} {
		device := answerDevice(t, unmetOn("Aloe|Water now", calmPage))
		device.own = func(context.Context, string) []metrolog.Own {
			return []metrolog.Own{{When: time.Now().Add(-ago - time.Second/2), Message: "TypeError: x is undefined", Place: func(context.Context) (string, string) { return "src/a.ts:21", "go();" }}}
		}
		out := mcpRunWith(t, "d.tap(\"Water now\", {expect: {visible: \"Today\"}});", device, sharedLog(t, fernLog+one, one))
		unsure, _ := out["unsure_js_error"].(map[string]any)
		if has(out, "js_error") != (ago < 0) || (ago > 0) != (anHour.MatchString(runjson.Text(unsure["why_unsure"])) && unsure["at"] == "src/a.ts:21") {
			t.Errorf("%s ago: %s", ago, EncodeAnswer(out))
		}
	}
}

// An error that stood in the log before the script began is not why its step failed, unless the screen still shows it.
func TestAnErrorFromBeforeTheScriptIsNotCalledItsCause(t *testing.T) {
	tap := "d.tap(\"Water now\", {expect: {visible: \"Today\"}});"
	out := mcpRunWith(t, tap, answerDevice(t, unmetOn("Aloe|Water now", calmPage)), metroWrites(t, fernLog+fernPress+" LOG  mended\n", ""))
	unsure, _ := out["unsure_js_error"].(map[string]any)
	if has(out, "js_error") || unsure["message"] != "TypeError: Cannot read property 'save' of undefined" || !strings.HasSuffix(runjson.Text(unsure["why_unsure"]), "before this script began, and no page of it covers the app: it need not be why this failed") ||
		strings.Contains(runjson.Text(out["hint"]), "JavaScript") {
		t.Errorf("mended since: %s", EncodeAnswer(out))
	}
	out = mcpRunWith(t, tap, answerDevice(t, unmetOn(fernPage, fernSaid)), metroWrites(t, fernLog+fernPress, ""))
	if said, _ := out["js_error"].(map[string]any); said["at"] != "Plant.tsx:20" || has(out, "unsure_js_error") {
		t.Errorf("its page is still open: %s", EncodeAnswer(out))
	}
	// the script says itself that something is wrong: nobody has seen the screen yet, so the phone is asked
	device := answerDevice(t, runjson.Object{"ok": true})
	looked, other := false, device.reply
	device.reply = func(argv []string) runjson.Object {
		if slices.Contains(argv, "look") {
			looked = true
			return runjson.Object{"ok": true, "rows": []any{runjson.Object{"label": "Cannot read property 'save' of undefined"}}}
		}
		return other(argv)
	}
	out = mcpRunWith(t, "throw new Error(\"no plants\");", device, metroWrites(t, fernLog+fernPress, ""))
	if !has(out, "js_error") || !looked {
		t.Errorf("the script's own error: %s", EncodeAnswer(out))
	}
}

// What the app wrote since the script itself opened its project is all of this script. Where the project was open already nothing was loaded, and
// another phone that shows it from the same Metro has not been opened: an error from before the script stays one there.
func TestWhatAScriptOpenedIsItsOwn(t *testing.T) {
	name := t.TempDir() + "/metro.log"
	if err := os.WriteFile(name, []byte(fernLog+fernPress), 0o600); err != nil {
		t.Fatal(err)
	}
	for what, c := range map[string]struct {
		answer runjson.Object
		device string
		own    bool
	}{
		"opened":           {runjson.Object{"ok": true, "metro_log": name}, "ada", true},
		"open already":     {runjson.Object{"ok": true, "already": true, "metro_log": name}, "ada", false},
		"it did not open":  {runjson.Object{"ok": false, "error": "busy"}, "ada", false},
		"on another phone": {runjson.Object{"ok": true, "metro_log": name}, "lin", false},
	} {
		b := consoleBroker(t, name, nil)
		b.markConsole(t.Context(), "ada")
		b.opened(c.device, c.answer)
		if out := b.jsError(t.Context(), unmetOn("Aloe|Water now", calmPage)); has(out, "js_error") != c.own || has(out, "unsure_js_error") == c.own {
			t.Errorf("%s: %v", what, out)
		}
	}
}

// A script comes to its second phone some time after it began, and a busy machine may not answer the first look at all: what was written to the
// log since the script began is not from before it.
func TestALogThatIsLookedAtLate(t *testing.T) {
	const error1 = " ERROR  [TypeError: x is undefined]\n"
	for _, device := range []string{"lin", "ada"} { // ada is the run's own phone, whose first look got no answer
		for _, long := range []bool{false, true} {
			ago, want := time.Duration(0), ""
			if long {
				ago, want = time.Hour, "it was there "
			}
			name := t.TempDir() + "/metro.log"
			b := consoleBroker(t, name, nil)
			if err := os.WriteFile(name, []byte(fernLog+error1), 0o600); err != nil {
				t.Fatal(err)
			}
			if err := os.Chtimes(name, time.Time{}, b.started.Add(time.Second)); err != nil {
				t.Fatal(err)
			}
			b.opts.Console = func(ctx context.Context, _ string) metrolog.Source {
				if until, bounded := ctx.Deadline(); device == "ada" && bounded && time.Until(until) <= markWait {
					return metrolog.Source{}
				}
				return metrolog.Source{Path: name}
			}
			b.opts.Printed = func(context.Context, string) []metrolog.Own {
				return []metrolog.Own{{Message: "TypeError: x is undefined", When: b.started.Add(time.Second - ago), Place: func(context.Context) (string, string) { return "", "" }}}
			}
			b.markConsole(t.Context(), device)
			out := b.jsError(t.Context(), merged(unmetOn("Aloe|Water now", calmPage), map[string]any{"on": device}))
			unsure, _ := out["unsure_js_error"].(map[string]any)
			if has(out, "js_error") != (want == "") || !strings.HasPrefix(runjson.Text(unsure["why_unsure"]), want) {
				t.Errorf("%s, %s ago: %v", device, ago, out)
			}
		}
	}
}

// The app shows the same words for a reason of its own. Where it answers that it printed no such error, they are no sign that it had one.
func TestTheAppsOwnWordsAreNoSignOfAnError(t *testing.T) {
	for name, own := range map[string]func(context.Context, string) []metrolog.Own{
		"it printed none": func(context.Context, string) []metrolog.Own { return []metrolog.Own{} }, "it cannot be asked": nil,
	} {
		device := answerDevice(t, unmetOn("Aloe|Something went wrong|Try again", calmPage))
		device.own = own
		out := mcpRunWith(t, "d.tap(\"Water now\", {expect: {visible: \"Today\"}});", device, sharedLog(t, fernLog+fernLog, " ERROR  [Error: Something went wrong]\n\nCall Stack\n  go (src/b.ts:4:2)\n"))
		if has(out, "unsure_js_error") != (own != nil) || has(out, "js_error") == (own != nil) {
			t.Errorf("%s: %s", name, EncodeAnswer(out))
		}
	}
}

// Both phones have the same words from two places in the project: the answer has the place of the phone that the step was for.
func TestTheSameWordsFromElsewhere(t *testing.T) {
	device := answerDevice(t, unmetOn("Aloe|Water now", calmPage))
	device.own = func(context.Context, string) []metrolog.Own {
		return []metrolog.Own{{Message: "TypeError: x is undefined", Place: func(context.Context) (string, string) { return "src/a.ts:21", "go();" }}}
	}
	log := sharedLog(t, fernLog+fernLog, " ERROR  [TypeError: x is undefined]\n ERROR  [TypeError: x is undefined]\n\nCall Stack\n  go (src/b.ts:4:2)\n")
	out := mcpRunWith(t, "d.tap(\"Water now\", {expect: {visible: \"Today\"}});", device, log)
	if want := (map[string]any{"message": "TypeError: x is undefined", "at": "src/a.ts:21", "code": "go();"}); !jsonEqual(t, out["js_error"], want) {
		t.Errorf("%s", EncodeAnswer(out))
	}
}

// The script's first step waits for the mark, also where the packager's log is slow to be found: else an error of that step stood before it.
func TestTheFirstStepWaitsForTheMark(t *testing.T) {
	name := t.TempDir() + "/metro.log"
	if err := os.WriteFile(name, []byte(fernLog), 0o600); err != nil {
		t.Fatal(err)
	}
	device := answerDevice(t, unmetOn("Aloe|Water now", calmPage))
	other := device.reply
	device.reply = func(argv []string) runjson.Object {
		if slices.Contains(argv, "tap") || slices.Contains(argv, "tap-label") {
			_ = os.WriteFile(name, []byte(fernLog+" ERROR  [TypeError: x is undefined]\n"), 0o600)
		}
		return other(argv)
	}
	out := mcpRunWith(t, "d.tap(\"Water now\", {expect: {visible: \"Today\"}});", device, func(context.Context, string) metrolog.Source {
		time.Sleep(markWait) // no clock of the run's
		return metrolog.Source{Path: name}
	})
	if !has(out, "js_error") {
		t.Errorf("%s", EncodeAnswer(out))
	}
}

// The log is marked before a script's first step on each phone, once, and a delegated run marks none.
func TestTheLogIsMarkedBeforeTheFirstStepOfAPhone(t *testing.T) {
	asked := map[string]int{}
	name := t.TempDir() + "/metro.log"
	if err := os.WriteFile(name, []byte(fernLog), 0o600); err != nil {
		t.Fatal(err)
	}
	b := consoleBroker(t, name, nil)
	console := b.opts.Console
	b.opts.Console = func(ctx context.Context, device string) metrolog.Source {
		asked[device]++
		if device == "lin" {
			return metrolog.Source{Path: name + ".gone"}
		}
		return console(ctx, device)
	}
	for _, call := range []string{`{"op": "device", "args": {"path": "status"}}`, `{"op": "device", "args": {"path": "status"}}`, `{"op": "device", "args": {"path": "status", "device": "lin"}}`} {
		handled(t, b, call)
	}
	if len(b.marks) != 1 || b.marks[name] == nil || b.marks[name].End != int64(len(fernLog)) || asked["ada"] != 1 || asked["lin"] != 1 {
		t.Errorf("the marks %v, asked %v", b.marks, asked)
	}
}

// An error of a promise that nothing waited for has its file and line from the app itself. Where nobody knows them the hint names the words
// and where to begin.
func TestAnErrorOfAPromiseHasItsPlace(t *testing.T) {
	const log = fernLog + " ERROR  [Error: Uncaught (in promise, id: 0): \"TypeError: Cannot read property 'plants' of undefined\"]\n"
	device := answerDevice(t, unmetOn("Aloe|Water now", calmPage))
	asked := ""
	device.own = func(_ context.Context, name string) []metrolog.Own {
		asked = name
		return []metrolog.Own{{Message: "TypeError: another", Place: func(context.Context) (string, string) { return "b.ts:1", "" }},
			{Message: "TypeError: Cannot read property 'plants' of undefined", Place: func(context.Context) (string, string) { return "src/data/plants.ts:39", "" }}}
	}
	tap := "d.tap(\"Water now\", {expect: {visible: \"Today\"}});"
	out := mcpRunWith(t, tap, device, metroWrites(t, fernLog, strings.TrimPrefix(log, fernLog)))
	if want := (map[string]any{"message": "TypeError: Cannot read property 'plants' of undefined", "at": "src/data/plants.ts:39"}); !jsonEqual(t, out["js_error"], want) || asked != "d2" || !strings.Contains(runjson.Text(out["hint"]), "mend it at its place") {
		t.Errorf("%s", EncodeAnswer(out))
	}
	out = mcpRunWith(t, tap, answerDevice(t, unmetOn("Aloe|Water now", calmPage)), metroWrites(t, fernLog, strings.TrimPrefix(log, fernLog)))
	if !strings.HasSuffix(runjson.Text(out["hint"]), "so look for its words in the project, first in what 'Water now' calls, then run this again") {
		t.Errorf("nobody knows the place: %v", out["hint"])
	}
	if hint := errorHint(nil, map[string]any{"verb": "expect", "target": "x"}); strings.Contains(hint, "calls") {
		t.Error(hint)
	}
}

// d.up({project}) of an app that dies at its start: `rn up` says the error in its message and the place in its next step, and the answer of
// the run has both once, in js_error.
func TestAProjectThatDiesAtItsStartIsToldOnce(t *testing.T) {
	answer := func() map[string]any {
		return map[string]any{"error": "js-error", "hint": "mend src/a.ts:21 first; the app then starts again on the same phone",
			"message":  "The app opened and stopped with an error: TypeError: x is undefined, src/a.ts:21. The phone ada stays up.",
			"js_error": map[string]any{"message": "TypeError: x is undefined", "at": "src/a.ts:21", "code": "x.go();"}}
	}
	result := answer()
	if upDied(result); result["message"] != "The app opened and stopped with a JavaScript error. The phone ada stays up." || result["hint"] != "mend it first; the app then starts again on the same phone" {
		t.Errorf("%v", result)
	}
	first := merged(answer(), map[string]any{"id": 1, "call": map[string]any{"verb": "up", "target": "."}})
	whole := merged(answer(), map[string]any{"ok": false})
	(&finished{req: &Request{}}).failedCall(whole, first, nil, "", 1)
	if line := string(EncodeAnswer(whole)); strings.Count(line, "x is undefined") != 1 || strings.Count(line, "src/a.ts:21") != 1 {
		t.Errorf("in the run's answer: %s", line)
	}
	for name, change := range map[string]func(map[string]any){
		"another failure": func(r map[string]any) { r["error"] = "no-metro" }, "no js_error": func(r map[string]any) { delete(r, "js_error") },
		"another error":        func(r map[string]any) { r["js_error"] = map[string]any{"message": "TypeError: y"} },
		"other words":          func(r map[string]any) { r["message"] = "TypeError: x is undefined" },
		"no word of the phone": func(r map[string]any) { r["message"] = "It shows an error: TypeError: x is undefined" },
	} {
		result, same := answer(), answer()
		change(result)
		change(same)
		if upDied(result); !jsonEqual(t, result, same) {
			t.Errorf("%s: %v", name, result)
		}
	}
	b, _, _ := projectBroker(t, nil, runjson.Object{"ok": true, "state": "ready", "metro_log": "/m", "unsure_js_error": map[string]any{"message": "m"}})
	if got := handled(t, b, `{"op": "device", "args": {"path": "up", "options": {"project": "."}}}`); !has(got, "unsure_js_error") || !b.anew["mine"] {
		t.Errorf("reply %s, opened on %v", runjson.Encode(got), b.anew)
	}
}

// d.logs has the rows of both phones and says so; the error is named by the same rule.
func TestTheConsoleSaysWhoSharesIt(t *testing.T) {
	b := consoleBroker(t, "", nil)
	log := metroWrites(t, fernLog+" ERROR  [TypeError: x is undefined]\n", "")
	b.opts.Console = func(ctx context.Context, device string) metrolog.Source {
		source := log(ctx, device)
		source.Phones = []string{"ada", "b"}
		return source
	}
	got := handled(t, b, `{"op": "logs", "args": {"source": "js"}}`)
	if unsure, _ := got["unsure_js_error"].(map[string]any); unsure["message"] != "TypeError: x is undefined" || has(got, "js_error") || !jsonEqual(t, got["console_phones"], []any{"ada", "b"}) {
		t.Errorf("%s", runjson.Encode(got))
	}
	b.opts.Printed = func(context.Context, string) []metrolog.Own {
		return []metrolog.Own{{Message: "TypeError: x is undefined", Place: func(context.Context) (string, string) { return "", "" }}}
	}
	if got = handled(t, b, `{"op": "logs", "args": {"source": "js"}}`); !has(got, "js_error") || has(got, "unsure_js_error") {
		t.Errorf("%s", runjson.Encode(got))
	}
	b.scoped = true // a delegated run has no debugger: its app is not asked
	if _, own := b.phone(t.Context(), "ada", nil); len(own()) != 0 {
		t.Error("the app was asked for a delegated run")
	}
}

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
	"frostline/internal/metrolog"
)

// What the phone and Expo's Metro said on 12-26 (Expo 58, React Native 0.88) after `(undefined as any).save(plant.id)` in a press handler of a
// plain Expo app: its log has no place; the error's page lies over the app's own, and their labels stand mixed. The code lines begin with U+200E.
const (
	fernLog   = "iOS Bundled 30ms index.ts (1 module)\n WARN  SafeAreaView has been deprecated\n"
	fernPress = " ERROR  [TypeError: Cannot read property 'save' of undefined] \n"
	fernPage  = "2:34 AM|Log 1 of 1|Back|Aloe|Uncaught Error|Cannot read property 'save' of undefined|Room|Kitchen|Source|Needs water|Every 14 days|Last watered|\u200e  18 \u00a6    </View>|6 days ago|" +
		"\u200e  19 \u00a6    <View style={styles.action}>|\u200e> 20 \u00a6      <Button title=\"Water now\" onPress={() => { (undefined as any).save(plant.id); }} />|\u200e     \u00a6      ^|Water now|" +
		"Plant.tsx (20:75)|Call Stack|Button.props.onPress|Button.props.onPress, Plant.tsx:20:75|Plant.tsx:20:75|dispatchNativeEvent|dispatchNativeEvent, dispatchNativeEvent.js:45:24|" +
		"dispatchNativeEvent.js:45:24|See 7 more frames|!|!, Cannot read property 'save' of undefined|Dismiss"
	fernSaid = "expected 'Today', the screen has nothing like it. Waited 3 s. Screen shows: 2:34 AM | Log 1 of 1 | Back | Aloe | Uncaught Error | Cannot read property 'save' of undefined (+34 more)"
)

// labelsOf are the labels of a page as the constants above write it: a bar that is part of a label is a broken one there.
func labelsOf(page string) []any {
	labels := []any{}
	for _, label := range strings.Split(page, "|") {
		labels = append(labels, strings.ReplaceAll(label, "\u00a6", "|"))
	}
	return labels
}

// unmetOn is the answer of a tap whose expectation did not come true on such a page.
func unmetOn(page, said string) runjson.Object {
	return runjson.Object{"ok": false, "cmd": "tap-label", "error": "expectation", "message": said, "first_unmet": "visible 'Today'",
		"screen": runjson.Object{"labels": labelsOf(page)}, "closest": []any{}, "still_app_ms": 2000,
		"next": "frostline look", "hint": "see what is on the screen now; what only comes later needs a longer timeout"}
}

// failedWith is the answer of a run whose tap failed so while the app's Metro had written log.
func failedWith(t *testing.T, log string, tap runjson.Object) runjson.Object {
	t.Helper()
	return mcpRunWith(t, "d.tap(\"Water now\", {expect: {visible: \"Today\"}});", answerDevice(t, tap), metroWrites(t, fernLog, strings.TrimPrefix(log, fernLog)))
}

// A failed answer has the app's own JavaScript error once, right behind the line of the step and with its file and line: not in the message
// again, not among the labels of the screen, and the labels of the app stay.
func TestTheAppsErrorStandsOnceBesideTheStep(t *testing.T) {
	out := failedWith(t, fernLog+fernPress, unmetOn(fernPage, fernSaid))
	line := string(EncodeAnswer(out))
	const first = `{"message":"Step 1 (line 1) failed: tapped 'Water now', expected 'Today', the screen has nothing like it. Waited 3 s.",` +
		`"js_error":{"message":"TypeError: Cannot read property 'save' of undefined","at":"Plant.tsx:20",` +
		`"code":"<Button title=\"Water now\" onPress={() => { (undefined as any).save(plant.id); }} />"},"ok":false,"error":"expectation",`
	if !strings.HasPrefix(line, first) {
		t.Errorf("the answer begins\n%s\nwant\n%s", clipRunes(line, 700), first)
	}
	for _, word := range []string{"Cannot read property", "Plant.tsx", "(undefined as any)"} {
		if n := strings.Count(line, word); n != 1 {
			t.Errorf("%q stands there %d times: %s", word, n, line)
		}
	}
	screen, _ := out["screen"].(map[string]any)
	if want := labelsOf("2:34 AM|Log 1 of 1|Back|Aloe|Uncaught Error|Room|Kitchen|Needs water|Every 14 days|Last watered|6 days ago|Water now"); !jsonEqual(t, screen["labels"], want) {
		t.Errorf("the screen %v, want %v", screen["labels"], want)
	}
	if has(out, "next") || !strings.HasPrefix(runjson.Text(out["hint"]), "the app had a JavaScript error (js_error)") {
		t.Errorf("what to do next: %v, %v", out["next"], out["hint"])
	}
	if shown := FormatHuman(out); !strings.Contains(shown, "Waited 3 s.\n  JavaScript error:  TypeError: Cannot read property 'save' of undefined (Plant.tsx:20)\n") ||
		!strings.Contains(shown, "Screen shows:  2:34 AM | Log 1 of 1 | Back | Aloe | Uncaught Error | Room") {
		t.Errorf("for a person:\n%s", shown)
	}
}

// What the phone and Metro said on 12-26 of a plain Expo app whose module read a property of undefined while it was loaded: the page is the red
// one, its lines are cut, and only the frames in the device's own log, whose lines the project's session knows, say where it was.
func TestAnAppThatDiedAtItsStartIsToldWithItsPlace(t *testing.T) {
	const (
		log  = " ERROR  [runtime not ready]: TypeError: Cannot read property 'name' of undefined\n"
		page = "3:05 AM|[runtime not ready]: TypeError: Cannot read property 'name' of undefined|There was a problem running \"fern\".|anonymous|" +
			"anonymous, &platform=ios&dev=true&hot=false&lazy=true&transform.engine=hermes&transform.bytecode=1|&platform=ios&dev=true&hot=false&lazy=true&transform.engine=hermes&transform.bytecode=1|" +
			"Unhandled JS Exception: [runtime not ready]: TypeError: Cannot read property 'name' of undefined|metroRequire|metroRequire, &platform=ios&dev=true&hot=false&lazy=true&transform.engine=hermes&transform.bytecode=1|" +
			"Try again|Dismiss (ESC)|Reload (\u2318R)|Go home|Copy (\u2325\u2318C)|Extra Info (\u2318E)"
		stack = `"stack":["\u003cglobal\u003e (index.bundle:21:63)"]`
	)
	rows := []any{}
	for _, label := range labelsOf(page) {
		rows = append(rows, runjson.Object{"label": label})
	}
	missing := runjson.Object{"ok": false, "cmd": "type", "error": "not-found", "message": "no visible node labelled 'Email address' to type into",
		"hint": "type --into takes a label it prints", "next": "frostline --device d2 look"}
	device := answerDevice(t, missing)
	other := device.reply
	device.reply = func(argv []string) runjson.Object {
		if slices.Contains(argv, "look") {
			return runjson.Object{"ok": true, "cmd": "look", "rows": rows}
		}
		if slices.Contains(argv, "logs") {
			return runjson.Object{"ok": true, "lines": []any{
				runjson.Object{"message": "[runtime not ready]: TypeError: Cannot read property 'name' of undefined", "stack": []any{"<global> (index.bundle:21:63)"}},
				runjson.Object{"message": "TypeError: another one", "at": "other.ts:1"}, runjson.Object{"message": "without a place: TypeError: Cannot read property 'name' of undefined"},
			}}
		}
		return other(argv)
	}
	device.places = func(_ context.Context, name string, lines []byte) []byte {
		if name != "d2" || !strings.Contains(string(lines), stack) {
			t.Errorf("the lines of %s: %s", name, lines)
		}
		return []byte(strings.Replace(string(lines), stack, `"at":"src/data/plants.ts:21","code":"plants.find()!.name;"`, 1))
	}
	name := filepath.Join(t.TempDir(), "metro.log")
	if err := os.WriteFile(name, []byte(log), 0o600); err != nil {
		t.Fatal(err)
	}
	out := mcpRunWith(t, "d.tap(\"Email address\");", device, metroWrites(t, "", log))
	line := string(EncodeAnswer(out))
	const first = `no visible node labelled 'Email address' to type into","js_error":{"message":"TypeError: Cannot read property 'name' of undefined",` +
		`"at":"src/data/plants.ts:21","code":"plants.find()!.name;"},"ok":false,"error":"not-found",`
	if !strings.Contains(line, first) {
		t.Errorf("the answer begins\n%s\nwant\n%s", clipRunes(line, 700), first)
	}
	screen, _ := out["screen"].(map[string]any)
	if want := labelsOf("3:05 AM|There was a problem running \"fern\".|Try again|Go home"); !jsonEqual(t, screen["labels"], want) {
		t.Errorf("the screen %v, want %v", screen["labels"], want)
	}
	if has(out, "next") || !strings.HasPrefix(runjson.Text(out["hint"]), "the app had a JavaScript error (js_error)") {
		t.Errorf("what to do next: %v, %v", out["next"], out["hint"])
	}
	nobody := func() []metrolog.Own { return nil }
	// The same in the answer of d.logs, and nobody is asked for a place that is known or for no error.
	device.places = nil
	b := consoleBroker(t, name, nil)
	b.opts.Places = func(context.Context, string, []byte) []byte {
		return []byte(`{"lines":[{"message":"[runtime not ready]: TypeError: Cannot read property 'name' of undefined","at":"src/data/plants.ts:21"}]}`)
	}
	if got, _ := handled(t, b, `{"op": "logs", "args": {"source": "js"}}`)["js_error"].(map[string]any); got["at"] != "src/data/plants.ts:21" {
		t.Errorf("d.logs: %v", got)
	}
	b.opts.Places = func(context.Context, string, []byte) []byte {
		return []byte(`{"lines":[{"message":"Error: Uncaught (in promise, id: 1): \"no\"","at":"a.ts:7"},{"message":"TypeError: there is no plant","at":"b.ts:4"}]}`)
	}
	if got := b.placed(t.Context(), "d2", map[string]any{"message": "no"}, nobody); got["at"] != "a.ts:7" { // the other one has the word in it
		t.Errorf("the place of another error: %v", got)
	}
	b.opts.Places = func(context.Context, string, []byte) []byte { t.Error("asked for a place"); return nil }
	if got := b.placed(t.Context(), "d2", map[string]any{"message": "TypeError: x", "at": "a.ts:1"}, nobody); got["at"] != "a.ts:1" || b.placed(t.Context(), "d2", nil, nobody) != nil {
		t.Errorf("placed: %v", got)
	}
}

// A label is cut after some words: its end has the beginning of the error then, and enough of it.
func TestACutLabelHasTheBeginningOfTheError(t *testing.T) {
	const (
		text = "TypeError: Cannot read property 'name' of undefined, and what follows of it is as long as a label may be"
		page = "Unhandled JS Exception: [runtime not ready]: TypeError: "
	)
	long, begins := strings.Repeat("The app's own words. ", 4), []rune(metrolog.Bare(text))
	for label, want := range map[string]bool{"!, " + text: true, "!, " + metrolog.Bare(text): true, page + metrolog.Bare(text): true, "Uncaught (in promise, id: 0): \"" + text + "\"": true, text + "\n\nThis error is located at:": true,
		page + string(begins[:24]): true, "!, " + string(begins[:77]): true, "!, Uncaught (in promise, id: 12): \"TypeError: " + string(begins[:35]): true, strings.Repeat("Uncaught ", 9) + "Cannot": false,
		string(begins[:24]): false, page + "Cannot read the file 'name'": false, "Not loaded: " + text: false, long + string(begins[:24]): false, long: false} {
		if metrolog.Labelled(label, text) != want {
			t.Errorf("%q: not %t", label, want)
		}
	}
}

func TestWhatTheErrorsPageAddsAndWhatItDoesNot(t *testing.T) {
	const code = "\u200e> 20 \u00a6 go()|"
	for name, c := range map[string]struct{ log, page, said, at, labels string }{
		"small at the foot of the screen": {fernPress, "Aloe|Copy|!|!, Cannot read property 'save' of undefined", "expected 'Today'. Screen shows: Aloe", "", "Aloe|Copy"},
		"its place is in the log": {" ERROR  [TypeError: Cannot read property 'save' of undefined]\n\nCall Stack\n  go (src/screens/Plant.tsx:20:7)\n",
			"Log 1 of 1|Cannot read property 'save' of undefined|" + code + "Plant.tsx (20:7)|<Plant />", "expected 'Today'. Screen shows: Log 1 of 1", "src/screens/Plant.tsx:20", "Log 1 of 1"},
		"a package's file":                {fernPress, "Log 1 of 1|Cannot read property 'save' of undefined|" + code + "Manager.native.js (20:7)", "expected 'Today'", "", "Log 1 of 1|Manager.native.js (20:7)"},
		"the line twice":                  {fernPress, "Log 1 of 1|Cannot read property 'save' of undefined|\u200e  20 \u00a6 around()|" + code + "Plant.tsx (20:7)", "expected 'Today'", "Plant.tsx:20", "Log 1 of 1"},
		"code of another line":            {fernPress, "Log 1 of 1|Cannot read property 'save' of undefined|" + code + "Plant.tsx (21:7)", "expected 'Today'", "", "Log 1 of 1"},
		"not on the screen":               {fernPress, "Aloe|Copy|!|7 \u00a6 8", "expected 'Today'. Screen shows: Aloe", "", "Aloe|Copy|!|7 \u00a6 8"},
		"a warning at the foot, no error": {" ERROR  Each child in a list should have a unique \"key\" prop.\n", "Aloe|!|!, Each child in a list should have a unique \"key\" prop.", "expected 'Today'. Screen shows: Aloe", "none", "Aloe|!|!, Each child in a list should have a unique \"key\" prop."},
	} {
		out := failedWith(t, fernLog+c.log, unmetOn(c.page, c.said))
		said, told := out["js_error"].(map[string]any)
		if c.at == "none" {
			if told {
				t.Errorf("%s: %v", name, said)
			}
		} else if at := runjson.Text(said["at"]); !told || at != c.at || at == "Plant.tsx:20" && said["code"] != "go()" {
			t.Errorf("%s: %v, want the place %q", name, said, c.at)
		}
		screen, _ := out["screen"].(map[string]any)
		if !jsonEqual(t, screen["labels"], labelsOf(c.labels)) {
			t.Errorf("%s: the screen %v, want %v", name, screen["labels"], labelsOf(c.labels))
		}
		if hint := runjson.Text(out["hint"]); told && strings.Contains(hint, "names a file for it") != (c.at == "") {
			t.Errorf("%s: %s", name, hint)
		}
		if listed := strings.Contains(runjson.Text(out["message"]), "Screen shows"); listed != (name == "not on the screen" || c.at == "none") {
			t.Errorf("%s: %s", name, out["message"])
		}
	}
}

// A label of the app that has the error's words in it is the app's own: what it shows of a request that failed, or any word at all where the
// error's text is short. Only the lines of the error's page go.
func TestTheAppsOwnLabelsStayBesideTheError(t *testing.T) {
	const foot = "|!|!, Network request failed|Network request failed"
	for name, c := range map[string]struct{ log, page, labels string }{
		"no page":            {" ERROR  [TypeError: Network request failed]\n", "Aloe|Not loaded: Network request failed", "Aloe|Not loaded: Network request failed"},
		"its text alone":     {" ERROR  [TypeError: Network request failed]\n", "Aloe|Network request failed", "Aloe|Network request failed"},
		"beside a small one": {" ERROR  [TypeError: Network request failed]\n", "Aloe|Not loaded: Network request failed" + foot, "Aloe|Not loaded: Network request failed"},
		"a short text":       {" ERROR  [Error: no]\n", "Unknown|Water now|Cannot go|!|!, no|no", "Unknown|Water now|Cannot go"},
	} {
		out := failedWith(t, fernLog+c.log, unmetOn(c.page, "expected 'Today'. Screen shows: "+c.page))
		screen, _ := out["screen"].(map[string]any)
		if !has(out, "js_error") || !jsonEqual(t, screen["labels"], labelsOf(c.labels)) {
			t.Errorf("%s: %v, want %v", name, screen["labels"], labelsOf(c.labels))
		}
		if listed := strings.Contains(runjson.Text(out["message"]), "Screen shows"); listed != (c.page == c.labels) {
			t.Errorf("%s: %s", name, out["message"])
		}
	}
}

// A script may drive more than one phone: the answer has the error and the screen of the one that the failed call was for.
func TestTheErrorIsOfThePhoneThatTheStepWasFor(t *testing.T) {
	gone := runjson.Object{"ok": false, "cmd": "tap-label", "error": "not-found", "message": "no visible node labelled 'Water now'"}
	device := answerDevice(t, gone)
	device.other = func(argv []string) runjson.Object {
		switch {
		case slices.Contains(argv, "look"):
			return runjson.Object{"ok": true, "cmd": "look", "rows": []any{runjson.Object{"label": "the page of " + argv[2]}}}
		case slices.Contains(argv, "list"):
			return runjson.Object{"ok": true, "cmd": "device list", "devices": []any{runjson.Object{"device": "d2"}, runjson.Object{"device": "b"}, runjson.Object{"device": "calm"}}}
		}
		return gone
	}
	for call, want := range map[string][2]string{
		`d.on("b").tap("Water now");`:    {"TypeError: of phone b", "the page of b"},
		`d.on("calm").tap("Water now");`: {"", "the page of calm"},
		`d.tap("Water now");`:            {"TypeError: of the first phone", "Sent to undefined"},
	} {
		logs := map[string]func(context.Context, string) metrolog.Source{"calm": metroWrites(t, fernLog, "")}
		for phone, name := range map[string]string{"d2": "the first phone", "b": "phone b"} {
			logs[phone] = metroWrites(t, fernLog, " ERROR  [TypeError: of "+name+"]\n")
		}
		out := mcpRunWith(t, call, device, func(ctx context.Context, phone string) metrolog.Source { return logs[phone](ctx, phone) })
		said, _ := out["js_error"].(map[string]any)
		screen, _ := out["screen"].(map[string]any)
		if runjson.Text(said["message"]) != want[0] || !jsonEqual(t, screen["labels"], []any{want[1]}) || has(out, "on") {
			t.Errorf("%s: %s", call, EncodeAnswer(out))
		}
	}
}

// Expo looks up the place of an error before it writes it: a step that fails in the same moment waits for the line when the screen has the
// error already, and only then.
func TestAnErrorThatIsWrittenLaterIsWaitedFor(t *testing.T) {
	name := filepath.Join(t.TempDir(), "metro.log")
	if err := os.WriteFile(name, []byte(fernLog), 0o600); err != nil {
		t.Fatal(err)
	}
	b := consoleBroker(t, name, nil)
	begun := time.Now()
	if got := b.jsError(t.Context(), nil); len(got) != 0 || time.Since(begun) > jsErrorLate/2 {
		t.Errorf("no error on the screen: %v after %v", got, time.Since(begun))
	}
	go func() {
		time.Sleep(3 * jsErrorPoll)
		_ = os.WriteFile(name, []byte(fernLog+fernPress), 0o600)
	}()
	if got, _ := b.jsError(t.Context(), unmetOn(fernPage, ""))["js_error"].(map[string]any); got["message"] != "TypeError: Cannot read property 'save' of undefined" {
		t.Errorf("an error that came later: %v", got)
	}
	for _, first := range []runjson.Object{unmetOn(fernPage, ""), {"rows": []any{runjson.Object{"label": "Log 2 of 3"}}}} {
		if !errorPageOpen(first) {
			t.Errorf("no page of an error: %v", first)
		}
	}
	if errorPageOpen(unmetOn("Aloe|Log 1 of 1 plant", "")) || errorPageOpen(nil) {
		t.Error("a page of the app is taken for the page of an error")
	}
}

// The screen may say what went wrong better than an error that the app printed: then the hint is about the screen.
func TestTheHintIsAboutWhatTheAppShowsInstead(t *testing.T) {
	near := unmetOn("Tody|Aloe", "expected 'Today', the screen says 'Tody'")
	near["closest"] = []any{"Tody"}
	out := failedWith(t, fernLog+fernPress, near)
	if !strings.HasPrefix(runjson.Text(out["hint"]), "the app shows another text") || !has(out, "js_error") {
		t.Errorf("%s", EncodeAnswer(out))
	}
	many := unmetOn(strings.Repeat("Aloe|", 50)+"Basil", "expected 'Today'")
	many["screen"] = runjson.Object{"labels": labelsOf("Aloe|Basil"), "labels_total": 51}
	if out = failedWith(t, fernLog+fernPress, many); has(out, "next") || !strings.Contains(runjson.Text(out["hint"]), "js_error") {
		t.Errorf("a look has nothing to add to the error: %s", EncodeAnswer(out))
	}
}

// d.up({project}) of an app that dies of an error at its start answers "ready"; the script reads the error there too.
func TestAProjectThatDiesAtItsStartSaysSo(t *testing.T) {
	died := map[string]any{"message": "TypeError: Cannot read property 'load' of undefined", "at": "src/app/_layout.tsx:8"}
	b, _, _ := projectBroker(t, nil, runjson.Object{"ok": true, "state": "ready", "js_error": died})
	if got := handled(t, b, `{"op": "device", "args": {"path": "up", "options": {"project": "."}}}`); !jsonEqual(t, got["js_error"], died) {
		t.Errorf("reply %s", runjson.Encode(got))
	}
}

func TestTheOrderOfAnErrorsFieldsIsTheOneItIsReadIn(t *testing.T) {
	line := string(EncodeAnswer(runjson.Object{"ok": false, "message": "m", "js_error": map[string]any{"code": "c", "at": "a", "message": "e"}}))
	if line != `{"message":"m","js_error":{"message":"e","at":"a","code":"c"},"ok":false}` || slices.Contains(answerLast, "js_error") {
		t.Error(line)
	}
}

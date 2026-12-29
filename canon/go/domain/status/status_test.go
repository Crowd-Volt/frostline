package status

import (
	"encoding/json"
	"fmt"
	"strings"
	"testing"
	"unicode"
)

func TestTruthyIsPythonTruthiness(t *testing.T) {
	for raw, want := range map[string]bool{
		"": false, "null": false, "false": false, `""`: false, "[]": false, "{}": false, "0": false, "0.0": false, "[\n]": false,
		"true": true, `"x"`: true, "1": true, "-0.5": true, "[0]": true, `{"a":null}`: true,
	} {
		if got := truthy(json.RawMessage(raw)); got != want {
			t.Errorf("%q: %v", raw, got)
		}
	}
}

func TestRoundIsPythonRound(t *testing.T) {
	for _, tc := range []struct {
		x    float64
		d    int
		want float64
	}{{0.125, 2, 0.12}, {0.375, 2, 0.38}, {2.675, 2, 2.67}, {1.25, 1, 1.2}, {2.5, 0, 2}, {0.45, 1, 0.5}, {-1.25, 1, -1.2}} {
		if got := Round(tc.x, tc.d); got != tc.want {
			t.Errorf("round(%v, %d) = %v, want %v", tc.x, tc.d, got, tc.want)
		}
	}
}

// A record with a field type the kit never writes is refused whole, never partly reported.
func TestParseSessionRefusesForeignShapes(t *testing.T) {
	for _, raw := range []string{`{"id":"s","state":"ready","variant":7}`, `{"id":"s","state":"ready","supervisor_pid":-1}`,
		`{"state":"ready"}`, `{"id":"s"}`, `{"id":"s","state":"ready","app":[1]}`, `[]`} {
		if _, err := ParseSession([]byte(raw)); err == nil {
			t.Errorf("%s parsed", raw)
		}
	}
}

func TestPyFloatIsPythonRepr(t *testing.T) {
	for f, want := range map[float64]string{5: "5.0", 0.1: "0.1", 1e16: "1e+16", 1e15: "1000000000000000.0", 1234567: "1234567.0",
		1e-5: "1e-05", 0.0001: "0.0001", -2.5: "-2.5", 1.5e300: "1.5e+300"} {
		if got := pyFloat(f); got != want {
			t.Errorf("%v: %q, want %q", f, got, want)
		}
	}
}

// MEASURED 12-23: every phone of a machine ran without its shared cache, and `status` said nothing about it to a person.
func TestHumanLinesNameACacheNoLaunchTakes(t *testing.T) {
	answer := `{"ok":true,"state":"ready","session":"s","uptime_s":1,"shared_cache":{"background":"done","admitted_key":"k1","ready":%s,` +
		`"note":"launches run without it","next":"frostline setup"%s}}`
	for _, c := range []struct {
		ready, refused string
		want           bool
	}{{"false", `,"refused":{"device":"one"}`, true}, {"true", "", false}} {
		text := strings.Join(HumanLines(UnicodeMarks, []byte(fmt.Sprintf(answer, c.ready, c.refused))), "\n")
		if got := strings.Contains(text, "launches run without it") && strings.Contains(text, "Next  frostline setup"); got != c.want {
			t.Errorf("refused %q: %q", c.refused, text)
		}
	}
}

// A stored copy of iOS that did not pass its check is root's to remove: status says so to a person, with the command that asks for it.
func TestHumanLinesNameAStoredCopyThatDidNotPass(t *testing.T) {
	answer := `{"ok":true,"state":"ready","session":"s","uptime_s":1,"stored_views":{"views":["ab"],"note":"A stored copy of iOS did not pass",` +
		`"next":"frostline gc"}}`
	if text := strings.Join(HumanLines(UnicodeMarks, []byte(answer)), "\n"); !strings.Contains(text, "A stored copy of iOS did not pass") ||
		!strings.Contains(text, "Next  frostline gc") {
		t.Errorf("%q", text)
	}
}

// Every value HumanLines prints is stripped of terminal controls and escape sequences, per value: guest text (a
// launch's log lines in reason, a plist's URL schemes, an app's log tail) cannot move the cursor, set the title, write
// the clipboard (OSC 52) or start a line of its own (REVIEW-1596 S1, S2).
func TestHumanLinesPrintNoControlCharacters(t *testing.T) {
	const evil = "a\x1b]52;c;cHduZWQ=\a\x1b[2J\x1b[H\r\n\x07\x00\u009b31m\u009d0;t\u009cz\u202egnp.exe\u2066x\u2069\u200f\u202a"
	q, _ := json.Marshal(evil)
	v := string(q)
	answers := []string{
		`{"ok":true,"state":"ready","session":` + v + `,"uptime_s":1,"remaining_s":5,"profile":` + v +
			`,"device_type":{"name":` + v + `,"points":[1,2]},"label":` + v + `,"device":` + v +
			`,"frame_budget":{"active":true,"throttled_ms":5},"shared_cache":{"background":"failed","ready":false,"note":` + v +
			`,"next":` + v + `},"stored_views":{"note":` + v + `,"next":` + v + `},"url_schemes":[` + v + `],"fixture_routes":[` + v + `],"effect":{"screen_may_be_stale":true,"note":` +
			v + `,"check":` + v + `}}`,
		`{"ok":true,"state":"ended","session":` + v + `,"app_gone":` + v + `,"next":` + v + `,"app_exit":{"observed_at":` + v +
			`,"exit_signal":` + v + `,"log_tail":[` + v + `,` + v + `]}}`,
		`{"ok":true,"state":"ended","session":` + v + `,"server_died":` + v + `,"next":` + v + `,"app_exit":{"exit_status":3}}`,
		`{"ok":true,"state":"failed","session":` + v + `,"reason":` + v + `}`,
		`{"ok":true,"state":` + v + `,"session":` + v + `}`,
	}
	for _, marks := range []Marks{UnicodeMarks, ASCIIMarks} {
		for _, a := range answers {
			lines := HumanLines(marks, []byte(a))
			if len(lines) == 0 {
				t.Fatalf("no lines for %s", a)
			}
			for _, l := range lines {
				if i := strings.IndexFunc(l, controlOrBidi); i >= 0 {
					t.Errorf("control %q in %q", l[i:i+1], l)
				}
			}
		}
	}
	if s := Sentence(evil); strings.IndexFunc(s, controlOrBidi) >= 0 {
		t.Errorf("sentence %q", s)
	}
}

// C and POSIX print Unicode marks whatever is installed (Python coerces them to C.UTF-8); a UTF-8 codeset does too.
func TestMarksForCoercedLocales(t *testing.T) {
	all := func(string) bool { return true }
	for loc, want := range map[string]Marks{"": UnicodeMarks, "C": UnicodeMarks, "POSIX": UnicodeMarks, "C@x": UnicodeMarks,
		"en_US.UTF-8": UnicodeMarks, "en_US.utf8@euro": UnicodeMarks, "en_US": ASCIIMarks, "en_US.ISO-8859-1": ASCIIMarks} {
		if got := MarksFor(loc, all); got != want {
			t.Errorf("%q: %+v", loc, got)
		}
	}
	if NormalizeCodeset("ISO-8859-1") != "iso88591" || NormalizeCodeset("UTF-8") != "utf8" || NormalizeCodeset("8859_1") != "iso88591" {
		t.Error("codeset normalization")
	}
}

// controlOrBidi is a terminal control or a character that reorders the text around it (an override, embedding or
// isolate), which could make a value read as something else. The plain marks LRM and RLM (U+200E, U+200F) are not
// escaped, so right-to-left text prints as Python prints it.
func controlOrBidi(r rune) bool {
	return unicode.IsControl(r) || r >= 0x202a && r <= 0x202e || r >= 0x2066 && r <= 0x2069
}

func TestHumanStatusNamesTheLeanProfileOnly(t *testing.T) {
	t.Parallel()
	line := func(profile string) string {
		answer := `{"state":"ready","session":"x","uptime_s":5,"remaining_s":60,"profile":"` + profile + `"}`
		return strings.Join(HumanLines(UnicodeMarks, []byte(answer)), " ")
	}
	if strings.Contains(line("warm"), "lean") || !strings.Contains(line("lean"), "lean profile") {
		t.Fatalf("warm: %q lean: %q", line("warm"), line("lean"))
	}
}

// A device on another iOS than the default one says which; one on the default iOS says nothing of it.
func TestHumanStatusNamesAnotherIOS(t *testing.T) {
	t.Parallel()
	for variant, want := range map[string]string{"lean+runtime.ios-99.0-99Z99-arm64": ", iOS 99.0, up 5 s", "lean": ""} {
		answer := `{"state":"ready","session":"x","uptime_s":5,"remaining_s":60,"variant":"` + variant + `"}`
		line := strings.Join(HumanLines(UnicodeMarks, []byte(answer)), " ")
		if want == "" && strings.Contains(line, "iOS") || !strings.Contains(line, want) {
			t.Fatalf("%s: %q", variant, line)
		}
	}
}

// A device whose pushes land at once says so, in JSON and to a person; no other device does.
func TestStatusNamesInstantNavigation(t *testing.T) {
	t.Parallel()
	for variant, want := range map[string]bool{"lean+instantnav": true, "lean": false, "instantnavx": false} {
		s, err := ParseSession([]byte(`{"id":"s1","state":"ready","boot_id":"b","supervisor_pid":7,"t_up":10,"variant":"` + variant + `"}`))
		if err != nil {
			t.Fatal(err)
		}
		body, err := json.Marshal(Build(&Inputs{Session: s, Liveness: Liveness{BootID: "b", Runs: true}, Device: "c1", Now: 20}))
		if err != nil {
			t.Fatal(err)
		}
		line := strings.Join(HumanLines(UnicodeMarks, body), " ")
		if strings.Contains(string(body), `"navigation":"instant: `) != want || strings.Contains(line, "instant navigation") != want {
			t.Fatalf("%s: %s\n%s", variant, body, line)
		}
	}
}

// The lab 9 run of #2297: a launch refused at the box's cap was failed with failure_kind slots and the step that frees a
// slot, and status showed neither (failure_kind null).
func TestAFailedLaunchSaysWhatFailedAndWhatToDo(t *testing.T) {
	t.Parallel()
	answer := func(state string) map[string]json.RawMessage {
		raw := `{"id":"s1","state":"` + state + `","supervisor_pid":0,"t_up":10,"reason":"this box already runs 4 devices",` +
			`"failure_kind":"slots","failure_next":"frostline team ls --devices","failure_hint":"who holds one","failure_or":["frostline device list"]}`
		s, err := ParseSession([]byte(raw))
		if err != nil {
			t.Fatal(err)
		}
		body, err := json.Marshal(Build(&Inputs{Session: s, Device: "c1", Now: 20}))
		if err != nil {
			t.Fatal(err)
		}
		var out map[string]json.RawMessage
		if err := json.Unmarshal(body, &out); err != nil {
			t.Fatal(err)
		}
		return out
	}
	failed := answer("failed")
	if string(failed["failure_kind"]) != `"slots"` || string(failed["next"]) != `"frostline team ls --devices"` {
		t.Fatalf("failed: failure_kind %s next %s", failed["failure_kind"], failed["next"])
	}
	lines := strings.Join(HumanLines(UnicodeMarks, mustJSON(t, failed)), "\n")
	if !strings.Contains(lines, "failed: this box already runs 4 devices.") ||
		!strings.Contains(lines, "  Next  frostline team ls --devices\n  Or    frostline device list\n  Hint  who holds one") {
		t.Fatalf("human: %q", lines)
	}
	for _, state := range []string{"ready", "ended"} { // a kind left in a record that did not fail is not this answer's
		if got := answer(state); got["failure_kind"] != nil || got["next"] != nil {
			t.Fatalf("%s: failure_kind %s next %s", state, got["failure_kind"], got["next"])
		}
	}
}

func mustJSON(t *testing.T, v any) []byte {
	t.Helper()
	b, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	return b
}

func TestASentenceBeginsWithACapitalButForApplesNames(t *testing.T) {
	t.Parallel()
	for in, want := range map[string]string{"iOS 27.2 is not set up": "iOS 27.2 is not set up.", "iPhone": "iPhone.", "no app": "No app.", "x": "X."} {
		if got := Sentence(in); got != want {
			t.Fatalf("%q: %q", in, got)
		}
	}
}

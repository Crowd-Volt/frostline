package logs

import (
	_ "embed"
	"encoding/json"
	"slices"
	"strings"
	"testing"
)

// The up line quotes the app's name as shlex.quote does: a display name from the app's own Info.plist never runs when pasted.
func TestTheUpLineQuotesTheAppNameForAShell(t *testing.T) {
	t.Parallel()
	for display, want := range map[string]string{
		"Hello":      "frostline up Hello",
		"Hello App":  "frostline up 'Hello App'",
		"$(id)":      "frostline up '$(id)'",
		"a`id`b":     "frostline up 'a`id`b'",
		"x; id #":    "frostline up 'x; id #'",
		"it's":       `frostline up 'it'"'"'s'`,
		"Hi \"there": `frostline up 'Hi "there'`,
	} {
		raw, _ := json.Marshal(map[string]any{"state": "ended", "reason": "down", "app": map[string]string{"display": display}})
		_, fields := NoSession(raw, "ended", false, "")
		next := ""
		for _, f := range fields {
			if f.Key == "next" {
				_ = json.Unmarshal(f.Value, &next)
			}
		}
		if next != want {
			t.Errorf("display %q: next %q, want %q", display, next, want)
		}
	}
}

// last_session is one JSON object of what the record holds, its keys in the order the answer lists them.
func TestTheLastSessionIsAnObjectOfWhatTheRecordHolds(t *testing.T) {
	t.Parallel()
	raw := []byte(`{"id":"s1","state":"ended","reason":"down","run":"r1","app":{"display":"Hello"}}`)
	_, fields := NoSession(raw, "ended", false, "")
	for _, f := range fields {
		if f.Key != "last_session" {
			continue
		}
		if want := `{"session":"s1","app":"Hello","state":"ended","reason":"down","run":"r1"}`; string(f.Value) != want {
			t.Fatalf("last_session %s, want %s", f.Value, want)
		}
		return
	}
	t.Fatalf("no last_session in %v", fields)
}

// Why nothing runs on the phone of the call is answered with the start of its app on that phone, and never says that a command of the reader's
// ended it: another one's `down` ends a session too.
func TestAnEndedSessionsNextStepNamesThePhone(t *testing.T) {
	t.Parallel()
	for name, record := range map[string]string{
		"down":     `{"state":"ended","reason":"down","app":{"display":"Hello"}}`,
		"minutes":  `{"state":"ended","reason":"app bound reached","app_seconds":1800,"app":{"display":"Hello"}}`,
		"its lost": `{"state":"ready","app":{"display":"Hello"}}`,
	} {
		var facts struct {
			State string `json:"state"`
		}
		_ = json.Unmarshal([]byte(record), &facts)
		message, fields := NoSession([]byte(record), facts.State, false, "d1")
		next := ""
		for _, f := range fields {
			if f.Key == "next" {
				_ = json.Unmarshal(f.Value, &next)
			}
		}
		if !strings.HasPrefix(next, "frostline --device d1 up Hello") || strings.Contains(message, "frostline down") {
			t.Errorf("%s: %q, next %q", name, message, next)
		}
	}
}

// After a `down` the pool may start its next phone under the device's name. Nobody's app starts on it: a call says that nothing runs, and does
// not send its reader to wait for it. Once an `up` has taken it, it is that app's start.
func TestASpareNobodyTookIsNoStartOfAnApp(t *testing.T) {
	t.Parallel()
	for record, want := range map[string][2]string{
		`{"state":"standby","standby":{"pool":true}}`:                                              {"standby", "no app is running: the phone here is a spare that the next up takes"},
		`{"state":"launching","standby":{"pool":true,"claimed_at":0}}`:                             {"standby", "no app is running: the phone here is a spare that the next up takes"},
		`{"state":"launching","standby":{"pool":true,"claimed_at":5.5},"app":{"display":"Hello"}}`: {"starting", "the start of Hello is not done yet (state launching)"},
		`{"state":"launching","standby":false,"app":{"display":"Hello"}}`:                          {"starting", "the start of Hello is not done yet (state launching)"},
		`{"state":"ended","reason":"down","standby":{"claimed_at":0},"app":{"display":"Hello"}}`:   {"down", "no app is running: Hello was stopped (down)"},
	} {
		var facts struct {
			State string `json:"state"`
		}
		_ = json.Unmarshal([]byte(record), &facts)
		message, fields := NoSession([]byte(record), facts.State, true, "d1")
		said := map[string]string{}
		for _, f := range fields {
			var text string
			if json.Unmarshal(f.Value, &text) == nil {
				said[f.Key] = text
			}
		}
		if message != want[1] || said["why"] != want[0] || want[0] == "standby" && said["next"] != "frostline app list" {
			t.Errorf("%s: %q, %v", record, message, said)
		}
	}
}

// The spare is kept for a while and then ends by itself. The record is its own, with the app it was started with: nobody's session of that app ended
// then, and no launch of it failed.
func TestASpareThatEndedIsNoSessionOfItsApp(t *testing.T) {
	t.Parallel()
	for _, c := range []struct {
		record, state, want string
	}{
		{`{"state":"ended","reason":"standby idle expiry","ended":1798182415,"standby":{"pool":true},"app":{"display":"Hello"}}`, "ended", "standby"},
		{`{"state":"failed","reason":"the standby launch ended before it was ready","standby":{"pool":true},"app":{"display":"Hello"}}`, "failed", "standby"},
		{`{"state":"standby","standby":{"pool":true},"app":{"display":"Hello"}}`, "standby", "standby"},
		{`{"state":"ended","reason":"app exited","app_exit":{"pid":7},"standby":{"pool":true,"claimed_at":5.5},"app":{"display":"Hello"}}`, "ended", "app-ended"},
		{`{"state":"failed","reason":"no first UI","standby":{"pool":true,"claimed_at":5.5},"app":{"display":"Hello"}}`, "failed", "launch-failed"},
	} {
		message, fields := NoSession([]byte(c.record), c.state, false, "d1")
		why := ""
		for _, f := range fields {
			if f.Key == "why" {
				_ = json.Unmarshal(f.Value, &why)
			}
		}
		if why != c.want || (c.want == "standby") != (message == "no app is running: the spare phone that was kept here for the next up has ended") {
			t.Errorf("%s: %s, %q", c.record, why, message)
		}
	}
}

// A device whose supervisor lives but is not ready is waited for; only a relaunch that nobody finishes is run again. None of them is answered
// with an `up`: the device has its app.
func TestADeviceThatIsNotReadyYetNamesWhatEndsTheWait(t *testing.T) {
	t.Parallel()
	const wait, again = "frostline --device d1 wait --for ready", "frostline --device d1 relaunch"
	for record, want := range map[string][3]string{
		`{"state":"relaunching"}`:                                 {"relaunching", wait, "the device is relaunching"},
		`{"state":"relaunching","relaunch_abandoned":null}`:       {"relaunching", wait, "the device is relaunching"},
		`{"state":"relaunching","relaunch_abandoned":{"t0":5.0}}`: {"relaunch-abandoned", again, "the device relaunch was abandoned; nothing is finishing it"},
		`{"state":"launching","app":{"display":"Hello"}}`:         {"starting", wait, "the start of Hello is not done yet (state launching)"},
		`{"state":"booting"}`:                                     {"starting", wait, "the start of the app is not done yet (state booting)"},
		`{"state":"ready"}`:                                       {"", wait, "the device was not ready a moment ago"}, // ready since the look that refused the call
	} {
		var facts struct{ State string }
		_ = json.Unmarshal([]byte(record), &facts)
		message, fields := NoSession([]byte(record), facts.State, true, "d1")
		got := map[string]string{}
		for _, f := range fields {
			var text string
			if json.Unmarshal(f.Value, &text) == nil {
				got[f.Key] = text
			}
		}
		if got["why"] != want[0] || got["next"] != want[1] || message != want[2] {
			t.Errorf("%s: %q %v", record, message, got)
		}
	}
}

//go:embed testdata/after-its-app.json
var afterItsApp []byte

// A device whose app had ended by itself, and that was put away because nobody started the app again, is told so: how the app ended,
// when, and how long after it. It read "because its --minutes ran out" hours before they had. Python reads the same table
// (stack/tools/tests/test_session_end_reason.py).
func TestADevicePutAwayAfterItsAppSaysHowTheAppEnded(t *testing.T) {
	t.Parallel()
	var table struct {
		Cases []struct {
			Name    string          `json:"name"`
			Device  string          `json:"device"`
			Message string          `json:"message"`
			Next    string          `json:"next"`
			Hint    string          `json:"hint"`
			Record  json.RawMessage `json:"record"`
			Or      []string        `json:"or"`
		} `json:"cases"`
	}
	if err := json.Unmarshal(afterItsApp, &table); err != nil || len(table.Cases) == 0 {
		t.Fatalf("table: %v", err)
	}
	for _, c := range table.Cases {
		message, fields := NoSession(c.Record, "ended", false, c.Device)
		said, or := map[string]string{}, []string(nil)
		for _, f := range fields {
			var text string
			if json.Unmarshal(f.Value, &text) == nil {
				said[f.Key] = text
			}
			if f.Key == "or" {
				_ = json.Unmarshal(f.Value, &or)
			}
		}
		if message != c.Message {
			t.Errorf("%s: %q, want %q", c.Name, message, c.Message)
		}
		if said["why"] != "app-ended" || said["next"] != c.Next || said["hint"] != c.Hint || !slices.Equal(or, c.Or) {
			t.Errorf("%s: %v or %q, want app-ended and %q, %q, %q", c.Name, said, or, c.Next, c.Hint, c.Or)
		}
	}
	// the limit is still the limit
	if message, _ := NoSession([]byte(`{"reason":"app bound reached","app_seconds":600,"app_exit":{"pid":7}}`), "ended", false, ""); !strings.Contains(message, "its --minutes (10) ran out") {
		t.Errorf("a session that ran out says %q", message)
	}
}

// Every step that starts the app again starts it on the iOS it ran.
func TestTheUpNamesTheIOSOfThePhone(t *testing.T) {
	t.Parallel()
	const up = "frostline --device d1 up Hello --runtime 27.2"
	for name, c := range map[string]struct{ state, reason, more, next, or string }{
		"down":    {state: "ended", reason: "down", next: up},
		"minutes": {state: "ended", reason: "app bound reached", more: `,"app_seconds":3600`, next: up + " --minutes 120"},
		"its app": {state: "ended", reason: "app exited", more: `,"app_exit":{"pid":7}`, next: "frostline --device d1 autopsy", or: up},
		"failed":  {state: "failed", next: "frostline --device d1 autopsy", or: up},
		"ended":   {state: "ended", next: "frostline --device d1 autopsy", or: up},
		"orphan":  {state: "ready", next: up},
	} {
		raw := []byte(`{"state":"` + c.state + `","reason":"` + c.reason + `","variant":"device+runtime.ios-27.2-24B8117-arm64","app":{"display":"Hello"}` + c.more + `}`)
		_, fields := NoSession(raw, c.state, false, "d1")
		next, or := "", []string(nil)
		for _, f := range fields {
			switch f.Key {
			case "next":
				_ = json.Unmarshal(f.Value, &next)
			case "or":
				_ = json.Unmarshal(f.Value, &or)
			}
		}
		if next != c.next || strings.Join(or, "|") != c.or {
			t.Errorf("%s: %q or %q, want %q or %q", name, next, or, c.next, c.or)
		}
	}
}

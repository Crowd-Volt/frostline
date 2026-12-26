package logs

import (
	"encoding/json"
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

package logs

import (
	"encoding/json"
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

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

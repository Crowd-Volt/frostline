package lifecycleverbs

import (
	"context"
	"encoding/json"
	"testing"

	"frostline/domain/lifecycle"
	"frostline/domain/model"
)

// Only a phone with two screens that runs has a posture in the list: the page of `frostline view` offers to fold such a one. Of every other
// device the folder, which its apps can write, is not even read.
func TestTheListSaysHowAPhoneIsFolded(t *testing.T) {
	types := func() ([]lifecycle.DeviceType, error) {
		return []lifecycle.DeviceType{{ID: "iphone-17"}, {ID: "two", Posture: json.RawMessage(`"open"`)}}, nil
	}
	for name, c := range map[string]struct {
		variant, state, want string
		alive                bool
	}{
		"two screens":                {"devicetype.two+scale.1", "ready", "half", true},
		"one screen":                 {"devicetype.iphone-17", "ready", "", true},
		"the default phone":          {"", "ready", "", true},
		"a type of no kit":           {"devicetype.three", "ready", "", true},
		"one that has ended":         {"devicetype.two", "ended", "", true},
		"one whose end was not seen": {"devicetype.two", "ready", "", false},
	} {
		asked := ""
		h := &Devices{Reads: Reads{Types: types, Posture: func(_ context.Context, frames model.GuestPath) string {
			asked = frames.UnsafeGuestPath()
			return "half"
		}}}
		doc := map[string]any{"state": c.state, "variant": c.variant, "frames": "/state/frames"}
		if got := h.folded(t.Context(), &stored{key: "d", doc: doc, alive: c.alive}); got != c.want || (asked != "") != (c.want != "") {
			t.Errorf("%s: %q, want %q, read %q", name, got, c.want, asked)
		}
	}
}

//go:build linux

package run

import (
	"slices"
	"testing"

	"frostline/codemode/runjson"
)

// A call on a device that is not up names it, and the caller's devices that are.
func TestACallOnADeviceThatIsNotUpNamesThoseThatAre(t *testing.T) {
	const (
		said  = "no current device session: this call drives a-one, which is not up"
		none  = "no current device session: this call names no device"
		ada   = `. Your devices that are up: ada, lin; d.on("ada") drives it from this script`
		start = ". d.up({app: NAME}) starts it, d.up({project: DIR}) opens an Expo project in it; a phone that somebody started under another name is driven by that name: " +
			"device of execute, --device of frostline run"
	)
	two := []any{runjson.Object{"device": "ada"}, runjson.Object{"device": "lin"}, runjson.Object{"device": "bg", "internal": true}}
	for name, c := range map[string]struct {
		want   string
		device string
		rows   []any
	}{
		"others are up":              {said + ada, "a-one", two},
		"none is":                    {said + start, "a-one", []any{}},
		"no name, and others are up": {none + ada, "", two},
		"no name, and none is up":    {none + start, "", []any{}},
	} {
		caller := &fakeCaller{reply: func(argv []string) jsonValue {
			if slices.Contains(argv, "list") {
				return runjson.Object{"ok": true, "devices": c.rows}
			}
			return runjson.Object{"ok": false, "cmd": "look", "error": "no-session", "message": "no current device session"}
		}}
		b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "r-none", Device: c.device})
		if err != nil {
			t.Fatal(err)
		}
		if got := handled(t, b, `{"op": "look"}`); got["message"] != c.want {
			t.Errorf("%s: %q, want %q", name, got["message"], c.want)
		}
	}
}

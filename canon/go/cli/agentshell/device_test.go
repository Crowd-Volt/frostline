package agentshell

import (
	"testing"

	"frostline/api/wire"
)

// What a command of the agent's shell that names no device acts on: one that starts a phone takes the session's own, also beside a person's; one
// that needs a phone takes the session's own only while none is up; and the rest act on the phone that the core says is meant.
func TestTheDeviceOfACommandWithoutAName(t *testing.T) {
	beside := &Session{ID: "s", Own: "a-s"} // a person's phone without a name is up
	idle := &Session{ID: "s", Own: "a-s", Idle: true}
	up := &Session{ID: "s", Own: "a-s", Means: "a-s"}
	for _, c := range []struct {
		of     *Session
		wants  wire.DeviceID
		tokens []string
	}{
		{beside, "a-s", []string{"up", "Demo"}},
		{beside, "a-s", []string{"rn", "up"}},
		{beside, "", []string{"rn", "reload"}},
		{beside, "", []string{"test", "flow", "x.yaml"}},
		{beside, "", []string{"run", "x.ts"}},
		{beside, "", []string{"down"}},
		{idle, "a-s", []string{"test", "flow", "x.yaml"}},
		{idle, "a-s", []string{"run", "x.ts"}},
		{idle, "", []string{"look"}},
		{up, "a-s", []string{"down"}},
		{up, "", []string{"device", "list"}},
		{up, "", []string{"app", "add"}},
		{nil, "", []string{"up"}},
	} {
		if got := c.of.Device(c.tokens); got != c.wants {
			t.Errorf("%v of %+v: %q, want %q", c.tokens, c.of, got, c.wants)
		}
	}
}

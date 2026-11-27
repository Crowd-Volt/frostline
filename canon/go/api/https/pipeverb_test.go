package https

import (
	"testing"

	"frostline/api/wire"
)

func TestPipeVerbNamesForwardAgentOnly(t *testing.T) {
	for _, c := range []struct {
		verb wire.VerbName
		args string
		want wire.VerbName
	}{
		{"forward", `{"action":"agent","id":"a","port":1}`, "forward agent"},
		{"forward", `{"action":"ls"}`, "forward"},
		{"forward", `[]`, "forward"},
		{"mcp", `{"action":"agent"}`, "mcp"},
		{"up", `{}`, "up"},
	} {
		if got := PipeVerb(&wire.Call{Verb: c.verb, Args: []byte(c.args)}); got != c.want {
			t.Errorf("%s %s: %q, want %q", c.verb, c.args, got, c.want)
		}
	}
}

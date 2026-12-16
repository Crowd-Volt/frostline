package callerio

import (
	"encoding/json"
	"testing"

	"frostline/schema"
)

// `_forward-agent` is the laptop's frame stream to the box end of a forward: pings, OPENED and the carried bytes travel as the call's
// standard input. A catalog that says the verb reads none starves the box end after its hello: the app's connection is accepted and
// never answered, the forward ends `client-silent` after 75 s, and `rn up` shows "Could not load the manifest from Metro" (agent
// eval task 42, main 8fc44b7fc, #1829 had dropped the verb from the guard's stdin verbs).
func TestForwardAgentStreamsTheLaptopsFrames(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	if !StreamsInput(&catalog, "_forward-agent", json.RawMessage(`{"id":"rn-8081","port":8081}`)) {
		t.Fatal("_forward-agent does not carry the caller's stdin: the box end would hear nothing after its hello")
	}
	if StreamsInput(&catalog, "net", json.RawMessage(`{"action":"status"}`)) {
		t.Fatal("net status reads no stdin")
	}
}

// A call under the MCP session of a device-pinned token is marked pinned, and one under an unreadable authority too (fail closed),
// and an inner call of such a session's run (PinnedEnv, with no authority left), whatever the marker's value; a session of an
// unpinned token, the member's own session and a shell are not.
func TestPinnedAuthority(t *testing.T) {
	for _, tc := range []struct {
		name, authority, marker string
		given, marked, want     bool
	}{
		{"pinned token", `{"uid":1000,"name":"agent","hash":"x","scopes":["drive"],"devices":["alice-2"]}`, "", true, false, true},
		{"unpinned token", `{"uid":1000,"name":"agent","hash":"x","scopes":["drive"],"devices":[]}`, "", true, false, false},
		{"unreadable authority", `{"devices":"alice-2"}`, "", true, false, true},
		{"empty authority", "", "", true, false, false},
		{"no authority", "", "", false, false, false},
		{"inner call of a pinned run", "", "1", false, true, true},
		{"marker with any value", "", "", false, true, true},
		{"marker beside an unpinned token", `{"uid":1000,"name":"agent","hash":"x","scopes":["drive"],"devices":[]}`, "1", true, true, true},
	} {
		lookup := func(key string) (string, bool) {
			switch key {
			case "FROSTLINE_MCP_RUN_AUTH":
				return tc.authority, tc.given
			case PinnedEnv:
				return tc.marker, tc.marked
			}
			return "", false
		}
		if got := PinnedAuthority(lookup); got != tc.want {
			t.Errorf("%s: pinned %v, want %v", tc.name, got, tc.want)
		}
	}
}

// A call made for another caller (a Code Mode run's inner call) keeps from that caller's environment, not this process's.
func TestKeptEnvReadsTheHandedEnvironment(t *testing.T) {
	t.Setenv("FROSTLINE_STAGES", "process")
	keep := []string{"FROSTLINE_STAGES"}
	if got := KeptEnv(t.Context(), keep)["FROSTLINE_STAGES"]; got != "process" {
		t.Fatalf("this process's call kept %q", got)
	}
	ctx := WithEnviron(t.Context(), []string{"FROSTLINE_STAGES=run"})
	if got := KeptEnv(ctx, keep)["FROSTLINE_STAGES"]; got != "run" {
		t.Fatalf("the run's call kept %q", got)
	}
	if got, kept := KeptEnv(WithEnviron(t.Context(), nil), keep)["FROSTLINE_STAGES"]; kept {
		t.Fatalf("a run without the variable kept this process's %q", got)
	}
}

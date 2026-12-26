package service

import (
	"encoding/json"
	"os"
	"testing"

	"frostline/api/wire"
)

// SEC-2780 R1: an agent session's call that names a run (d.run.show({name}) in the broker) is refused by the custody check in the
// words verbs/observe/testdata/agent_runs.json gives, the words the Code Mode broker says (tests/test_agent_runs.py); a call that
// names none passes it (its last run is runArg's, verbs/observe/agent_runs_test.go).
func TestAnAgentsNamedRunIsRefusedAsTheBrokerRefusesIt(t *testing.T) {
	t.Parallel()
	raw, err := os.ReadFile("verbs/observe/testdata/agent_runs.json")
	if err != nil {
		t.Fatal(err)
	}
	var file struct {
		Cases []struct {
			Ask  *string `json:"ask"`
			Case string  `json:"case"`
			Want struct {
				Error, Message, Next, Hint string
				RefusedBy                  string `json:"refused_by"`
			} `json:"want"`
		} `json:"cases"`
	}
	if err = json.Unmarshal(raw, &file); err != nil {
		t.Fatal(err)
	}
	m, err := ManifestFromSchema(catalog(t))
	if err != nil {
		t.Fatal(err)
	}
	verb, ok := m.Lookup("run")
	if !ok {
		t.Fatal("the manifest has no verb run")
	}
	named := 0
	for _, c := range file.Cases {
		args := []byte(`{"action":"show"}`)
		if c.Ask != nil {
			named++
			args, _ = json.Marshal(map[string]string{"action": "show", "name": *c.Ask})
		}
		d := (&Server{}).custodyRefusal(&Caller{RunOwnerOnly: true}, &wire.Call{Verb: "run", Args: args, Device: "d1", RunOwnerOnly: true}, &verb)
		switch {
		case c.Ask == nil && d != nil:
			t.Errorf("%s: a call that names no run was refused: %s", c.Case, d.Message)
		case c.Ask == nil:
		case d == nil:
			t.Errorf("%s: an agent's call that names run %q passed the custody check", c.Case, *c.Ask)
		case string(DenialFailure(&d.Denial).Class) != c.Want.Error || d.Rule != c.Want.RefusedBy || d.Message != c.Want.Message ||
			d.Step.Said("").Next != c.Want.Next || d.Step.Said("").Hint != c.Want.Hint:
			t.Errorf("%s: %s by %s %q (%+v), want %+v", c.Case, DenialFailure(&d.Denial).Class, d.Rule, d.Message, d.Step.Said(""), c.Want)
		}
	}
	if named < 3 {
		t.Fatalf("only %d cases name a run", named)
	}
}

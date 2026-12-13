package observeverbs

import (
	_ "embed"
	"encoding/json"
	"slices"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/service"
)

// testdata/agent_runs.json is what an agent session's call gets for its last run, a named run and its run list: the Code Mode
// broker answers d.run.show and d.run.list by the same file (tests/test_agent_runs.py), and service/agent_runs_test.go holds the
// named runs to the custody check.
//
//go:embed testdata/agent_runs.json
var agentRunsCases []byte

// agentRunsCase is one case of testdata/agent_runs.json.
type agentRunsCase struct {
	Want struct {
		Run       string `json:"run"`
		Error     string `json:"error"`
		Message   string `json:"message"`
		Next      string `json:"next"`
		RefusedBy string `json:"refused_by"`
	} `json:"want"`
	Record *string   `json:"record"`
	Ask    *string   `json:"ask"`
	Runs   *[]string `json:"runs"`
	Case   string    `json:"case"`
	Device string    `json:"device"`
	List   []string  `json:"list"`
}

// SEC-2780 R1: an agent session's last run is its own session record's run, else not-found in the words the broker also says for
// d.run.show(); its run list is that run or none. A case that names a run is the custody check's (service/agent_runs_test.go).
func TestAnAgentsLastRunIsTheOneTheBrokerGives(t *testing.T) {
	t.Parallel()
	var file struct {
		Runs  []string        `json:"runs"`
		Cases []agentRunsCase `json:"cases"`
	}
	if err := json.Unmarshal(agentRunsCases, &file); err != nil {
		t.Fatal(err)
	}
	last := 0
	for _, c := range file.Cases {
		if c.Ask != nil {
			continue
		}
		last++
		runs := file.Runs
		if c.Runs != nil {
			runs = *c.Runs
		}
		files := map[string]string{"runs": "/"}
		for _, name := range runs {
			files["runs/"+name] = "/"
		}
		w := reviewWorld(files)
		for i, name := range runs { // newest first
			e := w.World["runs/"+name]
			e.Mtime = w.Now - float64(10*(i+1))
			w.World["runs/"+name] = e
		}
		session := ""
		if c.Record != nil {
			device := c.Device
			if device == "" {
				device = "solo"
			}
			doc, _ := json.Marshal(map[string]any{"id": "s1", "device": device, "state": "ended", "run": "/s/runs/" + *c.Record,
				"boot_id": "boot", "supervisor_pid": 7, "t_up": w.Now - 100})
			w.Sessions["mine"], session = doc, "mine"
		}
		v := &Verbs{Logs: &worldHost{w: w, session: session}, Clock: Clock{Now: func() time.Time { return time.Unix(int64(w.Now), 0) }}}
		l := v.runCall(&service.Request{Caller: service.Caller{RunOwnerOnly: true}, Device: wire.DeviceID(c.Device)}, nil)
		run, _, f := l.runArg(t.Context(), "last")
		var admitted []string
		switch {
		case f == nil && run != c.Want.Run:
			t.Errorf("%s: read %q, want %q (or %s %q)", c.Case, run, c.Want.Run, c.Want.Error, c.Want.Message)
		case f != nil:
			var next string
			_ = json.Unmarshal(f.Fields["next"], &next)
			if string(f.Class) != c.Want.Error || f.Message != c.Want.Message || next != c.Want.Next {
				t.Errorf("%s: %s %q (next %q), want %s %q (next %q)", c.Case, f.Class, f.Message, next, c.Want.Error, c.Want.Message, c.Want.Next)
			}
		default:
			admitted = []string{run}
		}
		if !slices.Equal(admitted, c.List) && len(admitted)+len(c.List) > 0 {
			t.Errorf("%s: the run list is %q, but the last run the rule admits is %q", c.Case, c.List, admitted)
		}
	}
	if last < 5 {
		t.Fatalf("only %d cases of a last run", last)
	}
}

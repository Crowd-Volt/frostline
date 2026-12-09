package main

import (
	"encoding/json"
	"path/filepath"
	"strings"
	"testing"
)

// `record analyze` runs in the front as the caller: no core, no Python, and the same answer through a context. The old readers
// answer `removed` with the command to run now, before anything runs.
func TestRecordAnalyzeRunsInTheFrontAndTheOldReadersPointAtIt(t *testing.T) {
	take, err := filepath.Abs(filepath.Join("..", "..", "cli", "recordanalyze", "testdata", "motion"))
	if err != nil {
		t.Fatal(err)
	}
	app, stdout, stderr := compareApp(t, 1000, nil)
	if code := app.run(t.Context(), []string{"record", "analyze", take, "--element", "Box", "--json"}); code != 0 {
		t.Fatalf("exit %d: %s", code, stderr)
	}
	var reply struct {
		Moves []map[string]any `json:"moves"`
		OK    bool             `json:"ok"`
	}
	if err := json.Unmarshal(stdout.Bytes(), &reply); err != nil || !reply.OK || len(reply.Moves) == 0 {
		t.Fatalf("reply %s (%v)", stdout, err)
	}
	for _, old := range [][]string{{"motion", "analyze", take, "--element", "Box"}, {"motion", "stutter", take, "--channel", "cx"},
		{"motion", "timeline", take, "--element", "Box", "--plot", "curve.png"}} {
		app, stdout, stderr = compareApp(t, 1000, nil)
		code := app.run(t.Context(), append(old, "--json"))
		var refused struct {
			Use, Next string
		}
		_ = json.Unmarshal([]byte(strings.SplitN(stdout.String(), "\n", 2)[0]), &refused)
		if code != 2 || refused.Use != "record analyze" || !strings.HasPrefix(refused.Next, "frostline record analyze ") {
			t.Fatalf("%v: exit %d %s %s", old, code, stdout, stderr)
		}
		app, stdout, stderr = compareApp(t, 1000, nil) // the command it names runs
		if code := app.run(t.Context(), append(strings.Fields(refused.Next)[1:], "--json")); code != 0 || !strings.Contains(stdout.String(), `"ok":true`) {
			t.Errorf("%s: exit %d %s %s", refused.Next, code, stdout, stderr)
		}
	}
}

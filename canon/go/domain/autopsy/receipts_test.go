package autopsy

import (
	_ "embed"
	"encoding/json"
	"testing"
)

//go:embed testdata/receipts/grammar.json
var receiptGrammar []byte

// SEC-2578 S4: the launcher's lines are read by one grammar in Go and Python; each side checks its own patterns against the spec
// (Python: stack/tools/tests/test_guest_file_readers.py), so neither can drift without the other's test saying so.
func TestTheLauncherPatternsAreTheSharedGrammar(t *testing.T) {
	t.Parallel()
	var spec struct {
		Patterns map[string]string `json:"patterns"`
	}
	if err := json.Unmarshal(receiptGrammar, &spec); err != nil {
		t.Fatal(err)
	}
	ours := map[string]string{"launched": rxLaunched.String(), "real_child": rxRealChild.String(), "stage_image": rxStageImage.String()}
	if len(spec.Patterns) != len(ours) {
		t.Fatalf("the spec has %d patterns, Go compiles %d", len(spec.Patterns), len(ours))
	}
	for name, want := range spec.Patterns {
		if ours[name] != want {
			t.Errorf("%s:\n go   %s\n spec %s", name, ours[name], want)
		}
	}
}

package pyruntime

import (
	"encoding/json"
	"os"
	"slices"
	"testing"

	"frostline/ports"
)

// The second link of service/verbs/lifecycle's TestABootSpecHoldsOnlyWhatTheCallerSaid: a launch's typed fields become words, and
// a field that is not set is no word (the runtime reads every word as the caller's own).
func TestAnUnsetLaunchSettingIsNoWord(t *testing.T) {
	t.Parallel()
	raw, err := os.ReadFile("../../service/verbs/lifecycle/testdata/up_launch_settings.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases []struct {
		Setting string         `json:"setting"`
		Level   string         `json:"level"`
		Words   []string       `json:"words"`
		Spec    ports.BootSpec `json:"spec"`
	}
	if err := json.Unmarshal(raw, &cases); err != nil || len(cases) == 0 {
		t.Fatalf("%d cases, %v", len(cases), err)
	}
	for i := range cases {
		tc := &cases[i]
		got, err := launchWords(&tc.Spec)
		if err != nil {
			t.Fatal(err)
		}
		if !slices.Equal(got, tc.Words) {
			t.Errorf("%s (%s): words %q, want %q", tc.Setting, tc.Level, got, tc.Words)
		}
	}
}

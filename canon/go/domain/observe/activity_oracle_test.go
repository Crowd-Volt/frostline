package observe

import (
	_ "embed"
	"encoding/json"
	"testing"
)

// testdata/activity_oracle.json is the Python ActivityWatch over scripted activity records (testdata/activity_oracle_gen.py, run
// from canon/stack/tools with OUT set): after each record the watch's changes, changed and loops.
//
//go:embed testdata/activity_oracle.json
var activityOracleJSON []byte

type activityOracle struct {
	Cases []struct {
		Kind string `json:"kind"`
		Want []struct {
			Changes int  `json:"changes"`
			Loops   int  `json:"loops"`
			Changed bool `json:"changed"`
		} `json:"want"`
		RawSteps [][]json.RawMessage `json:"steps"`
	} `json:"cases"`
	Size []int64 `json:"size"`
}

func TestActivityWatchEqualsPython(t *testing.T) {
	var oracle activityOracle
	if err := json.Unmarshal(activityOracleJSON, &oracle); err != nil {
		t.Fatal(err)
	}
	if len(oracle.Cases) < 40 {
		t.Fatalf("only %d recorded cases", len(oracle.Cases))
	}
	for caseIndex := range oracle.Cases {
		c := &oracle.Cases[caseIndex]
		watch := NewActivityWatch(oracle.Size[0], oracle.Size[1])
		for i, raw := range c.RawSteps {
			var now float64
			if err := json.Unmarshal(raw[0], &now); err != nil {
				t.Fatal(err)
			}
			var record *ActivityRead
			if string(raw[1]) != "null" {
				var parts [2]json.RawMessage
				if err := json.Unmarshal(raw[1], &parts); err != nil {
					t.Fatal(err)
				}
				record = &ActivityRead{}
				if err := json.Unmarshal(parts[0], &record.Count); err != nil {
					t.Fatal(err)
				}
				if err := json.Unmarshal(parts[1], &record.Box); err != nil {
					t.Fatal(err)
				}
			}
			watch.Feed(now, record)
			want := c.Want[i]
			if watch.Changes() != want.Changes || watch.Changed() != want.Changed || watch.Loops() != want.Loops {
				t.Fatalf("case %d (%s) step %d: changes %d changed %v loops %d, Python says %d %v %d", caseIndex, c.Kind, i,
					watch.Changes(), watch.Changed(), watch.Loops(), want.Changes, want.Changed, want.Loops)
			}
		}
	}
}

func TestActivityWatchIgnoresACaretAndTheStatusBar(t *testing.T) {
	watch := NewActivityWatch(402, 874)
	watch.Feed(0, &ActivityRead{Count: 1})
	watch.Feed(0.1, &ActivityRead{Count: 2, Box: Box{200, 400, 2, 18}})
	watch.Feed(0.6, &ActivityRead{Count: 3, Box: Box{200, 400, 2, 18}})
	watch.Feed(0.7, &ActivityRead{Count: 4, Box: Box{300, 10, 90, 30}})
	if watch.Changed() {
		t.Fatalf("a caret and the clock are not a change: %d changes", watch.Changes())
	}
	watch.Feed(0.8, &ActivityRead{Count: 5, Box: Box{20, 300, 200, 60}})
	if !watch.Changed() {
		t.Fatal("damage in the content is a change")
	}
}

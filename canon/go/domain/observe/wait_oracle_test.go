package observe

import (
	_ "embed"
	"encoding/json"
	"math"
	"slices"
	"testing"
)

// testdata/wait_oracle.json is the Python CLI's answers (testdata/wait_oracle_gen.py, run from canon/stack/tools with OUT set):
// difflib's close matches, repr, closest_labels and ScreenWatch over scripted frames.
type waitOracle struct {
	Close []struct {
		Word string   `json:"word"`
		Poss []string `json:"poss"`
		Want []string `json:"want"`
		N    int      `json:"n"`
		Cut  float64  `json:"cutoff"`
	} `json:"close"`
	Repr []struct {
		S    string `json:"s"`
		Want string `json:"want"`
	} `json:"repr"`
	Closest []struct {
		Label  string   `json:"label"`
		Labels []string `json:"labels"`
		Want   []string `json:"want"`
	} `json:"closest"`
	Still []struct {
		Watch   []int               `json:"watch"`
		Samples [][]json.RawMessage `json:"samples"`
		Want    []struct {
			Verdict *struct {
				Animating *[4]int `json:"animating"`
				Moving    []int   `json:"moving"`
				LoopMS    int     `json:"loop_ms"`
				Still     bool    `json:"still"`
				Regional  bool    `json:"regional"`
			} `json:"verdict"`
			Moving struct {
				Tiles []int   `json:"tiles"`
				Pct   float64 `json:"pct"`
			} `json:"moving"`
			Changes int  `json:"changes"`
			LoopMS  int  `json:"loop_ms"`
			Changed bool `json:"changed"`
		} `json:"want"`
		Quiet float64 `json:"quiet"`
		Loops bool    `json:"loops"`
		Early bool    `json:"early"`
	} `json:"still"`
}

//go:embed testdata/wait_oracle.json
var waitOracleJSON []byte

func sameStrings(a, b []string) bool { return len(a) == 0 && len(b) == 0 || slices.Equal(a, b) }

func loadWaitOracle(t *testing.T) waitOracle {
	t.Helper()
	var o waitOracle
	if err := json.Unmarshal(waitOracleJSON, &o); err != nil {
		t.Fatal(err)
	}
	return o
}

func TestCloseMatchesAreDifflibs(t *testing.T) {
	t.Parallel()
	for i, c := range loadWaitOracle(t).Close {
		if got := closeMatches(c.Word, c.Poss, c.N, c.Cut); !sameStrings(got, c.Want) {
			t.Errorf("case %d (%q in %q): got %q, python %q", i, c.Word, c.Poss, got, c.Want)
		}
	}
}

func TestPyReprIsPythons(t *testing.T) {
	t.Parallel()
	for _, c := range loadWaitOracle(t).Repr {
		if got := PyRepr(c.S); got != c.Want {
			t.Errorf("repr(%q): got %s, python %s", c.S, got, c.Want)
		}
	}
}

func TestClosestLabelsAreThePythons(t *testing.T) {
	t.Parallel()
	for _, c := range loadWaitOracle(t).Closest {
		if got := ClosestLabels(c.Label, c.Labels, 3); !sameStrings(got, c.Want) {
			t.Errorf("closest(%q): got %q, python %q", c.Label, got, c.Want)
		}
	}
}

func TestStillWatchFollowsScreenWatchSampleBySample(t *testing.T) {
	t.Parallel()
	for n, c := range loadWaitOracle(t).Still {
		var watch map[int]bool
		if c.Watch != nil {
			watch = map[int]bool{}
			for _, i := range c.Watch {
				watch[i] = true
			}
		}
		w := NewStillWatch(Grid{Width: 402, Height: 874, StartRow: StatusRows}, c.Quiet, c.Loops, watch, LoopShare, c.Early)
		for i, sample := range c.Samples {
			var at float64
			var cur []uint32
			_ = json.Unmarshal(sample[0], &at)
			_ = json.Unmarshal(sample[1], &cur)
			verdict := w.Feed(at, cur)
			want := c.Want[i]
			if (verdict == nil) != (want.Verdict == nil) {
				t.Fatalf("case %d sample %d: verdict %+v, python %+v", n, i, verdict, want.Verdict)
			}
			if verdict != nil {
				if verdict.Still != want.Verdict.Still || verdict.Regional != want.Verdict.Regional || (verdict.Animating == nil) != (want.Verdict.Animating == nil) ||
					verdict.Animating != nil && *verdict.Animating != *want.Verdict.Animating {
					t.Fatalf("case %d sample %d: verdict %+v, python %+v", n, i, verdict, want.Verdict)
				}
				if verdict.Regional && verdict.LoopMS != want.Verdict.LoopMS {
					t.Fatalf("case %d sample %d: loop %d, python %d", n, i, verdict.LoopMS, want.Verdict.LoopMS)
				}
			}
			moving := w.Moving()
			sameTiles := len(moving.Tiles) == 0 && len(want.Moving.Tiles) == 0 || slices.Equal(moving.Tiles, want.Moving.Tiles)
			if w.Changes != want.Changes || w.Changed != want.Changed || w.LoopMS() != want.LoopMS || math.Abs(moving.Pct-want.Moving.Pct) > 1e-9 || !sameTiles {
				t.Fatalf("case %d sample %d: changes %d/%v loop %d moving %v, python %d/%v loop %d moving %v", n, i, w.Changes, w.Changed, w.LoopMS(),
					moving, want.Changes, want.Changed, want.LoopMS, want.Moving)
			}
		}
	}
}

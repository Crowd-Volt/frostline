package observe

import (
	_ "embed"
	"encoding/json"
	"math"
	"testing"
)

// testdata/scroll_oracle.json is Python's pick_scroller, scroll_plan, scroll_state and scroll_note over generated scroll views
// (testdata/scroll_oracle_gen.py, run from canon/stack/tools with OUT set).
//
//go:embed testdata/scroll_oracle.json
var scrollOracleJSON []byte

func TestScrollEqualsPython(t *testing.T) {
	var oracle struct {
		Cases []struct {
			Pick           *[2]int           `json:"pick"`
			State          *[2]int           `json:"state"`
			Plan           *[4]float64       `json:"plan"`
			Ref            []json.RawMessage `json:"ref"`
			Scrollers      []Scroller        `json:"scrollers"`
			LaterScrollers []Scroller        `json:"later_scrollers"`
			Later          bool              `json:"later"`
		} `json:"cases"`
		Notes []struct {
			Want   string `json:"want"`
			Report struct {
				Container string        `json:"container"`
				Axis      string        `json:"axis"`
				Stopped   string        `json:"stopped"`
				Offset    json.Number   `json:"offset"`
				Range     []json.Number `json:"range"`
				Pages     int           `json:"pages"`
			} `json:"report"`
		} `json:"notes"`
	}
	if err := json.Unmarshal(scrollOracleJSON, &oracle); err != nil {
		t.Fatal(err)
	}
	for i, c := range oracle.Cases {
		sc, ax := PickScroller(c.Scrollers, c.Later)
		switch {
		case c.Pick == nil && sc != nil:
			t.Fatalf("case %d: picked a scroll view, Python none", i)
		case c.Pick == nil:
			continue
		case sc == nil || ax == nil:
			t.Fatalf("case %d: picked none, Python picked %v", i, *c.Pick)
		}
		picked := &c.Scrollers[c.Pick[0]]
		if sc.Class != picked.Class || sc.Frame != picked.Frame || ax.Name != picked.Axes[c.Pick[1]].Name {
			t.Fatalf("case %d: picked %+v %+v, Python %+v", i, sc, ax, picked)
		}
		x0, y0, x1, y1 := ScrollPlan(sc, ax, c.Later, 402, 874)
		for k, got := range [4]float64{x0, y0, x1, y1} {
			if math.Abs(got-c.Plan[k]) > 1e-9 {
				t.Fatalf("case %d: plan %v %v %v %v, Python %v", i, x0, y0, x1, y1, *c.Plan)
			}
		}
		var cls string
		var id json.RawMessage
		_ = json.Unmarshal(c.Ref[0], &cls)
		id = c.Ref[1]
		var axisName string
		_ = json.Unmarshal(c.Ref[2], &axisName)
		var frame [4]float64
		_ = json.Unmarshal(c.Ref[3], &frame)
		ref := &ScrollRef{Class: cls, ID: idText(id), Axis: axisName, Frame: frame}
		sc2, ax2 := ScrollState(c.LaterScrollers, ref)
		switch {
		case c.State == nil && (sc2 != nil || ax2 != nil):
			t.Fatalf("case %d: found the view again, Python did not", i)
		case c.State != nil && (sc2 == nil || ax2 == nil):
			t.Fatalf("case %d: lost the view, Python found %v", i, *c.State)
		case c.State != nil && sc2 != nil && ax2 != nil:
			want := &c.LaterScrollers[c.State[0]]
			if sc2.Frame != want.Frame || ax2.Name != want.Axes[c.State[1]].Name {
				t.Fatalf("case %d: found %+v, Python %+v", i, sc2, want)
			}
		}
	}
	for i, n := range oracle.Notes {
		r := &ScrollReport{Pages: n.Report.Pages, Stopped: n.Report.Stopped}
		if len(n.Report.Range) == 2 {
			r.HasAxis, r.Offset, r.Min, r.Max = true, n.Report.Offset, n.Report.Range[0], n.Report.Range[1]
		}
		if got := r.Note(); got != n.Want {
			t.Errorf("note %d: %q, Python %q", i, got, n.Want)
		}
	}
}

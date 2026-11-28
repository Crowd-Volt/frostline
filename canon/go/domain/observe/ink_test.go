package observe

import (
	_ "embed"
	"encoding/base64"
	"encoding/json"
	"testing"
)

// testdata/ink_oracle.json is the Python node_ink and node_drawn over synthetic frames (testdata/ink_oracle_gen.py, run from
// canon/stack/tools with OUT set).
//
//go:embed testdata/ink_oracle.json
var inkOracleJSON []byte

func TestNodeInkEqualsPython(t *testing.T) {
	var oracle struct {
		Frames []struct {
			Kind string `json:"kind"`
			RGBA string `json:"rgba"`
			Want []struct {
				Ink   *[2]float64 `json:"ink"`
				F     []float64   `json:"f"`
				Drawn bool        `json:"drawn"`
			} `json:"want"`
			W int `json:"w"`
			H int `json:"h"`
		} `json:"frames"`
	}
	if err := json.Unmarshal(inkOracleJSON, &oracle); err != nil {
		t.Fatal(err)
	}
	checked := 0
	for _, f := range oracle.Frames {
		raw, err := base64.StdEncoding.DecodeString(f.RGBA)
		if err != nil {
			t.Fatal(err)
		}
		for _, want := range f.Want {
			ink, ok := NodeInk(raw, f.W, f.H, want.F)
			switch {
			case want.Ink == nil && ok:
				t.Errorf("%s %v: ink %+v, Python says none", f.Kind, want.F, ink)
			case want.Ink != nil && (!ok || ink.Share != want.Ink[0] || float64(ink.Pixels) != want.Ink[1]):
				t.Errorf("%s %v: ink %+v (%v), Python says %v", f.Kind, want.F, ink, ok, *want.Ink)
			}
			if NodeDrawn(raw, f.W, f.H, want.F) != want.Drawn {
				t.Errorf("%s %v: drawn differs from Python's %v", f.Kind, want.F, want.Drawn)
			}
			checked++
		}
	}
	if checked < 60 {
		t.Fatalf("only %d recorded boxes", checked)
	}
}

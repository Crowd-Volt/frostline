package recordanalyze

import (
	"bytes"
	"encoding/json"
	"io"
	"math"
	"os"
	"path/filepath"
	"testing"

	"frostline/domain/motion"
)

func loadOracleExport(t *testing.T) *motion.Export {
	t.Helper()
	dir := filepath.Join("testdata", "motion")
	file, err := os.Open(filepath.Join(dir, "motion.jsonl")) //nolint:gosec // a fixture of this package
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = file.Close() })
	tree, err := os.ReadFile(filepath.Join(dir, "tree-start.json")) //nolint:gosec // a fixture of this package
	if err != nil {
		t.Fatal(err)
	}
	mo, err := motion.Load(&motion.Source{Files: []io.Reader{file}, Dir: dir, TreeStart: tree}, dir)
	if err != nil {
		t.Fatal(err)
	}
	return mo
}

// same compares two decoded JSON values: equal, with numbers within tol (the fit is a numeric search, and Python's sum() and libm
// are not Go's to the last bit).
func sameValues(t *testing.T, path string, want, got any, tol float64) {
	t.Helper()
	switch w := want.(type) {
	case map[string]any:
		g, ok := got.(map[string]any)
		if !ok {
			t.Errorf("%s: want an object, got %T", path, got)
			return
		}
		for k, v := range w {
			gv, have := g[k]
			if !have {
				t.Errorf("%s: missing key %q", path, k)
				continue
			}
			sameValues(t, path+"."+k, v, gv, tol)
		}
		for k := range g {
			if _, have := w[k]; !have {
				t.Errorf("%s: extra key %q", path, k)
			}
		}
	case []any:
		g, ok := got.([]any)
		if !ok || len(g) != len(w) {
			t.Errorf("%s: want %d items, got %v", path, len(w), got)
			return
		}
		for i := range w {
			sameValues(t, path+"[]", w[i], g[i], tol)
		}
	case float64:
		g, ok := got.(float64)
		if !ok || math.Abs(g-w) > tol*math.Max(1, math.Abs(w)) {
			t.Errorf("%s: want %v, got %v", path, w, got)
		}
	default:
		if want != got {
			t.Errorf("%s: want %v, got %v", path, want, got)
		}
	}
}

func jsonRoundtrip(t *testing.T, v any) any {
	t.Helper()
	raw, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	var out any
	if err := json.NewDecoder(bytes.NewReader(raw)).Decode(&out); err != nil {
		t.Fatal(err)
	}
	return out
}

func oracle(t *testing.T) map[string]any {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join("testdata", "motion", "oracle.json"))
	if err != nil {
		t.Fatal(err)
	}
	var out map[string]any
	if err := json.Unmarshal(raw, &out); err != nil {
		t.Fatal(err)
	}
	return out
}

func TestListMatchesPython(t *testing.T) {
	mo, want := loadOracleExport(t), oracle(t)
	got := map[string]any{"frames": len(mo.Frames), "span_s": mo.SpanS(0), "moved": mo.Moved(15), "layers": len(mo.Layers)}
	sameValues(t, "list", want["list"], jsonRoundtrip(t, got), 1e-9)
}

func TestAnalyzeMatchesPython(t *testing.T) {
	mo, want := loadOracleExport(t), oracle(t)
	for name, element := range map[string]string{"Box": "Box", "Fader": "Fader", "Spring": "Bouncy", "id3": "#3"} {
		id, err := mo.Resolve(element)
		if err != nil {
			t.Fatal(err)
		}
		moves, err := mo.Analyze(id, nil)
		if err != nil {
			t.Fatal(err)
		}
		got := map[string]any{"moves": moves, "element": mo.Describe(id)}
		sameValues(t, "analyze_"+name, want["analyze_"+name], jsonRoundtrip(t, got), 1e-9)
		sameValues(t, "timeline_"+name, want["timeline_"+name], jsonRoundtrip(t, mo.Timeline(id, 7)), 1e-9)
		stutter, err := mo.Stutter(id, true, 0)
		if err != nil {
			t.Fatal(err)
		}
		sameValues(t, "stutter_"+name, want["stutter_"+name], jsonRoundtrip(t, stutter), 1e-9)
	}
	id, _ := mo.Resolve("Box")
	moves, err := mo.Analyze(id, []string{"cx"})
	if err != nil {
		t.Fatal(err)
	}
	sameValues(t, "analyze_Box_cx", want["analyze_Box_cx"], jsonRoundtrip(t, moves), 2e-3)
}

func TestStutterMatchesPython(t *testing.T) {
	mo, want := loadOracleExport(t), oracle(t)
	all, err := mo.Stutter(0, false, 0)
	if err != nil {
		t.Fatal(err)
	}
	sameValues(t, "stutter_all", want["stutter_all"], jsonRoundtrip(t, all), 1e-9)
	sixty, err := mo.Stutter(0, false, 1.0/60)
	if err != nil {
		t.Fatal(err)
	}
	sameValues(t, "stutter_60", want["stutter_60"], jsonRoundtrip(t, sixty), 1e-9)
}

func TestRefusals(t *testing.T) {
	mo := loadOracleExport(t)
	if _, err := mo.Resolve("Nothing"); err == nil || err.Error() != "no element labelled 'Nothing' in this export (frostline look shows the labels to name)" {
		t.Errorf("unknown label: %v", err)
	}
	if _, err := mo.Resolve("#99"); err == nil || err.Error() != "no layer 99 in this export" {
		t.Errorf("unknown id: %v", err)
	}
	if _, err := motion.Load(&motion.Source{}, "/x"); err == nil || err.Error() != "no motion export in /x (frostline motion start, then stop DIR)" {
		t.Errorf("empty: %v", err)
	}
	png, err := mo.Plot(mustResolve(t, mo, "Box"), firstMove(t, mo))
	if err != nil || !bytes.HasPrefix(png, []byte("\x89PNG")) {
		t.Errorf("plot: %v", err)
	}
}

func mustResolve(t *testing.T, mo *motion.Export, name string) int64 {
	t.Helper()
	id, err := mo.Resolve(name)
	if err != nil {
		t.Fatal(err)
	}
	return id
}

func firstMove(t *testing.T, mo *motion.Export) *motion.Object {
	t.Helper()
	moves, err := mo.Analyze(mustResolve(t, mo, "Box"), nil)
	if err != nil || len(moves) == 0 {
		t.Fatalf("moves: %v", err)
	}
	return moves[0]
}

// moveEnds is a move's from and to as written: json.Number keeps the text, so 1 and 1.0 differ as they do in a board result.
type moveEnds struct {
	From json.Number `json:"from"`
	To   json.Number `json:"to"`
}

// A move's from and to are written as Python writes them: a channel the app wrote as an int (opacity 1) stays 1, not 1.0.
func TestAnalyzeEndsAreWrittenAsPython(t *testing.T) {
	mo := loadOracleExport(t)
	raw, err := os.ReadFile(filepath.Join("testdata", "motion", "oracle.json"))
	if err != nil {
		t.Fatal(err)
	}
	var want map[string]json.RawMessage
	if err := json.Unmarshal(raw, &want); err != nil {
		t.Fatal(err)
	}
	for name, element := range map[string]string{"Box": "Box", "Fader": "Fader", "Spring": "Bouncy"} {
		id, err := mo.Resolve(element)
		if err != nil {
			t.Fatal(err)
		}
		moves, err := mo.Analyze(id, nil)
		if err != nil {
			t.Fatal(err)
		}
		body, err := json.Marshal(moves)
		if err != nil {
			t.Fatal(err)
		}
		var got []moveEnds
		if err := json.Unmarshal(body, &got); err != nil {
			t.Fatal(err)
		}
		var oracle struct {
			Moves []moveEnds `json:"moves"`
		}
		if err := json.Unmarshal(want["analyze_"+name], &oracle); err != nil {
			t.Fatal(err)
		}
		py := oracle.Moves
		if len(got) != len(py) {
			t.Fatalf("%s: %d moves, Python %d", name, len(got), len(py))
		}
		for i := range got {
			if got[i] != py[i] {
				t.Errorf("%s move %d: from %s to %s, Python wrote from %s to %s", name, i, got[i].From, got[i].To, py[i].From, py[i].To)
			}
		}
	}
}

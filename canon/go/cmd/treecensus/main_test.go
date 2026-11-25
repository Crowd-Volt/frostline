package main

import (
	"os"
	"path/filepath"
	"testing"
)

func TestCensusCountsSkipsByReasonAndKeepsOddShapesVisible(t *testing.T) {
	dir := t.TempDir()
	tree := `{"status":"ok","nodes":[{"i":1,"p":9,"c":[1,2]},{"i":1,"p":0,"c":[1]},{"i":0,"p":1,"c":[0,0,5],"f":[1,2]},{"i":2,"p":2,"c":[5e9,1]},5]}`
	if err := os.WriteFile(filepath.Join(dir, "odd.json"), []byte(tree), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "refused.json"), []byte(`{"status":"error","nodes":[]}`), 0o600); err != nil {
		t.Fatal(err)
	}
	rep, err := run([]string{dir})
	if err != nil {
		t.Fatal(err)
	}
	if rep.Files != 2 || rep.Refused != 1 || rep.Nodes != 5 || rep.NodesKept != 2 {
		t.Fatalf("totals: %+v", rep)
	}
	want := map[string]int{"malformed": 1, "coordinate-range": 1, "center-arity": 1}
	for reason, n := range want {
		if rep.Dropped[reason] != n {
			t.Errorf("dropped %s = %d, want %d", reason, rep.Dropped[reason], n)
		}
	}
	if rep.Normalized["center-arity"] != 1 || rep.Normalized["frame-arity"] != 1 {
		t.Errorf("normalized: %v", rep.Normalized)
	}
	for name, n := range map[string]int{"duplicate-id": 1, "parent-missing": 1, "parent-after-child": 1, "parent-cycle": 3} {
		if rep.Kept[name] != n {
			t.Errorf("kept %s = %d, want %d", name, rep.Kept[name], n)
		}
	}
}

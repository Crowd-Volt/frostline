package parity

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

// Every shipped mask file must load, name a known stream, carry a pattern and a one-line reason, and be accepted by
// the comparator, so a typo in a mask shows as a failing test rather than at the next lab replay.
func TestShippedMasksAreWellFormed(t *testing.T) {
	paths, err := filepath.Glob("masks/*.json")
	if err != nil || len(paths) == 0 {
		t.Fatalf("no mask files: %v", err)
	}
	for _, path := range paths {
		// #nosec G304 -- the test reads the repository's own mask files.
		data, readErr := os.ReadFile(path)
		if readErr != nil {
			t.Fatal(readErr)
		}
		var masks []Mask
		if json.Unmarshal(data, &masks) != nil || len(masks) == 0 {
			t.Fatalf("%s: not a list of masks", path)
		}
		for _, mask := range masks {
			if mask.Pattern == "" || mask.Reason == "" || len(mask.Reason) > 400 {
				t.Errorf("%s: mask %q needs a pattern and a one-line reason", path, mask.Pattern)
			}
		}
		result := &Result{Scratch: "/tmp/x", Device: "d"}
		if _, compareErr := Compare(result, result, masks); compareErr != nil {
			t.Errorf("%s: %v", path, compareErr)
		}
	}
}

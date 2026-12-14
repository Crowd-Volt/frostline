package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

// root 12-13: a parked runner's end record matches run.py end_on_term: run.sh's word in CONTROL/ending is the status
func TestWriteEndedTakesRunShWordOrSaysSigterm(t *testing.T) {
	for _, tc := range []struct{ ending, status, reason string }{
		{"expired\n", "expired", "runner-end"}, {"stopped", "stopped", "runner-end"}, {"", "terminated", "sigterm"},
	} {
		dir := t.TempDir()
		if tc.ending != "" {
			if err := os.WriteFile(filepath.Join(dir, "ending"), []byte(tc.ending), 0o600); err != nil {
				t.Fatal(err)
			}
		}
		writeEnded(dir)
		raw, err := os.ReadFile(filepath.Join(dir, "ended"))
		if err != nil {
			t.Fatal(err)
		}
		var rec map[string]string
		if err := json.Unmarshal(raw, &rec); err != nil {
			t.Fatal(err)
		}
		if rec["status"] != tc.status || rec["reason"] != tc.reason || len(rec["utc"]) != 20 {
			t.Fatalf("ending %q: %v", tc.ending, rec)
		}
		if _, err := os.Stat(filepath.Join(dir, ".ended.tmp")); !os.IsNotExist(err) {
			t.Fatalf("tmp left: %v", err)
		}
	}
}

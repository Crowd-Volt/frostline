package autopsy_test

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/adapters/autopsy"
	"frostline/ports"
)

// The run's own session record comes from the core's store (ports.AutopsyRequest.Saved): the run's folder holds none since the core
// stopped writing RUN/session.json. A run an older kit left, with the file and no copy, still reads.
func TestAutopsyTakesTheRunsSessionFromTheStoreOrTheOlderFile(t *testing.T) {
	state := t.TempDir()
	runs := filepath.Join(state, "runs")
	saved := map[string]string{}
	answer := func(run string) string {
		t.Helper()
		got, err := (&autopsy.Engine{}).Analyze(context.Background(), &ports.AutopsyRequest{RunDir: run, State: state, Runs: runs,
			Saved: []byte(saved[run])})
		if err != nil {
			t.Fatal(err)
		}
		return string(got.Result)
	}
	stored := filepath.Join(runs, "stored")
	older := filepath.Join(runs, "older")
	for _, dir := range []string{stored, older} {
		if err := os.MkdirAll(dir, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	record := func(run, state string) string {
		return `{"id":"` + filepath.Base(run) + `","run":"` + run + `","state":"` + state + `"}`
	}
	saved[stored] = record(stored, "failed")
	if err := os.WriteFile(filepath.Join(older, "session.json"), []byte(record(older, "ended")), 0o600); err != nil {
		t.Fatal(err)
	}
	if got := answer(stored); !strings.Contains(got, `"state":"failed"`) {
		t.Fatalf("the store's copy is not used: %s", got)
	}
	if got := answer(older); !strings.Contains(got, `"state":"ended"`) {
		t.Fatalf("an older kit's file is not read: %s", got)
	}
}

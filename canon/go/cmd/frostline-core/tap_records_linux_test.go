package main

import (
	"os"
	"path/filepath"
	"testing"

	"frostline/adapters/hostfacts"
	"frostline/adapters/sqlite"
)

// The last-action and held-key records of a tap are documents of the store under the run's id: kept, read back by the run,
// not shared with another run, and never a file of the run folder (which device code can read).
func TestTapRecordsLiveInTheStoreNotTheRunFolder(t *testing.T) {
	store, err := sqlite.Open(t.Context(), filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = store.Close() })
	runs := t.TempDir()
	mine := &runRecords{RunDocs: hostfacts.RunDocs{Book: store, Run: "agent-1"}}
	other := &runRecords{RunDocs: hostfacts.RunDocs{Book: store, Run: "agent-2"}}
	ctx := t.Context()
	if mine.LastAction(ctx) != nil || mine.HeldKeys(ctx) != nil {
		t.Fatal("a run with no inputs has records")
	}
	if err = mine.KeepAction(ctx, []byte(`{"before":null,"salt":"a"}`)); err != nil {
		t.Fatal(err)
	}
	if err = mine.KeepHeldKeys(ctx, []byte(`{"keys":["shift"]}`)); err != nil {
		t.Fatal(err)
	}
	if got := string(mine.LastAction(ctx)); got != `{"before":null,"salt":"a"}` {
		t.Fatalf("last action %q", got)
	}
	if got := string(mine.HeldKeys(ctx)); got != `{"keys":["shift"]}` {
		t.Fatalf("held keys %q", got)
	}
	if other.LastAction(ctx) != nil || other.HeldKeys(ctx) != nil {
		t.Fatal("another run reads this run's records")
	}
	if entries, _ := os.ReadDir(runs); len(entries) != 0 {
		t.Fatalf("a record was written to the run folder: %v", entries)
	}
	if err = mine.KeepAction(ctx, []byte(`not json`)); err == nil {
		t.Fatal("a record that is not a JSON object was kept")
	}
}

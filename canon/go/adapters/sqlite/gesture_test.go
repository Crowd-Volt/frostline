package sqlite_test

import (
	"encoding/json"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"frostline/adapters/sqlite"
	"frostline/domain/domaintest"
	"frostline/domain/model"
	"frostline/domain/request"
	"frostline/ports"
)

// dropGesture takes a database back to before schema 8, for the tests that replay older migrations.
const dropGesture = `ALTER TABLE operations DROP COLUMN gesture`

// Every core decodes every stored payload strictly when it opens the store, so a key an older core does not know stops it
// from starting after a rollback (MEASURED on lab 4: "unknown field" in a 4.38.6 core). A gesture plan's digest therefore
// lives in its own column, and its payload carries only the keys a tap's always had.
func TestAGesturePlanLeavesAPayloadAnOlderCoreCanRead(t *testing.T) {
	ctx := t.Context()
	path := filepath.Join(t.TempDir(), "state.sqlite")
	store := open(t, path, sqlite.Options{})
	snap := domaintest.Snapshot()
	if ok, err := store.CompareAndSwap(ctx, nil, &snap); !ok || err != nil {
		t.Fatalf("seed: %v %v", ok, err)
	}
	plan := domaintest.Plan()
	plan.Point, plan.Hold = model.Point{Space: model.SpaceDisplay}, 0
	plan.Gesture = strings.Repeat("ab", 32)
	op := request.Operation{Owner: snap.Owner, RequestID: "swipe-1", Plan: plan}
	intent := request.IntentRecordedState{Op: op}
	if ok, err := store.CompareAndSwapOperation(ctx, nil, intent); !ok || err != nil {
		t.Fatalf("record: %v %v", ok, err)
	}
	must(t, store.Close())

	var payload, gesture string
	must(t, rawDB(t, path).QueryRowContext(ctx, `SELECT payload, gesture FROM operations`).Scan(&payload, &gesture))
	var fields map[string]any
	must(t, json.Unmarshal([]byte(payload), &fields))
	// the payload keys of the 4.38.6 core
	known := []string{"receipt_at", "route", "wait", "receiver_epoch", "expectations", "error", "x", "y", "epoch", "hold",
		"injector_plan", "receiver_generation", "settlement"}
	for key := range fields {
		if !slices.Contains(known, key) {
			t.Errorf("payload key %q: an older core refuses to open the store", key)
		}
	}
	if gesture != plan.Gesture {
		t.Fatalf("gesture column %q", gesture)
	}

	// The digest survives a reopen, so a repeated request id is told from another input.
	store = open(t, path, sqlite.Options{})
	got, found, err := store.Operation(ctx, ports.KeyOf(&op))
	if err != nil || !found || request.OperationOf(got).Plan != plan {
		t.Fatalf("reloaded %+v %v %v", got, found, err)
	}
}

package sqlite

import (
	"path/filepath"
	"strings"
	"testing"

	"frostline/domain/request"
)

// What an open reads of the operations does not grow with the settled ones that are kept: the plan goes by the index that holds
// the pending ones and nothing else.
func TestAnOpenReadsOnlyThePendingOperations(t *testing.T) {
	ctx := t.Context()
	store, err := Open(ctx, filepath.Join(t.TempDir(), "state.sqlite"), Options{})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = store.Close() })
	rows, err := store.db.QueryContext(ctx, "EXPLAIN QUERY PLAN "+pendingOperations)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = rows.Close() }()
	reads := 0
	for rows.Next() {
		var id, parent, unused int
		var step string
		if err := rows.Scan(&id, &parent, &unused, &step); err != nil {
			t.Fatal(err)
		}
		if !strings.Contains(step, "operations") {
			continue
		}
		reads++
		if !strings.Contains(step, "USING INDEX operations_pending") {
			t.Errorf("an open reads settled operations: %s", step)
		}
	}
	if err := rows.Err(); err != nil || reads != 1 {
		t.Fatalf("%d steps read operations: %v", reads, err)
	}
}

// The words of the index and the domain's Pending name the same phases, so none that a restart has to settle is left out.
func TestPendingOperationsAreTheDomainsPending(t *testing.T) {
	ctx := t.Context()
	store, err := Open(ctx, filepath.Join(t.TempDir(), "state.sqlite"), Options{})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = store.Close() })
	for _, phase := range request.Phases() {
		var selected bool
		if err := store.db.QueryRowContext(ctx, `SELECT `+pendingPhases+` FROM (SELECT ? AS phase)`, phase.String()).Scan(&selected); err != nil {
			t.Fatal(err)
		}
		if selected != phase.Pending() {
			t.Errorf("%s: selected %t, pending %t", phase, selected, phase.Pending())
		}
	}
}

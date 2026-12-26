package sqlite

import (
	"fmt"
	"path/filepath"
	"strings"
	"testing"

	"frostline/domain/domaintest"
	"frostline/domain/request"
)

// What one write of an operation reads does not grow with the records that are kept: every step of its plan that reads operations
// is bound to the record's own device and generation.
func TestAWriteReadsOnlyItsOwnGeneration(t *testing.T) {
	ctx := t.Context()
	store, err := Open(ctx, filepath.Join(t.TempDir(), "state.sqlite"), Options{})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = store.Close() })
	rows, err := store.db.QueryContext(ctx, "EXPLAIN QUERY PLAN "+writeOperation, "d1", 1, "o", "r", "delivered", "{}", "")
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
		if !strings.HasPrefix(step, "SEARCH ") || !strings.Contains(step, "(device=? AND generation=?") {
			t.Errorf("a write reads more than its generation: %s", step)
		}
	}
	if err := rows.Err(); err != nil || reads == 0 {
		t.Fatalf("%d steps read operations: %v", reads, err)
	}
}

// The order of a generation's records does not depend on what other generations hold.
func TestTouchedOrdersOneGeneration(t *testing.T) {
	ctx := t.Context()
	store, err := Open(ctx, filepath.Join(t.TempDir(), "state.sqlite"), Options{})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = store.Close() })
	write := func(device string, id int) {
		t.Helper()
		if _, err := store.db.ExecContext(ctx, writeOperation, device, 1, "o", fmt.Sprint("r", id), request.Delivered.String(), "{}", ""); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := store.db.ExecContext(ctx, writeOperation, string(domaintest.Snapshot().Session.DeviceID), 9, "o", "far", request.Delivered.String(), "{}", ""); err != nil {
		t.Fatal(err)
	}
	if _, err := store.db.ExecContext(ctx, `UPDATE operations SET touched = 1000`); err != nil { // as a core before this one numbered them
		t.Fatal(err)
	}
	for i := range 3 {
		write("a", i)
		write("b", i)
	}
	write("a", 0) // written again: now the newest of its generation
	var order string
	if err := store.db.QueryRowContext(ctx, `SELECT group_concat(request_id, ' ') FROM
		(SELECT request_id FROM operations WHERE device = 'a' AND generation = 1 ORDER BY touched)`).Scan(&order); err != nil || order != "r1 r2 r0" {
		t.Fatalf("order %q %v", order, err)
	}
}

// BenchmarkWrite is one write of an operation beside n kept records of other launches.
func BenchmarkWrite(b *testing.B) {
	for _, n := range []int{0, 1000, 50000} {
		b.Run(fmt.Sprint("kept=", n), func(b *testing.B) {
			ctx := b.Context()
			store, err := Open(ctx, filepath.Join(b.TempDir(), "state.sqlite"), Options{})
			if err != nil {
				b.Fatal(err)
			}
			defer func() { _ = store.Close() }()
			if _, err := store.db.ExecContext(ctx, `WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < ?)
				INSERT INTO operations (device, generation, owner, request_id, phase, payload, gesture, touched)
				SELECT 'd' || (i % 50), i / 500, 'o', 'r' || i, 'delivered', printf('%400s', 'x'), '', i FROM n WHERE ? > 0`, n, n); err != nil {
				b.Fatal(err)
			}
			for i := 0; b.Loop(); i++ {
				if _, err := store.db.ExecContext(ctx, writeOperation, "live", 1, "o", fmt.Sprint("r", i%400), "delivered", "{}", ""); err != nil {
					b.Fatal(err)
				}
			}
		})
	}
}

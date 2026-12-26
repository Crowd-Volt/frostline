package sqlite_test

import (
	"errors"
	"path/filepath"
	"strings"
	"testing"

	"frostline/adapters/sqlite"
	"frostline/domain/domaintest"
	"frostline/domain/model"
	"frostline/domain/request"
	"frostline/ports"
)

// settled writes one delivered operation for each id, oldest first, on the live launch of the test's device.
func settled(t *testing.T, store *sqlite.Store, ids ...model.RequestID) {
	t.Helper()
	ctx := t.Context()
	snap := domaintest.Snapshot()
	if _, ok, err := store.Load(ctx, snap.Session.DeviceID); err != nil {
		t.Fatal(err)
	} else if !ok {
		if ok, err := store.CompareAndSwap(ctx, nil, &snap); !ok || err != nil {
			t.Fatal(ok, err)
		}
	}
	for _, id := range ids {
		o := named(id)
		receipt := domaintest.Receipt()
		receipt.RequestID = id
		var stored request.State
		for _, next := range []request.State{request.IntentRecordedState{Op: o}, request.DeliveredState{Op: o, Receipt: receipt}} {
			if ok, err := store.CompareAndSwapOperation(ctx, stored, next); !ok || err != nil {
				t.Fatalf("%s: %v %v", id, ok, err)
			}
			stored = next
		}
	}
}

func named(id model.RequestID) request.Operation {
	o := op()
	o.RequestID = id
	return o
}

// isDamaged fails unless err names the record of id and is still a corrupt record of an unavailable journal.
func isDamaged(t *testing.T, what string, err error, id model.RequestID) {
	t.Helper()
	var damaged *ports.DamagedRecord
	o := named(id)
	if !errors.As(err, &damaged) || damaged.Key != ports.KeyOf(&o) || !errors.Is(err, sqlite.ErrCorruptRecord) {
		t.Errorf("%s: %v", what, err)
		return
	}
	if text := err.Error(); !strings.Contains(text, `request "`+string(id)+`" (device d1, launch 3, owner owner)`) {
		t.Errorf("%s does not name the record: %s", what, text)
	}
}

// A settled record that is damaged costs its own receipt. The store opens beside it, on the same boot and on the next one, reads
// and writes every other record, and never takes the damaged one's request id again.
func TestADamagedSettledRecordCostsOnlyItself(t *testing.T) {
	for name, damage := range map[string]string{
		"not json":                 `UPDATE operations SET payload = 'not json' WHERE request_id = 'old'`,
		"unknown phase":            `UPDATE operations SET phase = 'teleported' WHERE request_id = 'old'`,
		"tombstone with a payload": `UPDATE operations SET phase = 'evicted' WHERE request_id = 'old'`,
	} {
		t.Run(name, func(t *testing.T) {
			ctx := t.Context()
			path := filepath.Join(t.TempDir(), "state.sqlite")
			settled(t, open(t, path, boot("one")), "old", "good")
			raw := rawDB(t, path)
			raw.SetMaxOpenConns(1) // the pragma is the connection's
			exec(t, raw, "PRAGMA ignore_check_constraints = ON")
			exec(t, raw, damage)

			for i, id := range []string{"one", "two"} {
				store := open(t, path, boot(id))
				if pending, err := store.PendingOperations(ctx); err != nil || len(pending) != 0 {
					t.Fatalf("pending %v %v", pending, err)
				}
				old, good := named("old"), named("good")
				_, _, err := store.Operation(ctx, ports.KeyOf(&old))
				isDamaged(t, "reading it", err, "old")
				if state, found, goodErr := store.Operation(ctx, ports.KeyOf(&good)); goodErr != nil || !found || state.Phase() != request.Delivered {
					t.Fatalf("the record beside it: %v %v %v", state, found, goodErr)
				}
				if i == 1 {
					continue // the launch ended with its boot
				}
				ok, err := store.CompareAndSwapOperation(ctx, nil, request.IntentRecordedState{Op: old})
				if ok {
					t.Error("its request id was taken again")
				}
				isDamaged(t, "sending it again", err, "old")
				settled(t, store, "new")
			}
		})
	}
}

// Looking a receipt up by its id names a damaged record too.
func TestFindOperationNamesADamagedRecord(t *testing.T) {
	path := filepath.Join(t.TempDir(), "state.sqlite")
	store := open(t, path, sqlite.Options{})
	settled(t, store, "old")
	exec(t, rawDB(t, path), `UPDATE operations SET payload = 'not json'`)
	_, found, err := store.FindOperation(t.Context(), "owner", "old", "d1")
	if found {
		t.Error("a damaged record was found")
	}
	isDamaged(t, "the lookup", err, "old")
}

// Pruning names the damaged record it stops at, a tombstone that holds a payload as well, and deletes nothing.
func TestPruneNamesADamagedTombstone(t *testing.T) {
	path := filepath.Join(t.TempDir(), "state.sqlite")
	store := open(t, path, sqlite.Options{})
	settled(t, store, "old", "good")
	exec(t, rawDB(t, path), `UPDATE operations SET phase = 'evicted' WHERE request_id = 'old'`)
	n, err := store.PruneOperations(t.Context(), "d1")
	if n != 0 {
		t.Errorf("%d records pruned", n)
	}
	isDamaged(t, "pruning", err, "old")
}

// A pending record is what a restart acts on: one that is damaged still stops the open, on the same boot and on the next one, and
// the error names it.
func TestADamagedPendingRecordStopsTheOpen(t *testing.T) {
	ctx := t.Context()
	path := filepath.Join(t.TempDir(), "state.sqlite")
	store := open(t, path, boot("one"))
	settled(t, store, "good")
	if ok, err := store.CompareAndSwapOperation(ctx, nil, request.IntentRecordedState{Op: named("sent")}); !ok || err != nil {
		t.Fatal(ok, err)
	}
	exec(t, rawDB(t, path), `UPDATE operations SET payload = 'not json' WHERE request_id = 'sent'`)
	_, err := store.PendingOperations(ctx)
	isDamaged(t, "listing it", err, "sent")
	for _, id := range []string{"one", "two"} {
		opened, err := sqlite.Open(ctx, path, boot(id))
		if err == nil {
			_ = opened.Close()
		}
		isDamaged(t, "opening on boot "+id, err, "sent")
	}
}

// A full launch makes room by its oldest settled record even when that one is damaged: the tombstone keeps the request id, which
// is all that is needed of it, so a damaged record does not stop the input that follows.
func TestADamagedRecordStillMakesRoom(t *testing.T) {
	ctx := t.Context()
	path := filepath.Join(t.TempDir(), "state.sqlite")
	store := open(t, path, sqlite.Options{Capacity: 2, MaxTombstones: 8})
	settled(t, store, "old", "good")
	exec(t, rawDB(t, path), `UPDATE operations SET payload = 'not json' WHERE request_id = 'old'`)
	settled(t, store, "new")
	old := named("old")
	if _, _, err := store.Operation(ctx, ports.KeyOf(&old)); !errors.Is(err, ports.ErrReceiptEvicted) {
		t.Fatalf("the oldest record: %v", err)
	}
	if ok, err := store.CompareAndSwapOperation(ctx, nil, request.IntentRecordedState{Op: old}); ok || err != nil {
		t.Fatalf("its request id was taken again: %v %v", ok, err)
	}
}

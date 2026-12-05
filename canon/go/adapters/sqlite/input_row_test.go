package sqlite_test

// A device's input row ends with its session record: when the record is written finished, or a new session takes the
// slot. Nothing else ends it here, and the operations journal is left as it is.

import (
	"encoding/json"
	"errors"
	"path/filepath"
	"testing"

	"frostline/adapters/sqlite"
	"frostline/domain/domaintest"
	"frostline/domain/model"
	"frostline/domain/request"
	"frostline/ports"
)

// liveSession stores a ready session record "a" at key and a ready input row for the same device.
func liveSession(t *testing.T, store *sqlite.Store, key string) model.Snapshot {
	t.Helper()
	_, err := store.PutSession(t.Context(), key, []byte(`{"id":"a","state":"booting"}`), nil)
	must(t, err)
	mergeRecord(t, store, key, `{"id":"a","state":"ready","supervisor_pid":4}`, "state", "supervisor_pid")
	row := domaintest.Snapshot()
	row.Session.DeviceID = model.DeviceID(key)
	if ok, swapErr := store.CompareAndSwap(t.Context(), nil, &row); !ok || swapErr != nil {
		t.Fatalf("seed the input row: %v %v", ok, swapErr)
	}
	return row
}

func mergeRecord(t *testing.T, store *sqlite.Store, key, doc string, fields ...string) {
	t.Helper()
	wrote, _, err := store.MergeSession(t.Context(), key, []byte(doc), fields, nil)
	if err != nil || !wrote {
		t.Fatalf("merge %s: wrote=%v %v", doc, wrote, err)
	}
}

func inputRow(t *testing.T, store *sqlite.Store, key string) model.Snapshot {
	t.Helper()
	row, found, err := store.Load(t.Context(), model.DeviceID(key))
	if err != nil || !found {
		t.Fatalf("input row of %s: found=%v %v", key, found, err)
	}
	return row
}

func closed(row model.Snapshot) model.Snapshot {
	row.Revision++
	row.Phase = model.PhaseEnded
	return row
}

func TestAFinishedSessionEndsItsInputRow(t *testing.T) {
	for _, c := range []struct{ name, key, to string }{
		{"ended", "d1", "ended"}, {"failed", "d1", "failed"}, {"solo", sqlite.SoloSession, "ended"},
	} {
		t.Run(c.name, func(t *testing.T) {
			store := open(t, filepath.Join(t.TempDir(), "state.sqlite"), sqlite.Options{})
			seeded := liveSession(t, store, c.key)
			mergeRecord(t, store, c.key, `{"id":"a","state":"`+c.to+`"}`, "state")
			if got := inputRow(t, store, c.key); got != closed(seeded) {
				t.Fatalf("row %+v, want %+v", got, closed(seeded))
			}
			log, err := store.Transitions(t.Context(), model.DeviceID(c.key), 10)
			must(t, err)
			if len(log) != 2 || log[0].Kind != "session" || log[0].From != "ready" || log[0].To != "ended" {
				t.Fatalf("transitions %+v", log)
			}
			mergeRecord(t, store, c.key, `{"id":"a","reaped":1}`, "reaped") // diagnostics on a finished record
			if got := inputRow(t, store, c.key); got != closed(seeded) {
				t.Fatalf("an ended row moved again: %+v", got)
			}
		})
	}
}

func TestAnUnfinishedSessionKeepsItsInputRow(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "state.sqlite"), sqlite.Options{})
	ctx := t.Context()
	seeded := liveSession(t, store, "d1")
	for _, c := range []struct {
		expect map[string]json.RawMessage
		doc    string
	}{
		{nil, `{"id":"b","state":"ended"}`}, // another session's end
		{map[string]json.RawMessage{"state": raw(`"standby"`)}, `{"id":"a","state":"ended"}`},
	} {
		wrote, _, err := store.MergeSession(ctx, "d1", []byte(c.doc), []string{"state"}, c.expect)
		if err != nil || wrote {
			t.Fatalf("merge %s: wrote=%v %v", c.doc, wrote, err)
		}
	}
	for _, state := range []string{"relaunching", "stopping", "failing"} {
		mergeRecord(t, store, "d1", `{"id":"a","state":"`+state+`"}`, "state")
		if got := inputRow(t, store, "d1"); got != seeded {
			t.Fatalf("%s moved the row: %+v", state, got)
		}
	}
	_, err := store.PutSession(ctx, "d1", []byte(`{"id":"a","state":"failing"}`), nil) // the same session, written whole
	must(t, err)
	if got := inputRow(t, store, "d1"); got != seeded {
		t.Fatalf("a put of the live session moved the row: %+v", got)
	}
}

func TestAPutThatFinishesOrReplacesASessionEndsItsInputRow(t *testing.T) {
	for _, c := range []struct{ name, doc string }{
		{"finished", `{"id":"a","state":"ended"}`},
		{"replaced", `{"id":"b","state":"booting"}`}, // over a dead record that was never written finished
	} {
		t.Run(c.name, func(t *testing.T) {
			store := open(t, filepath.Join(t.TempDir(), "state.sqlite"), sqlite.Options{})
			seeded := liveSession(t, store, "d1")
			_, err := store.PutSession(t.Context(), "d1", []byte(c.doc), func([]byte) bool { return true })
			must(t, err)
			if got := inputRow(t, store, "d1"); got != closed(seeded) {
				t.Fatalf("row %+v, want %+v", got, closed(seeded))
			}
		})
	}
}

func TestASessionWithNoInputFinishesWithoutARow(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "state.sqlite"), sqlite.Options{})
	_, err := store.PutSession(t.Context(), "d1", []byte(`{"id":"a","state":"booting"}`), nil)
	must(t, err)
	mergeRecord(t, store, "d1", `{"id":"a","state":"ended"}`, "state")
	if row, found, loadErr := store.Load(t.Context(), "d1"); loadErr != nil || found {
		t.Fatalf("a row appeared: %+v %v", row, loadErr)
	}
}

// A closed row admits no new intent and no send, and keeps what is already recorded: a tap whose app ended after the send
// still records its delivery.
func TestAClosedInputRowFencesSendsAndKeepsOperations(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "state.sqlite"), sqlite.Options{})
	ctx := t.Context()
	liveSession(t, store, "d1")
	unsent, sent := op(), op()
	unsent.RequestID, sent.RequestID = "unsent", "sent"
	for _, pair := range [][2]request.State{
		{nil, request.IntentRecordedState{Op: unsent}},
		{nil, request.IntentRecordedState{Op: sent}},
		{request.IntentRecordedState{Op: sent}, request.InjectedState{Op: sent}},
	} {
		if ok, err := store.CompareAndSwapOperation(ctx, pair[0], pair[1]); !ok || err != nil {
			t.Fatalf("seed %v: %v %v", pair[1].Phase(), ok, err)
		}
	}
	mergeRecord(t, store, "d1", `{"id":"a","state":"ended"}`, "state")
	for _, want := range []request.State{request.IntentRecordedState{Op: unsent}, request.InjectedState{Op: sent}} {
		o := request.OperationOf(want)
		got, found, err := store.Operation(ctx, ports.KeyOf(&o))
		if err != nil || !found || got != want {
			t.Fatalf("operation %s changed: %+v %v %v", o.RequestID, got, found, err)
		}
	}
	ok, err := store.CompareAndSwapOperation(ctx, request.IntentRecordedState{Op: unsent}, request.InjectedState{Op: unsent})
	if ok || !errors.Is(err, ports.ErrStaleGeneration) {
		t.Fatalf("a send after the session ended: %v %v", ok, err)
	}
	late := op()
	late.RequestID = "late"
	ok, err = store.CompareAndSwapOperation(ctx, nil, request.IntentRecordedState{Op: late})
	if ok || !errors.Is(err, ports.ErrStaleGeneration) {
		t.Fatalf("an intent after the session ended: %v %v", ok, err)
	}
	receipt := domaintest.Receipt()
	receipt.RequestID = sent.RequestID
	delivered, _, err := request.Transition(request.InjectedState{Op: sent}, request.ReceiptArrived{Receipt: receipt})
	must(t, err)
	if ok, err = store.CompareAndSwapOperation(ctx, request.InjectedState{Op: sent}, delivered); !ok || err != nil {
		t.Fatalf("the delivery of a send made before the end: %v %v", ok, err)
	}
}

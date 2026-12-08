package main

// The input row follows the session record on the real store, through the paths that end a session: `down`, the runtime's
// own `_session merge`, and the orphan reconcile of a starting core.

import (
	"context"
	"encoding/json"
	"fmt"
	"path/filepath"
	"testing"
	"time"

	"frostline/adapters/sqlite"
	"frostline/domain/model"
	"frostline/service"
	lifecycleverbs "frostline/service/verbs/lifecycle"
)

// typed is device d1 after input: its ready row, as the tap path admits it.
func typed(t *testing.T, store *sqlite.Store, epoch model.AppEpoch) model.Snapshot {
	t.Helper()
	row, err := (&nativeTap{store: store}).admit(t.Context(), "d1", "alice", epoch, 1)
	if err != nil || row.Phase != model.PhaseReady {
		t.Fatalf("admit: %+v %v", row, err)
	}
	return row
}

func phaseOf(t *testing.T, store *sqlite.Store) model.SessionPhase {
	t.Helper()
	row, found, err := store.Load(t.Context(), "d1")
	if err != nil || !found {
		t.Fatalf("input row of d1: found=%v %v", found, err)
	}
	return row.Phase
}

func TestDownEndsTheDevicesInputRowAndTheNextSessionTakesInput(t *testing.T) {
	down, sessions, _ := realStore(t, true)
	store, ok := sessions.Store.(*sqlite.Store)
	if !ok {
		t.Fatalf("the store is %T", sessions.Store)
	}
	first := typed(t, store, 7)
	answer := downOn(t, down)
	if got := phaseOf(t, store); got != model.PhaseEnded {
		t.Fatalf("after %s the row is %v", answer, got)
	}
	if _, err := store.PutSession(t.Context(), "d1", []byte(`{"id":"s2","state":"booting"}`), nil); err != nil {
		t.Fatal(err)
	}
	next := typed(t, store, 9)
	if next.Session.Generation != first.Session.Generation+1 {
		t.Fatalf("generation %d after %d", next.Session.Generation, first.Session.Generation)
	}
}

func TestTheRuntimesOwnEndOfASessionEndsItsInputRow(t *testing.T) {
	_, sessions, _ := realStore(t, true)
	store, ok := sessions.Store.(*sqlite.Store)
	if !ok {
		t.Fatalf("the store is %T", sessions.Store)
	}
	typed(t, store, 7)
	handler := &lifecycleverbs.Session{Store: store, State: t.TempDir()}
	wrote, err := handler.Merge(t.Context(), "d1", []byte(`{"id":"s1","state":"ended"}`), []string{"state"},
		map[string]json.RawMessage{"id": json.RawMessage(`"s1"`)})
	if err != nil || !wrote {
		t.Fatalf("merge: %v %v", wrote, err)
	}
	if got := phaseOf(t, store); got != model.PhaseEnded {
		t.Fatalf("the row is %v", got)
	}
}

func TestAnOrphanedSessionsInputRowEndsAtReconcile(t *testing.T) {
	store, err := sqlite.Open(t.Context(), filepath.Join(t.TempDir(), "state.sqlite"), sqlite.Options{})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = store.Close() })
	boot := service.HostBootID()
	seedSession(t, store, "d1", []byte(fmt.Sprintf(`{"id":"s1","state":"launching","boot_id":%q,"t_up":1}`, boot)))
	typed(t, store, 7)
	judge := service.Judge{Procfs: t.TempDir(), BootID: boot, Now: time.Now()}
	if _, ended, rerr := service.Reconcile(context.Background(), store, store, judge, time.Second); rerr != nil || ended != 1 {
		t.Fatalf("reconcile: %d ended, %v", ended, rerr)
	}
	if got := phaseOf(t, store); got != model.PhaseEnded {
		t.Fatalf("the row is %v", got)
	}
}

// Accepted (DESIGN-session-row-close): a tap that read a ready record before the session ended can still admit a new row
// afterwards. Its send is refused by the record check, and the next write of the finished record ends the row.
func TestATapThatRacedTheEndLeavesARowTheNextWriteEnds(t *testing.T) {
	down, sessions, _ := realStore(t, true)
	store, ok := sessions.Store.(*sqlite.Store)
	if !ok {
		t.Fatalf("the store is %T", sessions.Store)
	}
	typed(t, store, 7)
	downOn(t, down)
	typed(t, store, 7)
	wrote, err := sessions.Merge(t.Context(), "d1", []byte(`{"id":"s1","reaped":1}`), []string{"reaped"},
		map[string]json.RawMessage{"id": json.RawMessage(`"s1"`)})
	if err != nil || !wrote {
		t.Fatalf("merge: %v %v", wrote, err)
	}
	if got := phaseOf(t, store); got != model.PhaseEnded {
		t.Fatalf("the row is %v", got)
	}
}

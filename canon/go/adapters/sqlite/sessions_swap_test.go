package sqlite_test

import (
	"errors"
	"path/filepath"
	"testing"

	"frostline/adapters/sqlite"
	"frostline/ports"
)

// bet2: a prepared device's session takes over a device's key; the used one moves to the prepared key, and a supervisor that
// still writes under the key its session started with reaches its own record (merge follows the session id).
func TestSwapSessionsExchangesKeysAndMergesFollowTheID(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	ctx := t.Context()
	for key, id := range map[string]string{"dev": "used", "prep-1": "fresh"} {
		unit := map[string]string{"dev": "u1", "prep-1": "u2"}[key]
		named := map[string]string{"dev": `"device":"dev",`}[key] // the record names its device; the swap renames it
		_, err := store.PutSession(ctx, key, []byte(`{`+named+`"id":"`+id+`","state":"launching","unit":"`+unit+`","supervisor_pid":7}`), nil)
		must(t, err)
		_, _, err = store.MergeSession(ctx, key, []byte(`{"id":"`+id+`","state":"ready"}`), []string{"state"}, nil)
		must(t, err)
	}

	if err := store.SwapSessions(ctx, "dev", "prep-1", "fresh", "used"); !errors.Is(err, ports.ErrSwapChanged) {
		t.Fatalf("ids named the wrong way round: %v", err)
	}
	must(t, store.SwapSessions(ctx, "dev", "prep-1", "used", "fresh"))
	doc, _, _, err := store.Session(ctx, "dev")
	must(t, err)
	if string(doc) != `{"id":"fresh","state":"ready","supervisor_pid":7,"unit":"u2"}` {
		t.Fatalf("dev after swap: %s", doc)
	}
	// the prepared session's supervisor still names prep-1: its write lands on dev, where its session now is
	wrote, _, err := store.MergeSession(ctx, "prep-1", []byte(`{"id":"fresh","note":"x"}`), []string{"note"}, nil)
	must(t, err)
	doc, _, _, err = store.Session(ctx, "dev")
	must(t, err)
	if !wrote || string(doc) != `{"id":"fresh","note":"x","state":"ready","supervisor_pid":7,"unit":"u2"}` {
		t.Fatalf("followed merge: wrote %v %s", wrote, doc)
	}
	// the used session's down, named under dev, lands on prep-1
	wrote, _, err = store.MergeSession(ctx, "dev", []byte(`{"id":"used","state":"stopping"}`), []string{"state"}, nil)
	must(t, err)
	doc, _, _, err = store.Session(ctx, "prep-1")
	must(t, err)
	if !wrote || string(doc) != `{"device":"prep-1","id":"used","state":"stopping","supervisor_pid":7,"unit":"u1"}` {
		t.Fatalf("used session's merge: wrote %v %s", wrote, doc)
	}
	// a session that is over is never swapped
	wrote, _, err = store.MergeSession(ctx, "prep-1", []byte(`{"id":"used","state":"ended"}`), []string{"state"}, nil)
	must(t, err)
	if !wrote {
		t.Fatal("end not written")
	}
	if swapErr := store.SwapSessions(ctx, "dev", "prep-1", "fresh", "used"); !errors.Is(swapErr, ports.ErrSwapChanged) {
		t.Fatalf("swap with an ended session: %v", swapErr)
	}
	// an id held nowhere is not written anywhere
	wrote, _, err = store.MergeSession(ctx, "dev", []byte(`{"id":"gone","note":"y"}`), []string{"note"}, nil)
	must(t, err)
	if wrote {
		t.Fatal("a merge for an id no key holds wrote")
	}
	if keyErr := store.SwapSessions(ctx, "dev", "../x", "fresh", "used"); !errors.Is(keyErr, sqlite.ErrSessionRecord) {
		t.Fatalf("bad key: %v", keyErr)
	}
}

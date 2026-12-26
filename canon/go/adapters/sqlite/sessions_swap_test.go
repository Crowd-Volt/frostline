package sqlite_test

import (
	"bytes"
	"errors"
	"path/filepath"
	"testing"

	"frostline/adapters/sqlite"
	"frostline/ports"
)

// bet2: a prepared device's session takes over a device's key; the used one moves to the prepared key, and a supervisor that
// still writes under the key its session started with reaches its own record (merge follows the session id).
// A forgotten session is one that never was: a supervisor's late write brings nothing back, and the next up starts over.
func TestForgetSession(t *testing.T) {
	t.Parallel()
	s := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	ctx := t.Context()
	put := func(key, doc string) {
		t.Helper()
		if _, err := s.PutSession(ctx, key, []byte(doc), func([]byte) bool { return true }); err != nil {
			t.Fatal(err)
		}
	}
	put("mine", `{"id":"r1","state":"booting"}`)
	put("yours", `{"id":"r2","state":"booting"}`)
	changed := s.SessionsChanged("mine")
	if err := s.ForgetSession(ctx, "mine"); err != nil {
		t.Fatal(err)
	}
	select {
	case <-changed:
	default:
		t.Error("nobody who waits on the record hears that it is gone")
	}
	if wrote, _, err := s.MergeSession(ctx, "mine", []byte(`{"id":"r1","state":"ended"}`), []string{"state"}, nil); wrote || err != nil {
		t.Errorf("a late write: %v %v", wrote, err)
	}
	if _, _, found, err := s.Session(ctx, "mine"); found || err != nil {
		t.Errorf("found %v %v", found, err)
	}
	if _, _, found, err := s.Session(ctx, "yours"); !found || err != nil {
		t.Errorf("another device's record went too: %v", err)
	}
	if err := s.ForgetSession(ctx, "mine"); err != nil {
		t.Errorf("no record is no error: %v", err)
	}
	if err := s.ForgetSession(ctx, "../mine"); err == nil {
		t.Error("no name of a device")
	}
	put("mine", `{"id":"r3","state":"booting"}`)
}

func TestSwapSessionsExchangesKeysAndMergesFollowTheID(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	ctx := t.Context()
	for key, id := range map[string]string{"dev": "used", "prep-1": "fresh"} {
		unit := map[string]string{"dev": "u1", "prep-1": "u2"}[key]
		named := map[string]string{"dev": `"device":"dev",`}[key] // the record names its device; the swap renames it
		_, err := store.PutSession(ctx, key, []byte(`{`+named+`"id":"`+id+`","state":"launching","stop_dir":"/s/devices/`+key+`","unit":"`+unit+`","supervisor_pid":7}`), nil)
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
	if string(doc) != `{"id":"fresh","state":"ready","stop_dir":"/s/devices/prep-1","supervisor_pid":7,"unit":"u2"}` {
		t.Fatalf("dev after swap: %s", doc)
	}
	// the prepared session's supervisor still names prep-1: its write lands on dev, where its session now is
	wrote, _, err := store.MergeSession(ctx, "prep-1", []byte(`{"id":"fresh","note":"x"}`), []string{"note"}, nil)
	must(t, err)
	doc, _, _, err = store.Session(ctx, "dev")
	must(t, err)
	if !wrote || string(doc) != `{"id":"fresh","note":"x","state":"ready","stop_dir":"/s/devices/prep-1","supervisor_pid":7,"unit":"u2"}` {
		t.Fatalf("followed merge: wrote %v %s", wrote, doc)
	}
	// a read by id from the key the session started under finds it where it is, with its revision; at its own key it is not
	// "moved", and an id no key holds is not found
	key, moved, rev, found, err := store.MovedSession(ctx, "prep-1", "fresh")
	must(t, err)
	_, devRev, _, err := store.Session(ctx, "dev")
	must(t, err)
	if !found || key != "dev" || rev != devRev || !bytes.Equal(moved, doc) {
		t.Fatalf("moved read: %v %s %s rev %d (dev rev %d)", found, key, moved, rev, devRev)
	}
	if _, _, _, found, err = store.MovedSession(ctx, "dev", "fresh"); err != nil || found {
		t.Fatalf("its own key read as moved: %v %v", found, err)
	}
	if _, _, _, found, err = store.MovedSession(ctx, "prep-1", "nobody"); err != nil || found {
		t.Fatalf("an unknown id: %v %v", found, err)
	}
	// SEC-3252: only the key a session started under follows it; any other, empty or not, reaches no session by its id
	for _, other := range []string{"never-used", "dev-2"} {
		if _, _, _, found, err = store.MovedSession(ctx, other, "fresh"); err != nil || found {
			t.Fatalf("a read by id from %s: %v %v", other, found, err)
		}
		if wrote, _, err = store.MergeSession(ctx, other, []byte(`{"id":"fresh","note":"forged"}`), []string{"note"}, nil); err != nil || wrote {
			t.Fatalf("a merge by id from %s: wrote %v %v", other, wrote, err)
		}
	}
	// SEC-3258: a record that reuses a session's id under another key is refused, so no decoy can stand where a follow looks
	if _, err = store.PutSession(ctx, "aaa", []byte(`{"id":"fresh","state":"launching","stop_dir":"/s/devices/prep-1"}`), nil); !errors.Is(err, sqlite.ErrSessionRecord) {
		t.Fatalf("a decoy of a moved session's id: %v", err)
	}
	if key, _, _, found, err = store.MovedSession(ctx, "prep-1", "fresh"); err != nil || !found || key != "dev" {
		t.Fatalf("the follow after a refused decoy: %s %v %v", key, found, err)
	}
	_, err = store.PutSession(ctx, "dev-2", []byte(`{"id":"other","state":"launching"}`), nil)
	must(t, err)
	if wrote, _, err = store.MergeSession(ctx, "dev-2", []byte(`{"id":"fresh","note":"forged"}`), []string{"note"}, nil); err != nil || wrote {
		t.Fatalf("a merge by id from a key that holds another session: wrote %v %v", wrote, err)
	}
	// the used session's down, named under dev, lands on prep-1
	wrote, _, err = store.MergeSession(ctx, "dev", []byte(`{"id":"used","state":"stopping"}`), []string{"state"}, nil)
	must(t, err)
	doc, _, _, err = store.Session(ctx, "prep-1")
	must(t, err)
	if !wrote || string(doc) != `{"device":"prep-1","id":"used","state":"stopping","stop_dir":"/s/devices/dev","supervisor_pid":7,"unit":"u1"}` {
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

// up --state: a paused copy's live session moves under the caller's device name, which holds no session or a finished one (that
// one goes to the copy's old key); a device with a live session is never moved over.
func TestMoveSessionTakesAKeyWithNoLiveSession(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	ctx := t.Context()
	put := func(key, id, state string) {
		t.Helper()
		_, err := store.PutSession(ctx, key, []byte(`{"device":"`+key+`","id":"`+id+`","state":"launching","stop_dir":"/s/devices/`+key+`","supervisor_pid":7}`), nil)
		must(t, err)
		_, _, err = store.MergeSession(ctx, key, []byte(`{"id":"`+id+`","state":"ready"}`), []string{"state"}, nil)
		must(t, err)
		if state != "ready" {
			_, _, err = store.MergeSession(ctx, key, []byte(`{"id":"`+id+`","state":"`+state+`"}`), []string{"state"}, nil)
			must(t, err)
		}
	}
	put("copy-1", "frozen", "ready")
	must(t, store.MoveSession(ctx, "rvlive", "copy-1", "frozen")) // no record at rvlive at all
	doc, _, found, err := store.Session(ctx, "rvlive")
	must(t, err)
	if !found || string(doc) != `{"device":"rvlive","id":"frozen","state":"ready","stop_dir":"/s/devices/copy-1","supervisor_pid":7}` {
		t.Fatalf("rvlive after the move: %v %s", found, doc)
	}
	if _, _, found, _ = store.Session(ctx, "copy-1"); found {
		t.Fatal("the copy's old key still holds a record")
	}
	// the supervisor that still names copy-1 reaches its record at rvlive
	if wrote, _, mergeErr := store.MergeSession(ctx, "copy-1", []byte(`{"id":"frozen","note":"x"}`), []string{"note"}, nil); mergeErr != nil || !wrote {
		t.Fatalf("followed merge: %v %v", wrote, mergeErr)
	}

	put("copy-2", "second", "ready")
	if moveErr := store.MoveSession(ctx, "rvlive", "copy-2", "second"); !errors.Is(moveErr, ports.ErrSwapChanged) {
		t.Fatalf("moved over a live session: %v", moveErr)
	}
	_, _, err = store.MergeSession(ctx, "rvlive", []byte(`{"id":"frozen","state":"ended"}`), []string{"state"}, nil)
	must(t, err)
	must(t, store.MoveSession(ctx, "rvlive", "copy-2", "second")) // the finished one goes to copy-2
	doc, _, _, err = store.Session(ctx, "copy-2")
	must(t, err)
	if string(doc) != `{"device":"copy-2","id":"frozen","note":"x","state":"ended","stop_dir":"/s/devices/copy-1","supervisor_pid":7}` {
		t.Fatalf("copy-2 after the move: %s", doc)
	}
	if moveErr := store.MoveSession(ctx, "copy-2", "rvlive", "frozen"); !errors.Is(moveErr, ports.ErrSwapChanged) {
		t.Fatalf("moved a finished session: %v", moveErr)
	}
	if moveErr := store.MoveSession(ctx, "rvlive", "rvlive", "second"); !errors.Is(moveErr, sqlite.ErrSessionRecord) {
		t.Fatalf("a move onto itself: %v", moveErr)
	}
}

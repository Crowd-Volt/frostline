package sqlite_test

import (
	"bytes"
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"frostline/adapters/sqlite"
	"frostline/domain/lifecycle"
)

func raw(s string) json.RawMessage { return json.RawMessage(s) }

func TestSessionPutGetList(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	ctx := t.Context()
	if _, _, found, err := store.Session(ctx, "bob"); err != nil || found {
		t.Fatalf("empty table: %v %v", found, err)
	}
	rev, err := store.PutSession(ctx, "bob", []byte(`{"id":"r1","state":"launching","future_key":{"a":[1,2]}}`), nil)
	must(t, err)
	if rev != 1 {
		t.Fatalf("first revision %d", rev)
	}
	_, err = store.PutSession(ctx, sqlite.SoloSession, []byte(`{"id":"s1","state":"booting"}`), nil)
	must(t, err)
	doc, rev, found, err := store.Session(ctx, "bob")
	must(t, err)
	if !found || rev != 1 || string(doc) != `{"id":"r1","state":"launching","future_key":{"a":[1,2]}}` {
		t.Fatalf("round trip: %s rev %d found %v", doc, rev, found)
	}
	all, err := store.Sessions(ctx)
	must(t, err)
	if len(all) != 2 {
		t.Fatalf("list: %v", all)
	}
	if _, err := store.PutSession(ctx, "../x", []byte(`{}`), nil); !errors.Is(err, sqlite.ErrSessionRecord) {
		t.Fatalf("bad key: %v", err)
	}
	if _, err := store.PutSession(ctx, "bob", []byte(`[1]`), nil); !errors.Is(err, sqlite.ErrSessionRecord) {
		t.Fatalf("not an object: %v", err)
	}
}

// merge is write_session(fields=, expect=): id fence, expect fields, only the owned fields, stop_by once.
func TestSessionMergeSemantics(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	ctx := t.Context()
	merge := func(doc string, fields []string, expect map[string]json.RawMessage) bool {
		t.Helper()
		wrote, _, err := store.MergeSession(ctx, "bob", []byte(doc), fields, expect)
		must(t, err)
		return wrote
	}
	if merge(`{"id":"r1","state":"ready"}`, []string{"state"}, nil) {
		t.Fatal("merge into no record wrote")
	}
	_, err := store.PutSession(ctx, "bob", []byte(`{"id":"r1","state":"launching","prefix":"/p","keep":7}`), nil)
	must(t, err)
	if merge(`{"id":"r2","state":"ready"}`, []string{"state"}, nil) {
		t.Fatal("a merge from another id wrote")
	}
	if merge(`{"id":"r1","state":"ready"}`, []string{"state"}, map[string]json.RawMessage{"state": raw(`"standby"`)}) {
		t.Fatal("expect mismatch wrote")
	}
	if !merge(`{"id":"r1","state":"ready","prefix":"/ignored","xct":true}`, []string{"state", "xct", "absent"},
		map[string]json.RawMessage{"state": raw(`"launching"`), "no_such": raw(`null`)}) {
		t.Fatal("matching merge refused")
	}
	if !merge(`{"id":"r1","stop_by":100}`, []string{"stop_by"}, nil) || !merge(`{"id":"r1","stop_by":200}`, []string{"stop_by"}, nil) {
		t.Fatal("stop_by merge refused")
	}
	doc, rev, _, err := store.Session(ctx, "bob")
	must(t, err)
	var got map[string]any
	must(t, json.Unmarshal(doc, &got))
	if got["state"] != "ready" || got["prefix"] != "/p" || got["keep"] != float64(7) || got["xct"] != true || got["stop_by"] != float64(100) {
		t.Fatalf("merged record %s", doc)
	}
	if rev != 4 {
		t.Fatalf("revision %d, want 4 (put + 3 merges)", rev)
	}
}

// Two writers race on one expect: exactly one wins, whatever the schedule.
func TestSessionMergeTwoWritersOneWinner(t *testing.T) {
	path := filepath.Join(t.TempDir(), "s.sqlite")
	a := open(t, path, sqlite.Options{})
	b := open(t, path, sqlite.Options{}) // a second process on the same file
	ctx := t.Context()
	for round := range 20 {
		id := fmt.Sprint("r", round)
		_, err := a.PutSession(ctx, "bob", []byte(`{"id":"`+id+`","state":"booting"}`), func([]byte) bool { return true })
		must(t, err)
		_, _, err = a.MergeSession(ctx, "bob", []byte(`{"id":"`+id+`","state":"standby"}`), []string{"state"}, nil)
		must(t, err)
		var wins atomic.Int32
		var wg sync.WaitGroup
		for _, w := range []struct {
			s     *sqlite.Store
			state string
		}{{a, "launching"}, {b, "ended"}} {
			wg.Add(1)
			go func() {
				defer wg.Done()
				wrote, _, err := w.s.MergeSession(ctx, "bob", []byte(`{"id":"`+id+`","state":"`+w.state+`"}`), []string{"state"},
					map[string]json.RawMessage{"state": raw(`"standby"`)})
				if err != nil {
					t.Errorf("round %d: %v", round, err)
				}
				if wrote {
					wins.Add(1)
				}
			}()
		}
		wg.Wait()
		if wins.Load() != 1 {
			t.Fatalf("round %d: %d writers won the same expect", round, wins.Load())
		}
	}
}

func TestBootRecords(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	ctx := t.Context()
	must(t, store.PutBoot(ctx, "agent-1", []byte(`{"boot_s":12.5}`)))
	must(t, store.PutBoot(ctx, "agent-1", []byte(`{"boot_s":13.5}`)))
	doc, found, err := store.Boot(ctx, "agent-1")
	must(t, err)
	if !found || string(doc) != `{"boot_s":13.5}` {
		t.Fatalf("boot %s %v", doc, found)
	}
	if err := store.PutBoot(ctx, "../x", []byte(`{}`)); !errors.Is(err, sqlite.ErrSessionRecord) {
		t.Fatalf("bad run: %v", err)
	}
}

// A schema-5 database gains the session tables on open and keeps its other rows.
func TestSessionMigrationFromSchema5(t *testing.T) {
	path := filepath.Join(t.TempDir(), "s.sqlite")
	first, err := sqlite.Open(t.Context(), path, sqlite.Options{})
	if err != nil {
		t.Fatal(err)
	}
	must(t, first.SetOwner(t.Context(), sqlite.OwnerDevice, "bob", "bob"))
	must(t, first.Close())
	db, err := sql.Open("sqlite", "file:"+path)
	if err != nil {
		t.Fatal(err)
	}
	for _, stmt := range []string{`DROP TABLE session_docs`, `DROP TABLE boot_records`, dropGesture, dropLaunchIndex,
		dropLaunch, dropLaunchDevice, dropLaunchOwner, dropLaunched, dropRunDocs, dropAppRecords, dropEnrollIDs, dropEnrollID, dropAppCost, dropFlowRuns, `PRAGMA user_version = 5`} {
		if _, err := db.ExecContext(t.Context(), stmt); err != nil {
			t.Fatal(err)
		}
	}
	must(t, db.Close())
	store := open(t, path, sqlite.Options{})
	if o, found, err := store.Owner(t.Context(), sqlite.OwnerDevice, "bob"); err != nil || !found || o != "bob" {
		t.Fatalf("owner lost by the upgrade: %q %v %v", o, found, err)
	}
	if _, err := store.PutSession(t.Context(), "bob", []byte(`{"id":"r","state":"booting"}`), nil); err != nil {
		t.Fatalf("session table after upgrade: %v", err)
	}
}

// Every writer goes through the lifecycle table: a refused change writes nothing, and a new session needs the old one over.
func TestSessionStoreRefusesIllegalChanges(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	ctx := t.Context()
	var refused *lifecycle.TransitionError
	put := func(doc string, gone bool) error {
		_, err := store.PutSession(ctx, "bob", []byte(doc), func([]byte) bool { return gone })
		if err != nil {
			return fmt.Errorf("put: %w", err)
		}
		return nil
	}
	merge := func(doc string, fields ...string) error {
		if _, _, err := store.MergeSession(ctx, "bob", []byte(doc), fields, nil); err != nil {
			return fmt.Errorf("merge: %w", err)
		}
		return nil
	}
	if err := put(`{"id":"a","state":"ready"}`, false); !errors.As(err, &refused) {
		t.Fatalf("a new record born ready: %v", err)
	}
	must(t, put(`{"id":"a","state":"booting"}`, false))
	if err := put(`{"id":"b","state":"booting"}`, false); !errors.As(err, &refused) {
		t.Fatalf("a live session replaced: %v", err)
	}
	must(t, merge(`{"id":"a","state":"ready","supervisor_pid":4}`, "state", "supervisor_pid"))
	must(t, merge(`{"id":"a","state":"ended","reaped":1}`, "state", "reaped"))
	for _, state := range []string{"ready", "launching", "stopping", "failed"} {
		if err := merge(`{"id":"a","state":"`+state+`","reaped":2}`, "state", "reaped"); !errors.As(err, &refused) || refused.From != "ended" {
			t.Fatalf("ended -> %s: %v", state, err)
		}
		if err := put(`{"id":"a","state":"`+state+`"}`, true); !errors.As(err, &refused) {
			t.Fatalf("ended -> %s by put: %v", state, err)
		}
	}
	if err := merge(`{"id":"a","state":null}`, "state"); !errors.As(err, &refused) {
		t.Fatalf("a state erased: %v", err)
	}
	must(t, merge(`{"id":"a","state":"ended","reaped":3}`, "state", "reaped")) // diagnostics on a finished record
	doc, _, _, err := store.Session(ctx, "bob")
	must(t, err)
	if string(doc) != `{"id":"a","reaped":3,"state":"ended","supervisor_pid":4}` {
		t.Fatalf("record %s", doc)
	}
	must(t, put(`{"id":"b","state":"booting"}`, false))
	must(t, merge(`{"id":"b","state":"first-ui"}`, "state"))
	must(t, put(`{"id":"c","state":"booting"}`, true)) // over a dead record that is not terminal
}

// Schema 7 moves the core's fence out of `generation`, which stays the app's frame count.
func TestSessionMigrationMovesTheFence(t *testing.T) {
	path := filepath.Join(t.TempDir(), "s.sqlite")
	first, err := sqlite.Open(t.Context(), path, sqlite.Options{})
	if err != nil {
		t.Fatal(err)
	}
	must(t, first.Close())
	db, err := sql.Open("sqlite", "file:"+path)
	if err != nil {
		t.Fatal(err)
	}
	for _, stmt := range []string{
		`INSERT INTO session_docs VALUES ('fenced', 'a', '{"id":"a","state":"failed","generation":2,"app_epoch":1}', 1, 0)`,
		`INSERT INTO session_docs VALUES ('frames', 'b', '{"id":"b","state":"ready","generation":3}', 1, 0)`,
		dropGesture, dropLaunchIndex, dropLaunch, dropLaunchDevice, dropLaunchOwner, dropLaunched, dropRunDocs, dropAppRecords, dropEnrollIDs, dropEnrollID, dropAppCost, dropFlowRuns, `PRAGMA user_version = 6`,
	} {
		if _, err := db.ExecContext(t.Context(), stmt); err != nil {
			t.Fatal(err)
		}
	}
	must(t, db.Close())
	store := open(t, path, sqlite.Options{})
	for key, want := range map[string]string{
		"fenced": `{"id":"a","state":"failed","fence":{"generation":2,"app_epoch":1}}`,
		"frames": `{"id":"b","state":"ready","generation":3}`,
	} {
		doc, _, _, err := store.Session(t.Context(), key)
		must(t, err)
		if string(doc) != want {
			t.Errorf("%s: %s, want %s", key, doc, want)
		}
	}
}

// A write that the disk holds up holds the one writer connection, inside its transaction. The reads (`_session get`, list, the
// owner check of every call) must still answer: on 12-07 a lab disk held a write for 10 s and every read queued behind it, so
// each device's watch loop timed out at once (BUG-session-store-timeout.md).
func TestReadsDoNotWaitForAHeldWrite(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	ctx := t.Context()
	_, err := store.PutSession(ctx, "bob", []byte(`{"id":"a","state":"booting"}`), nil)
	must(t, err)
	must(t, store.SetOwner(ctx, sqlite.OwnerDevice, "bob", "alice"))
	held, release := make(chan struct{}), make(chan struct{})
	wrote := make(chan error, 1)
	go func() {
		_, putErr := store.PutSession(ctx, "bob", []byte(`{"id":"b","state":"booting"}`), func([]byte) bool {
			close(held) // inside the write's transaction, on the writer connection
			<-release
			return true
		})
		wrote <- putErr
	}()
	select {
	case <-held:
	case early := <-wrote:
		t.Fatalf("the write ended before it was held: %v", early)
	}
	read, cancel := context.WithTimeout(ctx, 2*time.Second)
	defer cancel()
	doc, _, found, err := store.Session(read, "bob")
	if err != nil || !found || string(doc) != `{"id":"a","state":"booting"}` {
		t.Errorf("get during a held write: %q %v %v", doc, found, err)
	}
	if all, err := store.Sessions(read); err != nil || len(all) != 1 {
		t.Errorf("list during a held write: %v %v", all, err)
	}
	if owner, found, err := store.DeviceOwner(read, "bob"); err != nil || !found || owner != "alice" {
		t.Errorf("owner during a held write: %q %v %v", owner, found, err)
	}
	close(release)
	must(t, <-wrote)
	if doc, _, _, err := store.Session(ctx, "bob"); err != nil || string(doc) != `{"id":"b","state":"booting"}` {
		t.Fatalf("the read after the write sees it: %q %v", doc, err)
	}
}

// A reader that keeps what it read of all session records is told each one that changed since: a put, a merge that wrote and both
// sides of a swap. A merge that wrote nothing is no change.
func TestSessionsChangedSince(t *testing.T) {
	store, err := sqlite.Open(t.Context(), filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = store.Close() })
	put := func(key, id string) {
		t.Helper()
		if _, err := store.PutSession(t.Context(), key, []byte(`{"id":"`+id+`","state":"launching","device":"`+key+`"}`), nil); err != nil {
			t.Fatal(err)
		}
	}
	var mark uint64
	want := func(what string, keys ...string) {
		t.Helper()
		var got []string
		got, mark = store.SessionsChangedSince(mark)
		slices.Sort(got)
		if !slices.Equal(got, keys) {
			t.Fatalf("%s: changed %q, want %q", what, got, keys)
		}
	}
	want("a store nobody wrote to")
	put("a", "1")
	put("b", "2")
	want("two puts", "a", "b")
	want("nothing since")
	if wrote, _, err := store.MergeSession(t.Context(), "a", []byte(`{"id":"1","unit":"u"}`), []string{"unit"}, nil); err != nil || !wrote {
		t.Fatalf("merge: %v %v", wrote, err)
	}
	if wrote, _, err := store.MergeSession(t.Context(), "b", []byte(`{"id":"other","unit":"u"}`), []string{"unit"}, nil); err != nil || wrote {
		t.Fatalf("a merge of another session: %v %v", wrote, err)
	}
	want("a merge that wrote and one that did not, not the last one told before", "a")
	if err := store.SwapSessions(t.Context(), "a", "b", "1", "2"); err != nil {
		t.Fatal(err)
	}
	want("a swap", "a", "b")
}

// LiveSessions answers what a reader of every record would keep, whatever happened to the records since it was last asked: put, merged
// to an end, begun again under the same name, swapped, moved, forgotten.
func TestLiveSessionsAreAllThatAreNotOver(t *testing.T) {
	store, err := sqlite.Open(t.Context(), filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = store.Close() })
	same := func(what string) {
		t.Helper()
		all, err := store.Sessions(t.Context())
		if err != nil {
			t.Fatal(err)
		}
		maps.DeleteFunc(all, func(_ string, doc json.RawMessage) bool {
			var d struct{ State string }
			return json.Unmarshal(doc, &d) == nil && (d.State == "ended" || d.State == "failed")
		})
		live, err := store.LiveSessions(t.Context())
		if err != nil {
			t.Fatal(err)
		}
		if !maps.EqualFunc(live, all, func(a, b json.RawMessage) bool { return bytes.Equal(a, b) }) {
			t.Fatalf("%s: live %s, want %s", what, live, all)
		}
	}
	id := 0
	put := func(key, state string) {
		t.Helper()
		id++
		if _, err := store.PutSession(t.Context(), key, fmt.Appendf(nil, `{"id":"%d","state":%q,"device":%q}`, id, state, key),
			func([]byte) bool { return true }); err != nil {
			t.Fatal(err)
		}
	}
	merge := func(key, doc string, fields ...string) {
		t.Helper()
		if wrote, _, err := store.MergeSession(t.Context(), key, []byte(doc), fields, nil); err != nil || !wrote {
			t.Fatalf("merge %s: %v %v", doc, wrote, err)
		}
	}
	same("a store nobody wrote to")
	put("a", "launching")
	same("the first record")
	put("b", "launching")
	put("c", "launching")
	merge("b", `{"id":"2","state":"failed"}`, "state")
	same("one of three is over")
	merge("a", `{"id":"1","unit":"u"}`, "unit")
	same("a live one was written to")
	put("b", "launching")
	same("a name that was over is in use again")
	if err := store.SwapSessions(t.Context(), "a", "b", "1", "4"); err != nil {
		t.Fatal(err)
	}
	same("a swap")
	merge("c", `{"id":"3","state":"failed"}`, "state")
	if err := store.MoveSession(t.Context(), "c", "a", "4"); err != nil {
		t.Fatal(err)
	}
	same("a move to a name that was over")
	merge("c", `{"id":"4","state":"failed"}`, "state")
	if err := store.ForgetSession(t.Context(), "c"); err != nil {
		t.Fatal(err)
	}
	same("a record taken away")
	merge("b", `{"id":"1","state":"failed"}`, "state")
	same("nobody is up")
	put("d", "launching")
	same("a new name after that")
}

// Whoever wrote a record finds it in the live list as he left it, while others write and read (go test -race).
func TestLiveSessionsShowsEachWriterHisOwnWrite(t *testing.T) {
	store, err := sqlite.Open(t.Context(), filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = store.Close() })
	var writers sync.WaitGroup
	for w := range 4 {
		writers.Go(func() {
			key := fmt.Sprintf("d%d", w)
			for n := range 25 {
				id := fmt.Sprintf("%d-%d", w, n)
				for _, state := range []string{"launching", "failed"} {
					doc := fmt.Appendf(nil, `{"id":%q,"state":%q}`, id, state)
					var err error
					if state == "launching" {
						_, err = store.PutSession(t.Context(), key, doc, nil)
					} else {
						_, _, err = store.MergeSession(t.Context(), key, doc, []string{"state"}, nil)
					}
					live, readErr := store.LiveSessions(t.Context())
					if err != nil || readErr != nil {
						t.Errorf("%v %v", err, readErr)
						return
					}
					if got, up := live[key]; up != (state == "launching") || up && !strings.Contains(string(got), id) {
						t.Errorf("%s wrote %s, the live list has %q", key, doc, got)
						return
					}
				}
			}
		})
	}
	writers.Wait()
}

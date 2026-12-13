package sqlite_test

import (
	"errors"
	"fmt"
	"path/filepath"
	"testing"
	"time"

	"frostline/adapters/sqlite"
	"frostline/domain/domaintest"
	"frostline/ports"
)

func TestRunDocsPutGetReplace(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	ctx := t.Context()
	if _, found, err := store.RunDoc(ctx, "agent-1", ports.RunLastAction); err != nil || found {
		t.Fatalf("empty: %v %v", found, err)
	}
	must(t, store.PutRunDoc(ctx, "agent-1", ports.RunLastAction, []byte(`{"salt":"a"}`)))
	must(t, store.PutRunDoc(ctx, "agent-1", ports.RunHeldKeys, []byte(`{"keys":[]}`)))
	must(t, store.PutRunDoc(ctx, "agent-1", ports.RunLastAction, []byte(`{"salt":"b"}`)))
	doc, found, err := store.RunDoc(ctx, "agent-1", ports.RunLastAction)
	if err != nil || !found || string(doc) != `{"salt":"b"}` {
		t.Fatalf("replaced: %q %v %v", doc, found, err)
	}
	if doc, found, err = store.RunDoc(ctx, "agent-1", ports.RunHeldKeys); err != nil || !found || string(doc) != `{"keys":[]}` {
		t.Fatalf("a kind is its own document: %q %v %v", doc, found, err)
	}
	if _, found, err = store.RunDoc(ctx, "agent-2", ports.RunLastAction); err != nil || found {
		t.Fatalf("another run: %v %v", found, err)
	}
}

func TestRunDocsRefuseWhatTheTableNeverHolds(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	ctx := t.Context()
	for name, call := range map[string]func() error{
		"bad kind":      func() error { return store.PutRunDoc(ctx, "agent-1", "other", []byte(`{}`)) },
		"bad run":       func() error { return store.PutRunDoc(ctx, "../x", ports.RunLastAction, []byte(`{}`)) },
		"empty run":     func() error { return store.PutRunDoc(ctx, "", ports.RunLastAction, []byte(`{}`)) },
		"not an object": func() error { return store.PutRunDoc(ctx, "agent-1", ports.RunLastAction, []byte(`[1]`)) },
		"not json":      func() error { return store.PutRunDoc(ctx, "agent-1", ports.RunLastAction, []byte(`nope`)) },
		"too large": func() error {
			return store.PutRunDoc(ctx, "agent-1", ports.RunLastAction, append([]byte(`{"a":"`), make([]byte, sqlite.MaxSessionDoc)...))
		},
	} {
		if err := call(); !errors.Is(err, sqlite.ErrRunDoc) && !errors.Is(err, sqlite.ErrSessionRecord) {
			t.Errorf("%s: %v", name, err)
		}
	}
}

// The table does not grow without bound: past MaxRunDocs the least recently written are forgotten. All but the last few rows are
// written in one transaction of their own: a put counts the table, so MaxRunDocs puts one by one took 62 s of the race run
// (2026-12-11). The puts that reach and cross the bound are the store's own.
func TestRunDocsAreBounded(t *testing.T) {
	domaintest.NoneStarted(t)
	tick := int64(sqlite.MaxRunDocs)
	path := filepath.Join(t.TempDir(), "s.sqlite")
	store := open(t, path, sqlite.Options{Now: func() time.Time { tick++; return time.UnixMilli(tick) }})
	ctx := t.Context()
	const byStore = 4
	raw := rawDB(t, path)
	tx, err := raw.BeginTx(ctx, nil)
	must(t, err)
	for i := range sqlite.MaxRunDocs + 3 - byStore {
		if _, err := tx.ExecContext(ctx, `INSERT INTO run_docs (run_id, kind, doc, updated) VALUES (?, ?, '{}', ?)`,
			fmt.Sprintf("run-%d", i), string(ports.RunLastAction), i+1); err != nil {
			t.Fatal(err)
		}
	}
	must(t, tx.Commit())
	for i := sqlite.MaxRunDocs + 3 - byStore; i < sqlite.MaxRunDocs+3; i++ {
		must(t, store.PutRunDoc(ctx, fmt.Sprintf("run-%d", i), ports.RunLastAction, []byte(`{}`)))
	}
	for i := range 3 {
		if _, found, err := store.RunDoc(ctx, fmt.Sprintf("run-%d", i), ports.RunLastAction); err != nil || found {
			t.Errorf("run-%d is the oldest and should be forgotten: %v %v", i, found, err)
		}
	}
	if _, found, err := store.RunDoc(ctx, fmt.Sprintf("run-%d", sqlite.MaxRunDocs+2), ports.RunLastAction); err != nil || !found {
		t.Errorf("the newest was forgotten: %v %v", found, err)
	}
}

func TestRecentRunDocsAreNewestFirstAndBounded(t *testing.T) {
	var tick int64
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{Now: func() time.Time { tick++; return time.UnixMilli(tick) }})
	ctx := t.Context()
	for i := range 5 {
		must(t, store.PutRunDoc(ctx, fmt.Sprintf("run-%d", i), ports.RunSession, []byte(`{}`)))
	}
	must(t, store.PutRunDoc(ctx, "run-0", ports.RunLastAction, []byte(`{}`))) // another kind never shows
	must(t, store.PutRunDoc(ctx, "run-1", ports.RunSession, []byte(`{"again":true}`)))
	rows, err := store.RecentRunDocs(ctx, ports.RunSession, 3)
	must(t, err)
	if len(rows) != 3 || rows[0].Run != "run-1" || rows[1].Run != "run-4" || rows[2].Run != "run-3" || string(rows[0].Doc) != `{"again":true}` {
		t.Fatalf("recent %+v", rows)
	}
	if rows, err = store.RecentRunDocs(ctx, ports.RunSession, 1000); err != nil || len(rows) != 5 {
		t.Fatalf("all %d %v", len(rows), err)
	}
}

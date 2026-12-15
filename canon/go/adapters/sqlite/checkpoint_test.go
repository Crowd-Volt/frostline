package sqlite_test

import (
	"database/sql"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/adapters/sqlite"
	"frostline/ports"
)

// writeRunDocs commits n write transactions of about two pages each.
func writeRunDocs(t *testing.T, store *sqlite.Store, n int) {
	t.Helper()
	doc := []byte(`{"pad":"` + strings.Repeat("x", 6000) + `"}`)
	for i := range n {
		must(t, store.PutRunDoc(t.Context(), fmt.Sprintf("agent-%d", i), ports.RunLastAction, doc))
	}
}

// fileBytes is the size of the database file: only a checkpoint writes it, a commit appends to the WAL.
func fileBytes(t *testing.T, path string) int64 {
	t.Helper()
	fi, err := os.Stat(path)
	if err != nil || fi == nil {
		t.Fatalf("stat %s: %v", path, err)
	}
	return fi.Size()
}

// #3069: a commit never runs a checkpoint (its fsyncs held every write behind it for the disk); the core store's checkpointer
// does, on a connection of its own.
func TestCommitsDoNotCheckpoint(t *testing.T) {
	path := filepath.Join(t.TempDir(), "s.sqlite")
	store := open(t, path, sqlite.Options{CheckpointCommits: 1 << 30, CheckpointEvery: time.Hour})
	before := fileBytes(t, path)
	writeRunDocs(t, store, 1500) // about 3000 WAL pages: SQLite's autocheckpoint would have copied them at 1000
	if after := fileBytes(t, path); after > before+1<<20 {
		t.Fatalf("a commit checkpointed: the database file grew from %d to %d bytes with the checkpointer idle", before, after)
	}
}

func TestTheCheckpointerCopiesTheWAL(t *testing.T) {
	path := filepath.Join(t.TempDir(), "s.sqlite")
	store := open(t, path, sqlite.Options{CheckpointCommits: 100, CheckpointEvery: time.Hour})
	before := fileBytes(t, path)
	writeRunDocs(t, store, 600)
	deadline := time.Now().Add(20 * time.Second)
	for fileBytes(t, path) < before+1<<20 {
		if time.Now().After(deadline) {
			t.Fatalf("no checkpoint after 600 commits: the database file is %d bytes, %d at open", fileBytes(t, path), before)
		}
		time.Sleep(20 * time.Millisecond)
	}
}

func TestTheCheckpointerRunsOnItsPeriod(t *testing.T) {
	path := filepath.Join(t.TempDir(), "s.sqlite")
	store := open(t, path, sqlite.Options{CheckpointCommits: 1 << 30, CheckpointEvery: 50 * time.Millisecond})
	before := fileBytes(t, path)
	writeRunDocs(t, store, 300)
	deadline := time.Now().Add(20 * time.Second)
	for fileBytes(t, path) < before+1<<20 {
		if time.Now().After(deadline) {
			t.Fatalf("no timed checkpoint: the database file is %d bytes, %d at open", fileBytes(t, path), before)
		}
		time.Sleep(20 * time.Millisecond)
	}
}

// A reader that holds an old snapshot keeps the checkpointer from copying the WAL. Writes go on meanwhile and never wait for it
// (a RESTART or TRUNCATE checkpoint would hold them out); once the reader ends, the WAL is copied and the writer cuts its file
// back to the cap.
func TestAHeldReaderDoesNotLetTheWALGrowForever(t *testing.T) {
	path := filepath.Join(t.TempDir(), "s.sqlite")
	store := open(t, path, sqlite.Options{CheckpointCommits: 50, CheckpointEvery: 20 * time.Millisecond, CheckpointWALBytes: 1 << 20})
	ctx := t.Context()
	reader, err := sql.Open("sqlite", "file:"+path)
	must(t, err)
	defer func() { _ = reader.Close() }()
	held, err := reader.BeginTx(ctx, nil)
	must(t, err)
	var n int
	must(t, held.QueryRowContext(ctx, `SELECT count(*) FROM run_docs`).Scan(&n))
	doc := []byte(`{"pad":"` + strings.Repeat("x", 6000) + `"}`)
	var slowest time.Duration
	for i := range 600 {
		start := time.Now()
		must(t, store.PutRunDoc(ctx, fmt.Sprintf("agent-%d", i), ports.RunLastAction, doc))
		slowest = max(slowest, time.Since(start))
	}
	t.Logf("slowest write while the reader held the WAL: %v (a write that waited past its busy wait failed above)", slowest)
	wal := path + "-wal"
	if fileBytes(t, wal) < 2<<20 {
		t.Fatalf("the held reader did not keep the WAL: %d bytes", fileBytes(t, wal))
	}
	must(t, held.Rollback())
	deadline := time.Now().Add(20 * time.Second)
	for i := 600; fileBytes(t, wal) > 1<<20; i++ {
		if time.Now().After(deadline) {
			t.Fatalf("the WAL was not cut back after the reader ended: %d bytes", fileBytes(t, wal))
		}
		must(t, store.PutRunDoc(ctx, fmt.Sprintf("agent-%d", i), ports.RunLastAction, []byte(`{"a":1}`)))
		time.Sleep(20 * time.Millisecond)
	}
}

// A core that died with a long WAL starts with an empty one: Open copies it all and empties the file before it serves.
func TestOpenEmptiesALongWAL(t *testing.T) {
	path := filepath.Join(t.TempDir(), "s.sqlite")
	// another connection stays open, so the store's close is not the last and leaves its WAL as a core that died would
	other, err := sql.Open("sqlite", "file:"+path)
	must(t, err)
	defer func() { _ = other.Close() }()
	store, err := sqlite.Open(t.Context(), path, sqlite.Options{CheckpointCommits: 1 << 30, CheckpointEvery: time.Hour})
	if err != nil || store == nil {
		t.Fatalf("open: %v", err)
	}
	var n int
	must(t, other.QueryRowContext(t.Context(), `SELECT count(*) FROM run_docs`).Scan(&n)) // it reads the WAL from now on
	writeRunDocs(t, store, 600)
	must(t, store.Close())
	wal := path + "-wal"
	if fileBytes(t, wal) < 2<<20 {
		t.Fatalf("no long WAL to start from: %d bytes", fileBytes(t, wal))
	}
	store = open(t, path, sqlite.Options{CheckpointCommits: 1 << 30, CheckpointEvery: time.Hour})
	if got := fileBytes(t, wal); got != 0 {
		t.Fatalf("the WAL is %d bytes after open, want it emptied", got)
	}
	doc, found, err := store.RunDoc(t.Context(), "agent-599", ports.RunLastAction)
	if err != nil || !found || len(doc) < 6000 {
		t.Fatalf("a write from before the open: %d bytes found %v err %v", len(doc), found, err)
	}
}

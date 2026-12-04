package sqlite_test

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"path/filepath"
	"sync"
	"testing"
	"time"

	"frostline/adapters/sqlite"
	"frostline/ports"
)

// Many opens of one new database at once, each with its own handle as separate processes have: every one succeeds and writes.
// The switch to WAL is the lock SQLite does not wait for (busy_timeout never runs), so without a retry some of them fail with
// SQLITE_BUSY. Several rounds, since one round can win the race by luck.
func TestANewDatabaseOpensForEveryoneAtOnce(t *testing.T) {
	for name, openOne := range map[string]func(path string, i int) error{
		"core store": func(path string, _ int) error {
			store, err := sqlite.Open(t.Context(), path, sqlite.Options{})
			if err != nil {
				return fmt.Errorf("open: %w", err)
			}
			return errors.Join(store.Close())
		},
		"serve tokens": func(path string, i int) error {
			store, err := sqlite.OpenServeTokens(t.Context(), path)
			if err != nil {
				return fmt.Errorf("open: %w", err)
			}
			token := serveToken(i)
			return errors.Join(store.AddServeToken(t.Context(), &token), store.Close())
		},
	} {
		t.Run(name, func(t *testing.T) {
			dir := t.TempDir()
			for round := range 10 {
				path := filepath.Join(dir, fmt.Sprintf("%d.sqlite", round))
				var wg sync.WaitGroup
				errs := make([]error, 16)
				for i := range errs {
					wg.Add(1)
					go func() {
						defer wg.Done()
						errs[i] = openOne(path, i)
					}()
				}
				wg.Wait()
				for i, err := range errs {
					if err != nil {
						t.Fatalf("round %d, open %d: %v", round, i, err)
					}
				}
			}
		})
	}
}

// Another process holding the lock for longer than one statement waits (2 s) is not a failure of the open: on a loaded box 16
// openers queued behind each other's writes for longer than that ("begin: database is locked", 2026-12-03). A new database
// waits in the WAL switch and the migrations; an existing one in the boot reconcile, which every open of the core store runs.
func TestAnOpenOutlastsAnotherProcessHoldingTheLock(t *testing.T) {
	t.Parallel()
	for _, c := range []struct {
		name, lock string
		existing   bool
	}{{"a new database", "BEGIN EXCLUSIVE", false}, {"an existing database", "BEGIN IMMEDIATE", true}} {
		t.Run(c.name, func(t *testing.T) {
			t.Parallel()
			path := filepath.Join(t.TempDir(), "held.sqlite")
			openOnce := func() error {
				store, err := sqlite.Open(t.Context(), path, sqlite.Options{})
				if err != nil {
					return fmt.Errorf("open: %w", err)
				}
				return errors.Join(store.Close())
			}
			if c.existing {
				if err := openOnce(); err != nil {
					t.Fatal(err)
				}
			}
			other, err := sql.Open("sqlite", path)
			if err != nil {
				t.Fatal(err)
			}
			t.Cleanup(func() { _ = other.Close() })
			other.SetMaxOpenConns(1)
			if _, err := other.ExecContext(t.Context(), c.lock); err != nil {
				t.Fatal(err)
			}
			opened := make(chan error, 1)
			go func() { opened <- openOnce() }()
			select {
			case err := <-opened:
				t.Fatalf("the open did not wait for the lock: %v", err)
			case <-time.After(3 * time.Second): // the span under test: past one statement's wait
			}
			if _, err := other.ExecContext(t.Context(), "COMMIT"); err != nil {
				t.Fatal(err)
			}
			if err := <-opened; err != nil {
				t.Fatalf("the open after the lock was released: %v", err)
			}
		})
	}
}

// A member's serve and their token commands write one database at once, so a write that follows a successful open waits behind
// the other writers too: "round 4, open 12: sqlite: begin: database is locked" was the token added right after its open
// (2026-12-04, a slow disk under 16 writers).
func TestAServeTokenWriteOutlastsAnotherWriterHoldingTheLock(t *testing.T) {
	t.Parallel()
	row := serveToken(1)
	wrapped := func(err error) error {
		if err != nil {
			return fmt.Errorf("write: %w", err)
		}
		return nil
	}
	for name, write := range map[string]func(context.Context, ports.ServeTokenBook) error{
		"add": func(ctx context.Context, book ports.ServeTokenBook) error {
			return wrapped(book.AddServeToken(ctx, &row))
		},
		"revoke": func(ctx context.Context, book ports.ServeTokenBook) error {
			_, err := book.RevokeServeToken(ctx, "none")
			return wrapped(err)
		},
		"replace": func(ctx context.Context, book ports.ServeTokenBook) error {
			return wrapped(book.ReplaceServeTokens(ctx, []ports.ServeToken{row}))
		},
	} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			path := filepath.Join(t.TempDir(), "serve.sqlite")
			book, err := sqlite.OpenServeTokens(t.Context(), path)
			if err != nil {
				t.Fatal(err)
			}
			t.Cleanup(func() { _ = book.Close() })
			other, err := sql.Open("sqlite", path)
			if err != nil {
				t.Fatal(err)
			}
			t.Cleanup(func() { _ = other.Close() })
			other.SetMaxOpenConns(1)
			if _, err := other.ExecContext(t.Context(), "BEGIN IMMEDIATE"); err != nil {
				t.Fatal(err)
			}
			written := make(chan error, 1)
			go func() { written <- write(t.Context(), book) }()
			select {
			case err := <-written:
				t.Fatalf("the write did not wait for the lock: %v", err)
			case <-time.After(3 * time.Second): // the span under test: past one statement's wait
			}
			if _, err := other.ExecContext(t.Context(), "COMMIT"); err != nil {
				t.Fatal(err)
			}
			if err := <-written; err != nil {
				t.Fatalf("the write after the lock was released: %v", err)
			}
		})
	}
}

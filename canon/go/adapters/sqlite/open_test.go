package sqlite_test

import (
	"errors"
	"fmt"
	"path/filepath"
	"sync"
	"testing"

	"frostline/adapters/sqlite"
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

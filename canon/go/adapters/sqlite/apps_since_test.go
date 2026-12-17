package sqlite_test

import (
	"database/sql"
	"path/filepath"
	"testing"
	"time"

	"frostline/adapters/sqlite"
)

// launchesSinceRow is the store's own record of when it began keeping app launches, read as the table holds it (ms; -1: none).
func launchesSinceRow(t *testing.T, path string) int64 {
	t.Helper()
	raw, err := sql.Open("sqlite", "file:"+path)
	must(t, err)
	defer func() { must(t, raw.Close()) }()
	var ms int64
	switch err := raw.QueryRowContext(t.Context(), `SELECT value FROM meta WHERE key = 'app_launches_since'`).Scan(&ms); err {
	case nil:
		return ms
	case sql.ErrNoRows:
		return -1
	default:
		t.Fatal(err)
		return 0
	}
}

// The upgrade from a core that kept no app launches (schema 11, alpha-4.38.33.1): the store records when launches began to be
// kept at the first open by a core that keeps them, and keeps that time across later opens, so an app filed long before then is
// not called unused for want of launches nobody recorded (lifecycleverbs/unused.go).
func TestAppLaunchesAreKeptFromTheFirstOpenOfACoreThatKeepsThem(t *testing.T) {
	path := filepath.Join(t.TempDir(), "s.sqlite")
	first, err := sqlite.Open(t.Context(), path, sqlite.Options{})
	if err != nil {
		t.Fatal(err)
	}
	must(t, first.Close())
	raw, err := sql.Open("sqlite", "file:"+path)
	must(t, err)
	// back to schema 11: undo 13 (the invite code id) and 12 (the launch columns)
	for _, stmt := range []string{`DROP INDEX enroll_codes_id`, `ALTER TABLE enroll_codes DROP COLUMN id`,
		`ALTER TABLE app_records DROP COLUMN launched`, `ALTER TABLE app_records DROP COLUMN warned`,
		`DELETE FROM meta WHERE key = 'app_launches_since'`, dropAppCost, dropFlowRuns, `PRAGMA user_version = 11`,
		`INSERT INTO app_records (entry, updated) VALUES ('cv', 1)`} {
		if _, execErr := raw.ExecContext(t.Context(), stmt); execErr != nil {
			t.Fatal(execErr)
		}
	}
	must(t, raw.Close())

	upgraded := time.UnixMilli(1_765_000_000_000)
	store, err := sqlite.Open(t.Context(), path, sqlite.Options{Now: func() time.Time { return upgraded }})
	if err != nil {
		t.Fatal(err)
	}
	must(t, store.Close())
	if got := launchesSinceRow(t, path); got != upgraded.UnixMilli() {
		t.Fatalf("after the upgrade: launches kept since %d, want %d", got, upgraded.UnixMilli())
	}
	store = open(t, path, sqlite.Options{Now: func() time.Time { return upgraded.Add(30 * 24 * time.Hour) }})
	if got := launchesSinceRow(t, path); got != upgraded.UnixMilli() {
		t.Fatalf("a later open moved it: %d, want %d", got, upgraded.UnixMilli())
	}
	rec, found, err := store.AppRecord(t.Context(), "cv")
	if err != nil || !found || !rec.Launched.IsZero() {
		t.Fatalf("the old row: %+v %v %v", rec, found, err)
	}
}

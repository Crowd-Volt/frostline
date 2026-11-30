package sqlite_test

import (
	"database/sql"
	"errors"
	"path/filepath"
	"reflect"
	"testing"

	"frostline/adapters/sqlite"
)

func TestOwnersSetGetClearList(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	ctx := t.Context()
	if _, found, err := store.Owner(ctx, sqlite.OwnerDevice, "bob"); err != nil || found {
		t.Fatalf("empty table: found=%v err=%v", found, err)
	}
	must(t, store.SetOwner(ctx, sqlite.OwnerDevice, "bob", "bob"))
	must(t, store.SetOwner(ctx, sqlite.OwnerDevice, "u1001-x", "alice"))
	must(t, store.SetOwner(ctx, sqlite.OwnerRun, "agent-20261126T140131-714082104-bob", "bob"))
	must(t, store.SetOwner(ctx, sqlite.OwnerDevice, "bob", "carol")) // a later up replaces the owner
	if o, found, err := store.Owner(ctx, sqlite.OwnerDevice, "bob"); err != nil || !found || o != "carol" {
		t.Fatalf("owner of bob: %q %v %v", o, found, err)
	}
	devices, err := store.Owners(ctx, sqlite.OwnerDevice)
	must(t, err)
	if want := map[string]string{"bob": "carol", "u1001-x": "alice"}; !reflect.DeepEqual(devices, want) {
		t.Fatalf("device owners %v, want %v", devices, want)
	}
	must(t, store.ClearOwner(ctx, sqlite.OwnerRun, "agent-20261126T140131-714082104-bob"))
	runs, err := store.Owners(ctx, sqlite.OwnerRun)
	must(t, err)
	if len(runs) != 0 {
		t.Fatalf("cleared run still listed: %v", runs)
	}
}

func TestOwnersRefuseMalformedRecords(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	ctx := t.Context()
	for _, c := range []struct {
		kind        sqlite.OwnerKind
		name, owner string
	}{
		{sqlite.OwnerDevice, "../bob", "alice"},
		{sqlite.OwnerDevice, "bob/x", "alice"},
		{sqlite.OwnerDevice, "", "alice"},
		{sqlite.OwnerDevice, "bob", ""},
		{sqlite.OwnerDevice, "bob", "al ice"},
		{sqlite.OwnerDevice, "bob", "-alice"},
		{sqlite.OwnerRun, "a..b", "alice"},
		{sqlite.OwnerRun, ".hidden", "alice"},
		{"slot", "d1", "alice"},
	} {
		if err := store.SetOwner(ctx, c.kind, c.name, c.owner); !errors.Is(err, sqlite.ErrOwnerRecord) {
			t.Errorf("SetOwner(%q, %q, %q) = %v, want ErrOwnerRecord", c.kind, c.name, c.owner, err)
		}
	}
	if _, err := store.Owners(ctx, "slot"); !errors.Is(err, sqlite.ErrOwnerRecord) {
		t.Errorf("Owners(slot) = %v", err)
	}
}

func TestImportLegacyOwnersRunsOnce(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	ctx := t.Context()
	must(t, store.SetOwner(ctx, sqlite.OwnerDevice, "bob", "bob")) // recorded by this core before the import ran
	done, err := store.ImportLegacyOwners(ctx, []sqlite.OwnerRecord{
		{Kind: sqlite.OwnerDevice, Name: "bob", Owner: "alice"}, // the table wins over a file
		{Kind: sqlite.OwnerDevice, Name: "alice", Owner: "alice"},
		{Kind: sqlite.OwnerRun, Name: "r1", Owner: "alice"},
	})
	if err != nil || !done {
		t.Fatalf("first import: done=%v err=%v", done, err)
	}
	if imported, merr := store.LegacyOwnersImported(ctx); merr != nil || !imported {
		t.Fatalf("marker: %v %v", imported, merr)
	}
	// A file planted after the import is never read again.
	done, err = store.ImportLegacyOwners(ctx, []sqlite.OwnerRecord{{Kind: sqlite.OwnerDevice, Name: "carol", Owner: "alice"}})
	if err != nil || done {
		t.Fatalf("second import: done=%v err=%v", done, err)
	}
	devices, err := store.Owners(ctx, sqlite.OwnerDevice)
	must(t, err)
	if want := map[string]string{"alice": "alice", "bob": "bob"}; !reflect.DeepEqual(devices, want) {
		t.Fatalf("device owners %v, want %v", devices, want)
	}
	if _, ierr := store.ImportLegacyOwners(ctx, []sqlite.OwnerRecord{{Kind: sqlite.OwnerDevice, Name: "x/y", Owner: "a"}}); !errors.Is(ierr, sqlite.ErrOwnerRecord) {
		t.Fatalf("malformed import record: %v", ierr)
	}
}

// A database a schema-3 core made gains the owners table on open; its sessions and journal stay as they were.
func TestOwnersMigrationFromSchema3(t *testing.T) {
	path := filepath.Join(t.TempDir(), "s.sqlite")
	first, err := sqlite.Open(t.Context(), path, sqlite.Options{})
	if err != nil {
		t.Fatal(err)
	}
	must(t, first.Close())
	raw, err := sql.Open("sqlite", "file:"+path)
	must(t, err)
	for _, stmt := range []string{`DROP TABLE owners`, `DROP TABLE enroll_codes`, `DROP TABLE session_docs`, `DROP TABLE boot_records`, dropGesture, `PRAGMA user_version = 3`,
		`UPDATE meta SET value = 3 WHERE key = 'compat_floor'`} {
		if _, err := raw.ExecContext(t.Context(), stmt); err != nil {
			t.Fatal(err)
		}
	}
	must(t, raw.Close())
	store := open(t, path, sqlite.Options{})
	ctx := t.Context()
	if imported, err := store.LegacyOwnersImported(ctx); err != nil || imported {
		t.Fatalf("an upgraded database has not imported yet: %v %v", imported, err)
	}
	must(t, store.SetOwner(ctx, sqlite.OwnerDevice, "bob", "bob"))
	if o, found, err := store.Owner(ctx, sqlite.OwnerDevice, "bob"); err != nil || !found || o != "bob" {
		t.Fatalf("owner after migration: %q %v %v", o, found, err)
	}
	if sqlite.SchemaVersion() != 9 {
		t.Fatalf("schema version %d", sqlite.SchemaVersion())
	}
}

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

// A claim is one statement: the first account to ask owns a free device, the same account asking again still does, and no other
// account ever takes it from them (an `up` is the one writer that replaces).
func TestClaimDeviceOwnerNeverTakesAnotherAccountsDevice(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	ctx := t.Context()
	for _, step := range []struct {
		account string
		owned   bool
	}{{"alice", true}, {"alice", true}, {"bob", false}, {"carol", false}} {
		owned, err := store.ClaimDeviceOwner(ctx, "a-s1", step.account)
		if err != nil || owned != step.owned {
			t.Fatalf("%s claims a-s1: owned %v err %v, want %v", step.account, owned, err, step.owned)
		}
	}
	if o, found, err := store.Owner(ctx, sqlite.OwnerDevice, "a-s1"); err != nil || !found || o != "alice" {
		t.Fatalf("owner of a-s1: %q %v %v", o, found, err)
	}
	if _, err := store.ClaimDeviceOwner(ctx, "../x", "alice"); !errors.Is(err, sqlite.ErrOwnerRecord) {
		t.Fatalf("a bad device name: %v", err)
	}
}

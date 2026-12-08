package sqlite_test

import (
	"errors"
	"path/filepath"
	"testing"
	"time"

	"frostline/adapters/sqlite"
	"frostline/ports"
)

func str(s string) *string { return &s }

func TestAppRecordsAddLaunchAndDelete(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	ctx := t.Context()
	if _, found, err := store.AppRecord(ctx, "Demo"); err != nil || found {
		t.Fatalf("empty: %v %v", found, err)
	}
	must(t, store.PutAppAdded(ctx, "Demo", str("alice"), []byte(`{"sig":"tree:1","copy":"c","at":1}`)))
	must(t, store.PutAppLaunch(ctx, "Demo", []byte(`{"recipe":{"minutes":5,"_owner":"alice"}}`)))
	// A repeated add replaces the adder and the source and leaves the recipe.
	must(t, store.PutAppAdded(ctx, "Demo", str("bob"), nil))
	rec, found, err := store.AppRecord(ctx, "Demo")
	must(t, err)
	if !found || rec.AddedBy == nil || *rec.AddedBy != "bob" || rec.Source != nil || string(rec.Launch) != `{"recipe":{"minutes":5,"_owner":"alice"}}` {
		t.Fatalf("record %+v", rec)
	}
	must(t, store.PutAppAdded(ctx, "Demo", nil, []byte(`{"sig":"s"}`)))
	if rec, _, _ = store.AppRecord(ctx, "Demo"); rec.AddedBy != nil || string(rec.Source) != `{"sig":"s"}` {
		t.Fatalf("a cleared adder: %+v", rec)
	}
	must(t, store.PutAppSource(ctx, "Demo", []byte(`{"sig":"s2"}`)))
	must(t, store.PutAppSource(ctx, "Gone", []byte(`{"sig":"x"}`))) // an entry without a row gets none
	if _, found, _ = store.AppRecord(ctx, "Gone"); found {
		t.Fatal("PutAppSource made a row")
	}
	all, err := store.AppRecords(ctx)
	must(t, err)
	if len(all) != 1 || string(all["Demo"].Source) != `{"sig":"s2"}` {
		t.Fatalf("records %+v", all)
	}
	must(t, store.DeleteApp(ctx, "Demo"))
	if _, found, _ = store.AppRecord(ctx, "Demo"); found {
		t.Fatal("a deleted app keeps its record")
	}
}

func TestAppRecordsRefuseWhatTheTableNeverHolds(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	ctx := t.Context()
	for name, call := range map[string]func() error{
		"empty entry":   func() error { return store.PutAppLaunch(ctx, "", []byte(`{}`)) },
		"dot entry":     func() error { return store.PutAppLaunch(ctx, ".hidden", []byte(`{}`)) },
		"deep entry":    func() error { return store.PutAppLaunch(ctx, "a/b/c", []byte(`{}`)) },
		"dotdot":        func() error { return store.PutAppLaunch(ctx, "alice/..", []byte(`{}`)) },
		"nul":           func() error { return store.PutAppLaunch(ctx, "a\x00b", []byte(`{}`)) },
		"bad owner":     func() error { return store.PutAppLaunch(ctx, "al ice/Demo", []byte(`{}`)) },
		"bad adder":     func() error { return store.PutAppAdded(ctx, "Demo", str("a b"), nil) },
		"not an object": func() error { return store.PutAppLaunch(ctx, "Demo", []byte(`[1]`)) },
		"oversize": func() error {
			return store.PutAppLaunch(ctx, "Demo", append([]byte(`{"a":"`), make([]byte, sqlite.MaxAppDoc)...))
		},
		"source of junk": func() error { return store.PutAppAdded(ctx, "Demo", nil, []byte(`nope`)) },
	} {
		if err := call(); !errors.Is(err, sqlite.ErrAppRecord) && !errors.Is(err, sqlite.ErrSessionRecord) {
			t.Errorf("%s: %v", name, err)
		}
	}
	if all, err := store.AppRecords(ctx); err != nil || len(all) != 0 {
		t.Fatalf("a refused write left rows: %v %v", all, err)
	}
}

// An import takes every field the file set and leaves the others.
func TestAppRecordsImport(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	ctx := t.Context()
	must(t, store.PutAppAdded(ctx, "Demo", str("alice"), []byte(`{"sig":"old"}`)))
	must(t, store.ImportApps(ctx, []ports.AppRecord{
		{Entry: "Demo", Source: []byte(`{"sig":"new"}`)},
		{Entry: "alice/Mine", Launch: []byte(`{"recipe":{}}`)},
	}))
	demo, _, _ := store.AppRecord(ctx, "Demo")
	if demo.AddedBy == nil || *demo.AddedBy != "alice" || string(demo.Source) != `{"sig":"new"}` {
		t.Fatalf("an import replaces the fields the file set and keeps the rest: %+v", demo)
	}
}

// An up's launch time and an unused-app warning are kept on the app's record (a row is made for an app with none); an add of
// the same name leaves them, and the warning of several apps is one write.
func TestAppRecordsKeepLaunchedAndWarned(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	ctx := t.Context()
	at := time.UnixMilli(1_765_000_000_000)
	must(t, store.PutAppLaunched(ctx, "alice/cv", at))
	must(t, store.PutAppAdded(ctx, "alice/cv", nil, []byte(`{"sig":"s"}`)))
	must(t, store.PutAppWarned(ctx, []string{"alice/cv", "alice/old"}, at.Add(time.Hour)))
	all, err := store.AppRecords(ctx)
	must(t, err)
	cv, old := all["alice/cv"], all["alice/old"]
	if !cv.Launched.Equal(at) || !cv.Warned.Equal(at.Add(time.Hour)) || string(cv.Source) != `{"sig":"s"}` {
		t.Fatalf("alice/cv %+v", cv)
	}
	if !old.Launched.IsZero() || !old.Warned.Equal(at.Add(time.Hour)) {
		t.Fatalf("alice/old %+v", old)
	}
	if err := store.PutAppWarned(ctx, []string{"alice/ok", "../x"}, at); !errors.Is(err, sqlite.ErrAppRecord) {
		t.Fatalf("a bad entry: %v", err)
	}
	if _, found, _ := store.AppRecord(ctx, "alice/ok"); found {
		t.Fatal("a refused warning wrote a row")
	}
}

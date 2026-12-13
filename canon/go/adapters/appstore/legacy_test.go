//go:build linux

package appstore

import (
	"os"
	"path/filepath"
	"testing"
)

func legacyApp(t *testing.T, s Store, rel string, files map[string]string) {
	t.Helper()
	dir := filepath.Join(s.State, "apps", filepath.Dir(rel))
	if err := os.MkdirAll(filepath.Join(dir, filepath.Base(rel)+".app"), 0o700); err != nil {
		t.Fatal(err)
	}
	for suffix, body := range files {
		if err := os.WriteFile(filepath.Join(dir, filepath.Base(rel)+suffix), []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
	}
}

// The core moves an older kit's sidecar files into the store when it starts, and removes them: a box on alpha-4.38.8 keeps who added
// each shared app, where each came from and each stored recipe.
func TestLegacySidecarsAreImportedOnce(t *testing.T) {
	s := testStore(t)
	legacyApp(t, s, "Demo", map[string]string{legacyAdded: `{"by": "alice"}`, legacySource: `{"sig": "tree:1", "copy": "c", "at": 5}`,
		legacyLaunch: `{"recipe": {"variant": "lean", "_owner": "alice"}}`})
	legacyApp(t, s, "alice/Mine", map[string]string{legacyLaunch: `{"recipe": {}}`})
	legacyApp(t, s, "Unowned", map[string]string{legacyAdded: `{"by": null}`})
	n, err := s.ImportLegacy(t.Context())
	if err != nil || n != 3 {
		t.Fatalf("imported %d apps: %v", n, err)
	}
	demo, found, err := s.Book.AppRecord(t.Context(), "Demo")
	if err != nil || !found || demo.AddedBy == nil || *demo.AddedBy != "alice" || string(demo.Source) != `{"sig": "tree:1", "copy": "c", "at": 5}` ||
		string(demo.Launch) != `{"recipe": {"variant": "lean", "_owner": "alice"}}` {
		t.Fatalf("Demo: %+v %v %v", demo, found, err)
	}
	if mine, _, _ := s.Book.AppRecord(t.Context(), "alice/Mine"); string(mine.Launch) != `{"recipe": {}}` || mine.AddedBy != nil {
		t.Fatalf("alice/Mine: %+v", mine)
	}
	if un, found, _ := s.Book.AppRecord(t.Context(), "Unowned"); !found || un.AddedBy != nil {
		t.Fatalf("Unowned: %+v %v", un, found)
	}
	for _, dir := range []string{"", "alice"} {
		for _, name := range names(t, filepath.Join(s.State, "apps", dir)) {
			if filepath.Ext(name) == ".json" {
				t.Errorf("%s/%s was left behind", dir, name)
			}
		}
	}
	if n, err = s.ImportLegacy(t.Context()); err != nil || n != 0 {
		t.Fatalf("a second import: %d %v", n, err)
	}
}

// A file no kit wrote is never read as a record: a link, a sidecar of an app that is gone, a document that is not an object, an
// adder that is no account name.
func TestLegacySidecarsThatAreNotRecordsAreDroppedNotTaken(t *testing.T) {
	s := testStore(t)
	outside := filepath.Join(t.TempDir(), "elsewhere.json")
	if err := os.WriteFile(outside, []byte(`{"by": "mallory"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	legacyApp(t, s, "Linked", nil)
	if err := os.Symlink(outside, filepath.Join(s.State, "apps", "Linked"+legacyAdded)); err != nil {
		t.Fatal(err)
	}
	legacyApp(t, s, "Junk", map[string]string{legacyLaunch: `[1,2]`, legacySource: `not json`, legacyAdded: `{"by": "a b/../c"}`})
	if err := os.WriteFile(filepath.Join(s.State, "apps", "Gone"+legacyAdded), []byte(`{"by": "alice"}`), 0o600); err != nil { // no Gone.app
		t.Fatal(err)
	}
	if _, err := s.ImportLegacy(t.Context()); err != nil {
		t.Fatal(err)
	}
	all, err := s.Book.AppRecords(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	for entry, rec := range all {
		if rec.AddedBy != nil || rec.Launch != nil || rec.Source != nil {
			t.Errorf("%s took %+v from a file that is no record", entry, rec)
		}
	}
	if left := names(t, filepath.Join(s.State, "apps")); len(left) != 3 { // the lock and the two app folders
		t.Fatalf("the registry holds %v", left)
	}
	if got, _ := os.ReadFile(outside); string(got) != `{"by": "mallory"}` { //nolint:gosec // the test's own file
		t.Fatalf("the link's target changed: %q", got)
	}
}

// A sidecar that appears after the import is never read: a device that can write the registry's folder could plant one (the
// import ran once, and an install.sh rollback is what makes it run again).
func TestASidecarPlantedAfterTheImportIsNeverTaken(t *testing.T) {
	s := testStore(t)
	legacyApp(t, s, "Demo", nil)
	if n, err := s.ImportLegacy(t.Context()); err != nil || n != 0 {
		t.Fatalf("the first import: %d %v", n, err)
	}
	if err := os.WriteFile(filepath.Join(s.State, "apps", "Demo"+legacyAdded), []byte(`{"by": "mallory"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if n, err := s.ImportLegacy(t.Context()); err != nil || n != 0 {
		t.Fatalf("a later import: %d %v", n, err)
	}
	if rec, found, _ := s.Book.AppRecord(t.Context(), "Demo"); found && rec.AddedBy != nil {
		t.Fatalf("a planted adder was taken: %+v", rec)
	}
}

// A hard-linked sidecar is not a record a kit wrote.
func TestAHardLinkedSidecarIsDroppedNotTaken(t *testing.T) {
	s := testStore(t)
	legacyApp(t, s, "Demo", nil)
	other := filepath.Join(t.TempDir(), "x.json")
	if err := os.WriteFile(other, []byte(`{"by": "mallory"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Link(other, filepath.Join(s.State, "apps", "Demo"+legacyAdded)); err != nil {
		t.Skip("no hard links here")
	}
	if _, err := s.ImportLegacy(t.Context()); err != nil {
		t.Fatal(err)
	}
	if rec, found, _ := s.Book.AppRecord(t.Context(), "Demo"); found && rec.AddedBy != nil {
		t.Fatalf("a hard-linked adder was taken: %+v", rec)
	}
}

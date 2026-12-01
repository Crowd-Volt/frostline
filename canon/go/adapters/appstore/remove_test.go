//go:build linux

package appstore

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/domain/lifecycle"
	"frostline/ports"
)

// fileApp files the good app under name for owner ("" = shared) with the records an add leaves, and answers its entry.
func fileApp(t *testing.T, s Store, owner string, p *ports.AppPlan) string {
	t.Helper()
	st := mustStage(t, s, tarOf(t, goodApp()))
	defer func() { _ = st.Close() }()
	p.Owner = owner
	added, err := s.Install(st, p)
	if err != nil {
		t.Fatal(err)
	}
	return strings.TrimSuffix(strings.TrimPrefix(added.Path, filepath.Join(s.State, "apps")+"/"), ".app")
}

func picks(rel string) *ports.AppRemoval {
	return &ports.AppRemoval{Pick: func() (string, bool) { return rel, true }}
}

func names(t *testing.T, dir string) []string {
	t.Helper()
	entries, err := os.ReadDir(dir)
	if err != nil {
		t.Fatal(err)
	}
	var out []string
	for _, e := range entries {
		out = append(out, e.Name())
	}
	return out
}

func TestRemoveTakesTheAppItsRecordsAndAnEmptiedOwnerFolder(t *testing.T) {
	s := testStore(t)
	rel := fileApp(t, s, "alice", &ports.AppPlan{Sig: "tree:abc"})
	apps := filepath.Join(s.State, "apps")
	if err := s.Book.PutAppLaunch(t.Context(), "alice/Demo", []byte(`{"recipe":{}}`)); err != nil {
		t.Fatal(err)
	}
	if err := s.Book.PutAppLaunch(t.Context(), "alice/Other", []byte(`{}`)); err != nil { // another app's record stays
		t.Fatal(err)
	}
	got, err := s.Remove(picks(rel))
	if err != nil || got.Path != filepath.Join(apps, "alice", "Demo.app") {
		t.Fatalf("removed %+v, %v", got, err)
	}
	if _, err = os.Stat(filepath.Join(apps, "alice")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("the owner's emptied folder is still there: %v", err)
	}
	if _, found, _ := s.Book.AppRecord(t.Context(), "alice/Demo"); found {
		t.Fatal("a removed app keeps its records")
	}
	if _, found, _ := s.Book.AppRecord(t.Context(), "alice/Other"); !found {
		t.Fatal("another app's record went with it")
	}
	if left := names(t, apps); len(left) != 1 || left[0] != ".app-install.lock" {
		t.Fatalf("the registry holds %v: no moved tree may be left", left)
	}
	// the owner's last app takes its folder
	if err = s.Book.DeleteApp(t.Context(), "alice/Other"); err != nil {
		t.Fatal(err)
	}
	rel = fileApp(t, s, "alice", &ports.AppPlan{})
	if _, err = s.Remove(picks(rel)); err != nil {
		t.Fatal(err)
	}
	if _, err = os.Stat(filepath.Join(apps, "alice")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("the emptied owner folder is still there: %v", err)
	}
	if _, err = s.Remove(picks(rel)); !errors.Is(err, ports.ErrNoApp) { // a repeat finds nothing
		t.Fatalf("a second remove answered %v", err)
	}
}

func TestASharedAppsRecordsGoWithIt(t *testing.T) {
	s := testStore(t)
	rel := fileApp(t, s, "root", &ports.AppPlan{Shared: true, AddedBy: "root", Sig: "tree:abc"})
	apps := filepath.Join(s.State, "apps")
	if len(names(t, apps)) != 2 { // lock and app: the records are rows
		t.Fatalf("filed %v", names(t, apps))
	}
	if rec, found, err := s.Book.AppRecord(t.Context(), "Demo"); err != nil || !found || rec.AddedBy == nil || *rec.AddedBy != "root" || rec.Source == nil {
		t.Fatalf("records %+v %v %v", rec, found, err)
	}
	if _, err := s.Remove(picks(rel)); err != nil {
		t.Fatal(err)
	}
	if left := names(t, apps); len(left) != 1 {
		t.Fatalf("the registry holds %v", left)
	}
	if _, found, _ := s.Book.AppRecord(t.Context(), "Demo"); found {
		t.Fatal("a removed app keeps its records")
	}
}

func TestARefusalOrABusyAppChangesNothing(t *testing.T) {
	s := testStore(t)
	rel := fileApp(t, s, "alice", &ports.AppPlan{Sig: "tree:abc"})
	before := names(t, filepath.Join(s.State, "apps", "alice"))
	plan := picks(rel)
	plan.Check = func(app lifecycle.InstalledApp) *lifecycle.AppRefusal {
		if app.Owner != "alice" || !app.Namespaced || app.Stem != "Demo" {
			t.Errorf("the rule saw %+v", app)
		}
		return &lifecycle.AppRefusal{Message: "not yours", Next: "elsewhere"}
	}
	if _, err := s.Remove(plan); refusal(t, err).Class != "permission" || refusal(t, err).What != "not yours" {
		t.Fatalf("got %v", err)
	}
	plan.Check = nil
	plan.Busy = func(isApp func(string) bool) *ports.AppError {
		if !isApp(filepath.Join(s.State, "apps", "alice", "Demo.app")) || isApp(filepath.Join(s.State, "apps", "alice", "Other.app")) {
			t.Error("the store does not tell the app from another")
		}
		return &ports.AppError{Class: "busy", What: "Demo is running on d1; stop it first", Next: "frostline down --device d1"}
	}
	if _, err := s.Remove(plan); refusal(t, err).Class != "busy" {
		t.Fatalf("got %v", err)
	}
	if after := names(t, filepath.Join(s.State, "apps", "alice")); strings.Join(after, ",") != strings.Join(before, ",") {
		t.Fatalf("a refused remove changed %v to %v", before, after)
	}
	if _, err := s.Remove(&ports.AppRemoval{Pick: func() (string, bool) { return "alice/None", true }}); !errors.Is(err, ports.ErrNoApp) {
		t.Fatalf("a name with no app answered %v", err)
	}
	for _, rel := range []string{"", ".", "..", "../x", "a/b/c", "alice/..", "alice/"} {
		if _, err := s.Remove(picks(rel)); !errors.Is(err, ports.ErrNoApp) {
			t.Errorf("%q: %v", rel, err)
		}
	}
}

// A link inside the app is unlinked, never followed: what it points at stays.
func TestRemoveNeverFollowsALink(t *testing.T) {
	s := testStore(t)
	rel := fileApp(t, s, "alice", &ports.AppPlan{})
	outside := filepath.Join(t.TempDir(), "keep")
	if err := os.MkdirAll(outside, 0o750); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(outside, "file"), []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	app := filepath.Join(s.State, "apps", "alice", "Demo.app")
	if err := os.Symlink(outside, filepath.Join(app, "Res", "out")); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Remove(picks(rel)); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(outside, "file")); err != nil {
		t.Fatalf("a link inside the app was followed: %v", err)
	}
}

// The registry entry itself may be a link: the link goes, what it points at stays.
func TestRemoveOfALinkedEntryUnlinksIt(t *testing.T) {
	s := testStore(t)
	elsewhere := filepath.Join(t.TempDir(), "Real.app")
	if err := os.MkdirAll(elsewhere, 0o750); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(elsewhere, "Info.plist"), []byte(plistXML), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(s.State, "apps"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(elsewhere, filepath.Join(s.State, "apps", "Linked.app")); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Remove(picks("Linked")); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(elsewhere, "Info.plist")); err != nil {
		t.Fatalf("the link's target was removed: %v", err)
	}
	if _, err := os.Lstat(filepath.Join(s.State, "apps", "Linked.app")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("the entry is still listed: %v", err)
	}
}

// An add of the same name made while a remove holds the lock waits for it, and is whole: the remove never takes a half of the new
// app, and the new app's records are never taken with the old one's.
func TestAnAddOfTheSameNameWaitsAndIsNotHalfRemoved(t *testing.T) {
	s := testStore(t)
	rel := fileApp(t, s, "alice", &ports.AppPlan{Sig: "tree:old"})
	inside, release, done := make(chan struct{}), make(chan struct{}), make(chan error, 1)
	plan := picks(rel)
	plan.Check = func(lifecycle.InstalledApp) *lifecycle.AppRefusal {
		close(inside) // the remove holds the lock now
		<-release
		return nil
	}
	var wg sync.WaitGroup
	wg.Add(1)
	go func() {
		defer wg.Done()
		_, err := s.Remove(plan)
		done <- err
	}()
	<-inside
	st := mustStage(t, s, tarOf(t, append(goodApp()[:3], entry{name: "Res/a.txt", body: "new"})))
	defer func() { _ = st.Close() }()
	added := make(chan error, 1)
	go func() {
		_, err := s.Install(st, &ports.AppPlan{Owner: "alice", Sig: "tree:new"})
		added <- err
	}()
	select {
	case err := <-added:
		t.Fatalf("an add went through while a remove held the lock: %v", err)
	case <-time.After(200 * time.Millisecond):
	}
	close(release)
	wg.Wait()
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	if err := <-added; err != nil {
		t.Fatal(err)
	}
	body, err := os.ReadFile(filepath.Join(s.State, "apps", "alice", "Demo.app", "Res", "a.txt"))
	if err != nil || string(body) != "new" {
		t.Fatalf("the new app is %q, %v", body, err)
	}
	if rec, found, rerr := s.Book.AppRecord(t.Context(), "alice/Demo"); rerr != nil || !found || !strings.Contains(string(rec.Source), "tree:new") {
		t.Fatalf("the new app's source record is %q, %v", rec.Source, rerr)
	}
	if left := names(t, filepath.Join(s.State, "apps")); len(left) != 2 {
		t.Fatalf("the registry holds %v", left)
	}
}

func TestLocateIsTheRegistryEntryAFolderIs(t *testing.T) {
	s := testStore(t)
	fileApp(t, s, "alice", &ports.AppPlan{})
	fileApp(t, s, "root", &ports.AppPlan{Shared: true})
	apps := filepath.Join(s.State, "apps")
	elsewhere := filepath.Join(t.TempDir(), "Out.app")
	if err := os.MkdirAll(elsewhere, 0o750); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(apps, "alice", "Demo.app"), filepath.Join(t.TempDir(), "Via.app")); err != nil {
		t.Fatal(err)
	}
	for path, want := range map[string]string{
		filepath.Join(apps, "alice", "Demo.app"):       "alice/Demo",
		filepath.Join(apps, "Demo.app"):                "Demo",
		filepath.Join(apps, "alice", "..", "Demo.app"): "Demo",
		elsewhere: "",
		filepath.Join(apps, "alice", "Missing.app"):       "",
		filepath.Join(apps, "alice"):                      "", // not an .app
		"Demo.app":                                        "", // not absolute
		filepath.Join(apps, "alice", "Demo.app", "Res"):   "",
		filepath.Join(apps, "alice", "Demo.app") + "/../": "",
	} {
		if got, ok := s.Locate(path); got != want || ok != (want != "") {
			t.Errorf("%s: got %q %v, want %q", path, got, ok, want)
		}
	}
}

func TestAMovedAppAStoppedCoreLeftIsSweptAtStart(t *testing.T) {
	s := testStore(t)
	apps := filepath.Join(s.State, "apps")
	old := time.Now().Add(-3 * time.Hour)
	for _, name := range []string{".removed-dead", "Keep.app"} {
		if err := os.MkdirAll(filepath.Join(apps, name, "in"), 0o750); err != nil {
			t.Fatal(err)
		}
		if err := os.Chtimes(filepath.Join(apps, name), old, old); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.Symlink(s.State, filepath.Join(apps, ".removed-link")); err != nil {
		t.Fatal(err)
	}
	NewStore(t.Context(), s.State, s.Book)
	for name, want := range map[string]bool{".removed-dead": false, "Keep.app": true, ".removed-link": true} {
		if _, err := os.Lstat(filepath.Join(apps, name)); (err == nil) != want {
			t.Errorf("%s present=%v, want %v", name, err == nil, want)
		}
	}
	if _, err := os.Stat(s.State); err != nil {
		t.Fatalf("a link was followed: %v", err)
	}
}

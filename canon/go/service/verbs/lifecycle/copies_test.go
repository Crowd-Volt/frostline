package lifecycleverbs

import (
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/ports"
)

// copiesStore is a registry folder on disk (one folder per app, its time the order the copies were filed in) whose removals
// go through the plan as the real store's do.
type copiesStore struct {
	*fakeStore
	beforePick func(rel string) // what another caller does between the listing and the lock
	dir        string
	apps       []lifecycle.App
	removed    []string
}

func (s *copiesStore) Remove(plan *ports.AppRemoval) (*ports.AppRemoved, error) {
	if s.beforePick != nil {
		s.beforePick("")
	}
	rel, ok := plan.Pick()
	if !ok {
		return nil, ports.ErrNoApp
	}
	path := filepath.Join(s.dir, rel+".app")
	if busy := plan.Busy(func(source string) bool { return source == path }); busy != nil {
		return nil, busy
	}
	s.apps = slices.DeleteFunc(s.apps, func(a lifecycle.App) bool { return a.Path == path })
	s.removed = append(s.removed, rel)
	return &ports.AppRemoved{Path: path}, nil
}

// newCopies files the apps named (NAME or OWNER/NAME, bundle id) in that order, a minute apart.
func newCopies(t *testing.T, apps ...[2]string) *copiesStore {
	t.Helper()
	s := &copiesStore{fakeStore: &fakeStore{}, dir: t.TempDir()}
	start := time.Now().Add(-time.Hour)
	for i, a := range apps {
		path := filepath.Join(s.dir, a[0]+".app")
		if err := os.MkdirAll(path, 0o700); err != nil {
			t.Fatal(err)
		}
		when := start.Add(time.Duration(i) * time.Minute)
		if err := os.Chtimes(path, when, when); err != nil {
			t.Fatal(err)
		}
		bid := a[1]
		s.apps = append(s.apps, lifecycle.App{Name: a[0], Path: path, BundleID: &bid})
	}
	return s
}

func (s *copiesStore) handler(t *testing.T, docs map[string]string) *Add {
	t.Helper()
	reads := psReads(t, docs)
	reads.AppsDir = s.dir
	reads.Apps = func() ([]lifecycle.App, error) { return s.apps, nil }
	return &Add{Reads: reads, Store: s}
}

func (s *copiesStore) added(name string) *ports.AppAdded {
	bid := "com.example.cv"
	return &ports.AppAdded{Name: name, Path: filepath.Join(s.dir, name+".app"), Info: &lifecycle.AppInfo{BundleID: &bid}}
}

const cv = "com.example.cv"

// An add of a build whose bundle id other apps of the folder hold keeps the two newest of them for rollback and removes the rest;
// another app, and the same bundle id in another owner's folder, are left alone.
func TestAnAddReplacesOlderCopiesOfTheSameAppAndKeepsTwo(t *testing.T) {
	s := newCopies(t, [2]string{"cv-r1", cv}, [2]string{"Other", "com.example.other"}, [2]string{"cv-r2", cv}, [2]string{"cv-r3", cv},
		[2]string{"bob/cv-x", cv}, [2]string{"cv-r4", cv}, [2]string{"cv-r5", cv})
	got := s.handler(t, nil).retireCopies(t.Context(), s.added("cv-r5"), keepCopiesDefault)
	if !slices.Equal(got.Kept, []string{"cv-r4", "cv-r3"}) || !slices.Equal(got.Removed, []string{"cv-r2", "cv-r1"}) {
		t.Fatalf("kept %v, removed %v", got.Kept, got.Removed)
	}
	if !slices.Equal(s.removed, []string{"cv-r2", "cv-r1"}) {
		t.Fatalf("the store removed %v", s.removed)
	}
	res := map[string]any{"name": "cv-r5"}
	got.into(res)
	lines := strings.Join(copiesLines(res), "\n")
	for _, want := range []string{"Replaced 2 older copies of com.example.cv: removed cv-r2, cv-r1", "Kept for rollback: cv-r4, cv-r3",
		"frostline app add PATH --name NAME --keep 5   (or --keep all)"} {
		if !strings.Contains(lines, want) {
			t.Fatalf("lines lack %q:\n%s", want, lines)
		}
	}
}

func TestKeepAllAndKeepZero(t *testing.T) {
	s := newCopies(t, [2]string{"cv-r1", cv}, [2]string{"cv-r2", cv}, [2]string{"cv-r3", cv})
	if got := s.handler(t, nil).retireCopies(t.Context(), s.added("cv-r3"), keepAll); len(got.Removed) != 0 || len(got.Kept) != 2 {
		t.Fatalf("--keep all: %+v", got)
	}
	if got := s.handler(t, nil).retireCopies(t.Context(), s.added("cv-r3"), 0); !slices.Equal(got.Removed, []string{"cv-r2", "cv-r1"}) {
		t.Fatalf("--keep 0: %+v", got)
	}
}

// A copy a live session runs is never removed: it is kept and named, with the command that removes it later.
func TestARunningCopyIsKept(t *testing.T) {
	s := newCopies(t, [2]string{"cv-r1", cv}, [2]string{"cv-r2", cv}, [2]string{"cv-r3", cv}, [2]string{"cv-r4", cv})
	docs := map[string]string{"d1": session("ready", "d1", filepath.Join(s.dir, "cv-r1.app"))}
	got := s.handler(t, docs).retireCopies(t.Context(), s.added("cv-r4"), 1)
	if !slices.Equal(got.Removed, []string{"cv-r2"}) || !slices.Equal(got.Running, []string{"cv-r1"}) {
		t.Fatalf("%+v", got)
	}
	res := map[string]any{}
	got.into(res)
	if lines := strings.Join(copiesLines(res), "\n"); !strings.Contains(lines, "Kept while running: cv-r1   (frostline app remove NAME once it is down)") {
		t.Fatalf("lines:\n%s", lines)
	}
}

// A copy filed again under its name since the listing (a new folder there, the same bundle id) is the newest build now: it is not
// removed, and not reported as a failure to remove.
func TestACopyFiledAgainSinceTheListingIsNotRemoved(t *testing.T) {
	s := newCopies(t, [2]string{"cv-r1", cv}, [2]string{"cv-r2", cv})
	s.beforePick = func(string) {
		path := filepath.Join(s.dir, "cv-r1.app")
		if err := os.RemoveAll(path); err != nil {
			t.Fatal(err)
		}
		if err := os.Mkdir(path, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	if got := s.handler(t, nil).retireCopies(t.Context(), s.added("cv-r2"), 0); len(got.Removed)+len(got.Failed) != 0 || len(s.removed) != 0 {
		t.Fatalf("%+v, store removed %v", got, s.removed)
	}
}

// A copy filed again under its name while the registry was being listed (after its folder's identity was taken, before its
// bundle id was read) is not the folder the lock finds: it is left alone.
func TestACopyFiledAgainWhileListedIsNotRemoved(t *testing.T) {
	s := newCopies(t, [2]string{"cv-r1", cv}, [2]string{"cv-r2", cv})
	h := s.handler(t, nil)
	listed, calls := h.Apps, 0
	h.Apps = func() ([]lifecycle.App, error) {
		if calls++; calls == 2 { // the bundle ids are read: cv-r1 was filed again a moment before
			path := filepath.Join(s.dir, "cv-r1.app")
			if err := os.RemoveAll(path); err != nil {
				t.Fatal(err)
			}
			if err := os.Mkdir(path, 0o700); err != nil {
				t.Fatal(err)
			}
			old := time.Now().Add(-2 * time.Hour)
			if err := os.Chtimes(path, old, old); err != nil {
				t.Fatal(err)
			}
		}
		return listed()
	}
	if got := h.retireCopies(t.Context(), s.added("cv-r2"), 0); len(got.Removed)+len(got.Failed) != 0 || len(s.removed) != 0 {
		t.Fatalf("%+v, store removed %v", got, s.removed)
	}
}

// A copy filed after the new app (a concurrent add) is not older: neither of two adds removes the other's build.
func TestACopyFiledAfterTheNewOneIsNotOlder(t *testing.T) {
	s := newCopies(t, [2]string{"cv-r1", cv}, [2]string{"cv-r2", cv}, [2]string{"cv-r3", cv})
	if got := s.handler(t, nil).retireCopies(t.Context(), s.added("cv-r2"), 0); !slices.Equal(got.Removed, []string{"cv-r1"}) {
		t.Fatalf("%+v", got)
	}
}

// An add under an owner's folder leaves the shared apps at the top alone, and a registry that cannot be listed removes nothing.
func TestOnlyTheNewAppsOwnFolderAndAListedRegistry(t *testing.T) {
	s := newCopies(t, [2]string{"cv-top", cv}, [2]string{"alice/cv-r1", cv}, [2]string{"alice/cv-r2", cv})
	if got := s.handler(t, nil).retireCopies(t.Context(), s.added("alice/cv-r2"), 0); !slices.Equal(got.Removed, []string{"alice/cv-r1"}) {
		t.Fatalf("%+v", got)
	}
	h := s.handler(t, nil)
	h.Apps = func() ([]lifecycle.App, error) { return nil, os.ErrPermission }
	if got := h.retireCopies(t.Context(), s.added("alice/cv-r2"), 0); len(got.Removed)+len(got.Kept) != 0 {
		t.Fatalf("%+v", got)
	}
}

func TestKeepTakesANumberOrAll(t *testing.T) {
	for given, want := range map[string]int{"all": keepAll, "0": 0, "5": 5} {
		if n, problem := keepArg(&given); n != want || problem != "" {
			t.Fatalf("%s: %d %q", given, n, problem)
		}
	}
	if n, problem := keepArg(nil); n != keepCopiesDefault || problem != "" {
		t.Fatalf("default: %d %q", n, problem)
	}
	h := &addHarness{store: &fakeStore{}}
	reply, out, _ := h.call(t, member, `{"source":"/b/Probe.app","keep":"some"}`, wire.OutputJSON)
	o := decode(t, out)
	message, _ := o["message"].(string)
	if reply.Code == 0 || !strings.Contains(message, "--keep takes a number") || o["next"] != "frostline app add --help" || o["hint"] != "for example --keep 2, or --keep all" {
		t.Fatalf("exit %d: %v", reply.Code, o)
	}
}

// bake gives each named copy a release build's baked JS bundle (lifecycle.BakedJS) and keeps its folder's time, the order it was
// filed in.
func (s *copiesStore) bake(t *testing.T, names ...string) {
	t.Helper()
	for _, name := range names {
		path := filepath.Join(s.dir, name+".app")
		info, err := os.Stat(path)
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(path, "main.jsbundle"), []byte("// js"), 0o600); err != nil {
			t.Fatal(err)
		}
		if err := os.Chtimes(path, info.ModTime(), info.ModTime()); err != nil {
			t.Fatal(err)
		}
	}
}

// A Debug or expo-dev-client build added as NAME-dev (the add tip's own advice) shares the release build's bundle id. An add of a
// release build with its JS baked in keeps it whatever --keep says: it is another kind of build, not an older copy, and it does
// not take a rollback place either.
func TestAnAddOfAReleaseBuildKeepsTheDevBuild(t *testing.T) {
	s := newCopies(t, [2]string{"App-dev", cv}, [2]string{"App-2", cv}, [2]string{"App-3", cv}, [2]string{"App-4", cv})
	s.bake(t, "App-2", "App-3", "App-4")
	got := s.handler(t, nil).retireCopies(t.Context(), s.added("App-4"), keepCopiesDefault)
	if !slices.Equal(got.Kept, []string{"App-3", "App-2"}) || len(got.Removed) != 0 || len(s.removed) != 0 {
		t.Fatalf("kept %v, removed %v, the store removed %v", got.Kept, got.Removed, s.removed)
	}
	if got := s.handler(t, nil).retireCopies(t.Context(), s.added("App-4"), 0); !slices.Equal(got.Removed, []string{"App-3", "App-2"}) {
		t.Fatalf("--keep 0 removes the release copies only: %+v", got)
	}
	if !slices.Equal(s.removed, []string{"App-3", "App-2"}) {
		t.Fatalf("the store removed %v", s.removed)
	}
}

// Release copies beyond the count are still replaced with a dev build in the folder, and an add of a dev build replaces older dev
// builds only, never a release build.
func TestTheCountStillHoldsWithinOneKindOfBuild(t *testing.T) {
	s := newCopies(t, [2]string{"App-1", cv}, [2]string{"App-dev", cv}, [2]string{"App-2", cv}, [2]string{"App-3", cv},
		[2]string{"App-4", cv}, [2]string{"App-dev2", cv}, [2]string{"App-dev3", cv})
	s.bake(t, "App-1", "App-2", "App-3", "App-4")
	got := s.handler(t, nil).retireCopies(t.Context(), s.added("App-4"), keepCopiesDefault)
	if !slices.Equal(got.Kept, []string{"App-3", "App-2"}) || !slices.Equal(got.Removed, []string{"App-1"}) {
		t.Fatalf("release add: kept %v, removed %v", got.Kept, got.Removed)
	}
	got = s.handler(t, nil).retireCopies(t.Context(), s.added("App-dev3"), 1)
	if !slices.Equal(got.Kept, []string{"App-dev2"}) || !slices.Equal(got.Removed, []string{"App-dev"}) {
		t.Fatalf("dev add: kept %v, removed %v", got.Kept, got.Removed)
	}
	if !slices.Equal(s.removed, []string{"App-1", "App-dev"}) {
		t.Fatalf("the store removed %v", s.removed)
	}
}

// Filing a release build again under its own name keeps the dev build too, and --keep all keeps everything.
func TestAnAddAgainUnderItsNameAndKeepAllKeepTheDevBuild(t *testing.T) {
	s := newCopies(t, [2]string{"App-dev", cv}, [2]string{"App-1", cv}, [2]string{"App-2", cv}, [2]string{"App-3", cv})
	s.bake(t, "App-1", "App-2", "App-3")
	now := time.Now()
	if err := os.Chtimes(filepath.Join(s.dir, "App-1.app"), now, now); err != nil { // App-1 filed again: the newest folder
		t.Fatal(err)
	}
	got := s.handler(t, nil).retireCopies(t.Context(), s.added("App-1"), 1)
	if !slices.Equal(got.Kept, []string{"App-3"}) || !slices.Equal(got.Removed, []string{"App-2"}) {
		t.Fatalf("again: kept %v, removed %v", got.Kept, got.Removed)
	}
	got = s.handler(t, nil).retireCopies(t.Context(), s.added("App-1"), keepAll)
	if !slices.Equal(got.Kept, []string{"App-3"}) || len(got.Removed) != 0 {
		t.Fatalf("--keep all: kept %v, removed %v", got.Kept, got.Removed)
	}
	if !slices.Equal(s.removed, []string{"App-2"}) {
		t.Fatalf("the store removed %v", s.removed)
	}
}

// A copy an up started within unusedAfter is in use: an add keeps it beyond the count and says so. The reviewer's case (no
// baked JS anywhere, so no kind tells the dev build apart) is kept that way once the dev build was launched.
func TestAnAddKeepsACopyLaunchedRecently(t *testing.T) {
	s := newCopies(t, [2]string{"App-old", cv}, [2]string{"App-dev", cv}, [2]string{"App-2", cv}, [2]string{"App-3", cv},
		[2]string{"App-4", cv})
	stamps := &seen{}
	for name, ago := range map[string]time.Duration{"App-dev": 2 * day, "App-old": unusedAfter + day} {
		at := unusedNow().Add(-ago)
		_ = stamps.PutAppLaunched(t.Context(), name, at)
		for i := range s.apps {
			if s.apps[i].Name == name {
				s.apps[i].Clock = &lifecycle.AppClock{Launched: at}
			}
		}
	}
	h := s.handler(t, nil)
	h.Now, h.AppSeen = unusedNow, stamps
	got := h.retireCopies(t.Context(), s.added("App-4"), keepCopiesDefault)
	if !slices.Equal(got.Kept, []string{"App-3", "App-2"}) || !slices.Equal(got.Removed, []string{"App-old"}) ||
		!slices.Equal(got.Launched, []string{"App-dev"}) {
		t.Fatalf("%+v", got)
	}
	res := map[string]any{}
	got.into(res)
	if lines := strings.Join(copiesLines(res), "\n"); !strings.Contains(lines, "Kept, launched in the last 14 days: App-dev") {
		t.Fatalf("lines:\n%s", lines)
	}
}

// A copy launched since the listing (an up stamps it before it copies the app) is kept: the record is read again under the lock.
func TestACopyLaunchedSinceTheListingIsKept(t *testing.T) {
	s := newCopies(t, [2]string{"App-1", cv}, [2]string{"App-2", cv})
	stamps := &seen{}
	h := s.handler(t, nil)
	h.Now, h.AppSeen = unusedNow, stamps
	s.beforePick = func(string) { _ = stamps.PutAppLaunched(t.Context(), "App-1", unusedNow()) }
	if got := h.retireCopies(t.Context(), s.added("App-2"), 0); len(got.Removed)+len(got.Failed) != 0 || len(s.removed) != 0 {
		t.Fatalf("%+v, the store removed %v", got, s.removed)
	}
}

// A build whose kind cannot be told (its folder cannot be read) is no copy of the new one, and a new build whose kind cannot be
// told replaces nothing: doubt keeps.
func TestABuildOfUnknownKindIsKept(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root reads every folder")
	}
	s := newCopies(t, [2]string{"App-1", cv}, [2]string{"App-2", cv}, [2]string{"App-3", cv}, [2]string{"App-4", cv})
	lock := func(name string) {
		path := filepath.Join(s.dir, name+".app")
		if err := os.Chmod(path, 0); err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = os.Chmod(path, 0o700) }) //nolint:gosec // a folder: its owner's x bit
	}
	lock("App-1")
	if got := s.handler(t, nil).retireCopies(t.Context(), s.added("App-3"), 0); !slices.Equal(got.Removed, []string{"App-2"}) {
		t.Fatalf("an unreadable copy: %+v", got)
	}
	lock("App-4")
	if got := s.handler(t, nil).retireCopies(t.Context(), s.added("App-4"), 0); len(got.Removed)+len(got.Kept) != 0 {
		t.Fatalf("an unreadable new build: %+v", got)
	}
	if !slices.Equal(s.removed, []string{"App-2"}) {
		t.Fatalf("the store removed %v", s.removed)
	}
}

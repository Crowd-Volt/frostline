package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service"
)

// seen records the stamps an up and a list make (ports.AppSeen).
type seen struct {
	launched map[string]time.Time
	warned   []string
}

func (s *seen) PutAppLaunched(_ context.Context, entry string, at time.Time) error {
	if s.launched == nil {
		s.launched = map[string]time.Time{}
	}
	s.launched[entry] = at
	return nil
}

func (s *seen) AppLaunched(_ context.Context, entry string) (time.Time, error) {
	return s.launched[entry], nil
}

func (s *seen) PutAppWarned(_ context.Context, entries []string, _ time.Time) error {
	s.warned = append(s.warned, entries...)
	return nil
}

// unusedNow is the tests' clock.
func unusedNow() time.Time { return time.Date(2026, 12, 7, 12, 0, 0, 0, time.UTC) }

const day = 24 * time.Hour

// owned is one of the caller's apps (filed at the top of the registry by its own add): filed, launched and warned that long
// before unusedNow (0: never launched or warned). recorded is how long before unusedNow the store began keeping launches (0: a
// year, a store that always kept them; -1: not known).
type owned struct {
	name                              string
	filed, launched, warned, recorded time.Duration
}

// newOwned files the caller's apps in a registry folder on disk, with two it never expires, both filed 60 days ago: a shared
// app with a recorded adder (Wikipedia, a team box's) and one under another account's folder (bob/old, an older layout).
func newOwned(t *testing.T, apps ...owned) (*copiesStore, *seen) {
	t.Helper()
	s := &copiesStore{fakeStore: &fakeStore{}, dir: t.TempDir()}
	file := func(rel string, ago time.Duration) (string, lifecycle.AppClock) {
		path := filepath.Join(s.dir, rel+".app")
		if err := os.MkdirAll(path, 0o700); err != nil {
			t.Fatal(err)
		}
		when := unusedNow().Add(-ago)
		if err := os.Chtimes(path, when, when); err != nil {
			t.Fatal(err)
		}
		return path, lifecycle.AppClock{Filed: when, Recorded: unusedNow().Add(-365 * day)}
	}
	for _, a := range apps {
		bid := "com.example." + a.name
		path, clock := file(a.name, a.filed)
		if a.launched > 0 {
			clock.Launched = unusedNow().Add(-a.launched)
		}
		if a.warned > 0 {
			clock.Warned = unusedNow().Add(-a.warned)
		}
		switch {
		case a.recorded > 0:
			clock.Recorded = unusedNow().Add(-a.recorded)
		case a.recorded < 0:
			clock.Recorded = time.Time{}
		}
		s.apps = append(s.apps, lifecycle.App{Name: a.name, Path: path, BundleID: &bid, Shared: true, Clock: &clock})
	}
	wiki, carol, bob := "com.example.wiki", "carol", "bob"
	path, clock := file("Wikipedia", 60*day)
	s.apps = append(s.apps, lifecycle.App{Name: "Wikipedia", Path: path, BundleID: &wiki, Shared: true, Owner: &carol, Clock: &clock})
	oldPath, oldClock := file("bob/old", 60*day)
	s.apps = append(s.apps, lifecycle.App{Name: "bob/old", Path: oldPath, BundleID: &wiki, Owner: &bob, Clock: &oldClock})
	return s, &seen{}
}

func (s *copiesStore) unusedHandler(t *testing.T, docs map[string]string, stamps *seen) *Add {
	t.Helper()
	h := s.handler(t, docs)
	h.Now = unusedNow
	h.AppSeen = stamps
	h.Apps = func() ([]lifecycle.App, error) { return slices.Clone(s.apps), nil }
	return h
}

func (s *copiesStore) addedOwn(name string) *ports.AppAdded {
	bid := "com.example." + name
	return &ports.AppAdded{Name: name, Path: filepath.Join(s.dir, name+".app"), Info: &lifecycle.AppInfo{BundleID: &bid}}
}

func unusedOf(apps []lifecycle.App) []string {
	var out []string
	for i := range apps {
		if apps[i].Unused != nil {
			out = append(out, apps[i].Name)
		}
	}
	return out
}

// The caller's app no up started for 14 days is listed as unused with the time an add removes it, a week after this first
// showing to a person, which is recorded once; a fresh app, one launched since, a shared one and another account's are not.
// An answer in JSON (agents, scripts) shows the same and records no warning.
func TestAppListShowsAnUnusedAppAndRecordsTheWarningOnce(t *testing.T) {
	s, stamps := newOwned(t, owned{name: "fresh", filed: 2 * day}, owned{name: "old", filed: 20 * day},
		owned{name: "launched", filed: 30 * day, launched: 3 * day}, owned{name: "new", filed: 30 * day})
	h := s.unusedHandler(t, nil, stamps)
	apps, _ := h.Apps()
	h.markUnused(t.Context(), apps, false)
	if got := unusedOf(apps); !slices.Equal(got, []string{"old", "new"}) || len(stamps.warned) != 0 {
		t.Fatalf("JSON: marked %v, warned %v", got, stamps.warned)
	}
	apps, _ = h.Apps()
	h.markUnused(t.Context(), apps, true)
	if !slices.Equal(stamps.warned, []string{"old", "new"}) {
		t.Fatalf("warned %v", stamps.warned)
	}
	if u := apps[1].Unused; u.Days != 20 || !u.ExpiresAt.Equal(unusedNow().Add(7*day)) || !strings.Contains(u.Next, "frostline up old") {
		t.Fatalf("%+v", u)
	}
	// shown again a day later: the warning stands, nothing is recorded again, the date does not move
	s.apps[1].Clock.Warned, s.apps[3].Clock.Warned = unusedNow(), unusedNow()
	h.Now = func() time.Time { return unusedNow().Add(day) }
	stamps.warned = nil
	again, _ := h.Apps()
	h.markUnused(t.Context(), again, true)
	if len(stamps.warned) != 0 || !again[1].Unused.ExpiresAt.Equal(unusedNow().Add(7*day)) {
		t.Fatalf("warned again %v, expires %v", stamps.warned, again[1].Unused.ExpiresAt)
	}
	lines := strings.Join(appsLines(again), "\n")
	if !strings.Contains(lines, "not launched for 21 days: an app add after 2026-12-14 12:00Z removes it   (frostline up old keeps it)") {
		t.Fatalf("app list lines:\n%s", lines)
	}
	out, err := json.Marshal(again[1])
	if err != nil || !strings.Contains(string(out), `"expires_at":"2026-12-14T12:00:00Z"`) || strings.Contains(string(out), "Clock") {
		t.Fatalf("%s %v", out, err)
	}
}

// app list answers the unused app with its `unused` row, and records the warning only for a human-output call.
func TestAppListAnswersUnused(t *testing.T) {
	s, stamps := newOwned(t, owned{name: "old", filed: 20 * day})
	h := &Apps{Reads: s.unusedHandler(t, nil, stamps).Reads}
	var out bytes.Buffer
	if _, err := h.Handle(t.Context(), &service.Request{Stdout: &out, Output: wire.OutputJSON}); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), `"days":20`) || len(stamps.warned) != 0 {
		t.Fatalf("%s warned %v", out.String(), stamps.warned)
	}
	out.Reset()
	if _, err := h.Handle(t.Context(), &service.Request{Stdout: &out}); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), "not launched for 20 days") || !slices.Equal(stamps.warned, []string{"old"}) {
		t.Fatalf("%s warned %v", out.String(), stamps.warned)
	}
}

// An add removes an unused app only when a person was told at least a week ago, and at least 14 days after the app's last filing
// and launch; it tells of the others now, lists both, and never touches a shared app, another account's or one launched within
// 14 days.
func TestAnAddRemovesAnUnusedAppOnlyAWeekAfterTheWarning(t *testing.T) {
	s, stamps := newOwned(t,
		owned{name: "gone", filed: 30 * day, warned: 8 * day},
		owned{name: "notice", filed: 30 * day, warned: 2 * day},
		owned{name: "untold", filed: 30 * day},
		owned{name: "used", filed: 30 * day, launched: 9 * day, warned: 10 * day},
		owned{name: "relaunched", filed: 40 * day, launched: 20 * day, warned: 25 * day}, // told before its last launch
		owned{name: "raced", filed: 40 * day, launched: 20 * day, warned: 18 * day},      // told 2 days after it: no warning
		owned{name: "added", filed: 0})
	h := s.unusedHandler(t, nil, stamps)
	got := h.expireUnused(t.Context(), s.addedOwn("added"), keepCopiesDefault, true)
	if !slices.Equal(got.Removed, []string{"gone"}) || !slices.Equal(s.removed, []string{"gone"}) {
		t.Fatalf("removed %v, store removed %v", got.Removed, s.removed)
	}
	var notice []string
	for _, n := range got.Notice {
		name, _ := n["name"].(string)
		notice = append(notice, name)
	}
	if !slices.Equal(notice, []string{"notice", "untold", "relaunched", "raced"}) {
		t.Fatalf("notice %v", notice)
	}
	if !slices.Equal(stamps.warned, []string{"untold", "relaunched", "raced"}) {
		t.Fatalf("warned now %v", stamps.warned)
	}
	res := map[string]any{}
	got.into(res)
	lines := strings.Join(expiredLines(res), "\n")
	for _, want := range []string{"Removed 1 unused app not launched for 14 days (warned at least a week ago): gone",
		"notice (after 2026-12-12)", "untold (after 2026-12-14)", "To keep one: frostline up NAME   (or add with --keep all)"} {
		if !strings.Contains(lines, want) {
			t.Fatalf("lines lack %q:\n%s", want, lines)
		}
	}
}

// --keep all removes no unused app; a running one is kept and named; an add answered in JSON records no warning.
func TestKeepAllAndARunningUnusedApp(t *testing.T) {
	s, stamps := newOwned(t, owned{name: "gone", filed: 30 * day, warned: 8 * day}, owned{name: "busy", filed: 30 * day, warned: 8 * day},
		owned{name: "untold", filed: 30 * day})
	if got := s.unusedHandler(t, nil, stamps).expireUnused(t.Context(), s.addedOwn("x"), keepAll, true); len(got.Removed)+len(got.Notice) != 0 {
		t.Fatalf("--keep all: %+v", got)
	}
	docs := map[string]string{"d1": session("ready", "d1", filepath.Join(s.dir, "busy.app"))}
	got := s.unusedHandler(t, docs, stamps).expireUnused(t.Context(), s.addedOwn("x"), keepCopiesDefault, false)
	if !slices.Equal(got.Removed, []string{"gone"}) || !slices.Equal(got.Running, []string{"busy"}) || len(stamps.warned) != 0 {
		t.Fatalf("%+v warned %v", got, stamps.warned)
	}
}

// locating is a registry whose apps Locate and Existing find.
type locating struct {
	*fakeStore
	entries map[string]string // path -> entry
}

func (s *locating) Locate(path string) (string, bool) { rel, ok := s.entries[path]; return rel, ok }

func (s *locating) Existing(rel string) (lifecycle.InstalledApp, bool) {
	for _, e := range s.entries {
		if e == rel {
			return lifecycle.InstalledApp{}, true
		}
	}
	return lifecycle.InstalledApp{}, false
}

// A launch records itself on the registry app it started: by the folder an upload filed, by the name the call gave, or by the
// session's app; a folder that is no registry app records nothing.
func TestALaunchRecordsItselfOnTheRegistryApp(t *testing.T) {
	store := &locating{fakeStore: &fakeStore{}, entries: map[string]string{"/state/apps/cv.app": "cv"}}
	for _, tc := range []struct {
		name, target, appPath, source, want string
	}{
		{name: "upload", appPath: "/state/apps/cv.app", want: "cv"},
		{name: "named", target: "cv", want: "cv"},
		{name: "session", source: "/state/apps/cv.app", want: "cv"},
		{name: "a build folder", target: "/home/x/cv.app", source: "/home/x/cv.app"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			stamps := &seen{}
			doc := map[string]string{"d1": `{"app":{"source":"` + tc.source + `"}}`}
			r := psReads(t, doc)
			r.AppSeen, r.Now = stamps, unusedNow
			r.stampLaunch(t.Context(), store, "d1", tc.target, tc.appPath)
			got := slices.Collect(maps.Keys(stamps.launched))
			if tc.want == "" && len(got) != 0 || tc.want != "" && (len(got) != 1 || got[0] != tc.want) {
				t.Fatalf("%v", got)
			}
		})
	}
}

// An up that is answered early (--no-wait, or the app already running) still records the launch of the app it named.
func TestAnEarlyAnsweredUpRecordsTheLaunch(t *testing.T) {
	stamps := &seen{}
	reply := ports.Report{"ok": json.RawMessage(`true`), "already": json.RawMessage(`true`), "state": json.RawMessage(`"ready"`)}
	store := &locating{fakeStore: &fakeStore{}, entries: map[string]string{"/state/apps/Demo.app": "Demo"}}
	h := &Up{Runtime: &launcherStub{Runtime: &fake.Runtime{}, started: ports.Launch{Done: reply}}, Add: &Add{Store: store},
		Reads: Reads{AppSeen: stamps, Now: unusedNow}}
	var out strings.Builder
	c := &service.Request{Output: wire.OutputJSON, Stdout: &out, Stderr: &strings.Builder{}, Args: upArgs(t)}
	if _, err := h.Handle(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	if !stamps.launched["Demo"].Equal(unusedNow()) {
		t.Fatalf("%v", stamps.launched)
	}
}

// doctor warns of the caller's unused apps and says when the first goes.
func TestDoctorWarnsOfUnusedApps(t *testing.T) {
	s, stamps := newOwned(t, owned{name: "old", filed: 20 * day})
	h := &Doctor{Reads: s.unusedHandler(t, nil, stamps).Reads}
	res := map[string]any{"status": "ok", "checks": []any{}}
	h.addUnused(t.Context(), res, true)
	checks, _ := res["checks"].([]any)
	if len(checks) != 1 {
		t.Fatalf("checks %v", checks)
	}
	row, _ := checks[0].(map[string]any)
	fix, _ := row["fix"].(string)
	if res["status"] != "warn" || row["saw"] != "1 app(s) not launched for 14 days: old (20 d)" || !strings.Contains(fix, "2026-12-14 12:00Z") {
		t.Fatalf("%v %v", res["status"], row)
	}
	if !slices.Equal(stamps.warned, []string{"old"}) {
		t.Fatalf("warned %v", stamps.warned)
	}
}

// An up that stamped an expired app after the add listed it (it stamps before it copies the app) keeps the app: under the install
// lock the add reads the record again and leaves an app launched since.
func TestAnAppLaunchedSinceTheListingIsNotRemoved(t *testing.T) {
	s, stamps := newOwned(t, owned{name: "gone", filed: 30 * day, warned: 8 * day}, owned{name: "also", filed: 30 * day, warned: 8 * day})
	s.beforePick = func(string) { _ = stamps.PutAppLaunched(t.Context(), "gone", unusedNow()) }
	got := s.unusedHandler(t, nil, stamps).expireUnused(t.Context(), s.addedOwn("x"), keepCopiesDefault, true)
	if !slices.Equal(got.Removed, []string{"also"}) || !slices.Equal(s.removed, []string{"also"}) {
		t.Fatalf("removed %v, store removed %v", got.Removed, s.removed)
	}
}

// up stamps the app it names before the launch copies it, so even a launch that then fails keeps the app.
func TestAnUpStampsItsAppBeforeTheLaunch(t *testing.T) {
	stamps := &seen{}
	store := &locating{fakeStore: &fakeStore{}, entries: map[string]string{"/state/apps/Demo.app": "Demo"}}
	h := &Up{Runtime: &launcherStub{Runtime: &fake.Runtime{}, err: stepErr("busy", "Demo is already running on this device.", nil)},
		Add: &Add{Store: store}, Reads: Reads{AppSeen: stamps, Now: unusedNow}}
	var out strings.Builder
	c := &service.Request{Output: wire.OutputJSON, Stdout: &out, Stderr: &strings.Builder{}, Args: upArgs(t)}
	if _, err := h.Handle(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	if !stamps.launched["Demo"].Equal(unusedNow()) {
		t.Fatalf("%v", stamps.launched)
	}
}

// An up by a loose name (display name, bundle id, part of a name) stamps every expirable app it could mean before the launch.
func TestAnUpByALooseNameStampsTheAppsItCouldMean(t *testing.T) {
	s, stamps := newOwned(t, owned{name: "cv-r40", filed: 30 * day}, owned{name: "cv-r41", filed: 30 * day}, owned{name: "notes", filed: 30 * day},
		owned{name: "Ice Cubes", filed: 30 * day}, owned{name: "settings-copy", filed: 30 * day}, owned{name: "メモ", filed: 30 * day})
	r := s.unusedHandler(t, nil, stamps).Reads
	r.stampLaunch(t.Context(), &locating{fakeStore: &fakeStore{}}, "", "CV-R4", "")
	if got := slices.Sorted(maps.Keys(stamps.launched)); !slices.Equal(got, []string{"cv-r40", "cv-r41"}) {
		t.Fatalf("by part of a name: %v", got)
	}
	stamps.launched = nil
	r.stampLaunch(t.Context(), &locating{fakeStore: &fakeStore{}}, "", "com.example.notes", "")
	if got := slices.Sorted(maps.Keys(stamps.launched)); !slices.Equal(got, []string{"notes"}) {
		t.Fatalf("by bundle id: %v", got)
	}
	for target, want := range map[string][]string{"icecubes": {"Ice Cubes"}, "cvr4": {"cv-r40", "cv-r41"}, "settings": nil,
		"Settings.app": {"settings-copy"}, "メモ": {"メモ"}} {
		stamps.launched = nil
		r.stampLaunch(t.Context(), &locating{fakeStore: &fakeStore{}}, "", target, "")
		if got := slices.Sorted(maps.Keys(stamps.launched)); !slices.Equal(got, want) {
			t.Fatalf("%s: %v", target, got)
		}
	}
}

// The upgrade from a core that kept no launches (alpha-4.38.33.1, or a flow run): an app filed long before the store began keeping
// them has no launch record because none could be made, not because nobody launched it. It is not unused, warned or removed until
// 14 days after that start, and its days count from then; an app whose store cannot say when launches began to be kept never is.
func TestAnUpgradeDoesNotMakeAnOldAppUnused(t *testing.T) {
	s, stamps := newOwned(t,
		owned{name: "daily", filed: 60 * day, recorded: 2 * day},    // used every day under the older core
		owned{name: "unknown", filed: 60 * day, recorded: -1},       // the store could not say
		owned{name: "dropped", filed: 60 * day, recorded: 20 * day}, // the upgrade was 20 days ago: unused since then
		owned{name: "added", filed: 0, recorded: 2 * day})
	h := s.unusedHandler(t, nil, stamps)
	got := h.expireUnused(t.Context(), s.addedOwn("added"), keepCopiesDefault, true)
	if len(got.Removed) != 0 || len(s.removed) != 0 {
		t.Fatalf("removed %v, store removed %v", got.Removed, s.removed)
	}
	if len(got.Notice) != 1 || got.Notice[0]["name"] != "dropped" || got.Notice[0]["days"] != 20 {
		t.Fatalf("notice %v", got.Notice)
	}
	if !slices.Equal(stamps.warned, []string{"dropped"}) {
		t.Fatalf("warned %v", stamps.warned)
	}
	// 15 days after the upgrade and a week after its warning, the app nobody launched since then is unused; the unknown one never
	h.Now = func() time.Time { return unusedNow().Add(13 * day) }
	stamps.warned = nil
	apps, _ := h.Apps()
	h.markUnused(t.Context(), apps, true)
	if got := unusedOf(apps); !slices.Equal(got, []string{"daily", "dropped"}) || apps[0].Unused.Days != 15 {
		t.Fatalf("marked %v %+v", got, apps[0].Unused)
	}
}

// The unused-app note and its next line quote the app's name for a shell: a name may carry $( ) (AppNameError allows it).
func TestTheUnusedLinesQuoteTheNameForAShell(t *testing.T) {
	t.Parallel()
	a := &lifecycle.App{Name: "$(id)", Unused: &lifecycle.UnusedApp{Days: 20, ExpiresAt: unusedNow()}}
	if got := unusedLine(a); !strings.Contains(got, "(frostline up '$(id)' keeps it)") {
		t.Fatalf("%q", got)
	}
}

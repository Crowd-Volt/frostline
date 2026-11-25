package hostfacts

import (
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

const infoPlist = `<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict><key>CFBundleURLTypes</key><array>
<dict><key>CFBundleURLSchemes</key><array><string>MyApp</string><string>other</string></array></dict>
</array></dict></plist>`

type appFixture struct {
	state   string
	session ControlSession
}

func newAppFixture(t *testing.T) *appFixture {
	t.Helper()
	state := t.TempDir()
	if err := os.Chmod(state, 0o700); err != nil { //nolint:gosec // owner-only state root
		t.Fatal(err)
	}
	dir := filepath.Join(state, "frostline-apps", "dev.x-1234")
	bundle := filepath.Join(dir, "expanded", "hello.app")
	if err := os.MkdirAll(bundle, 0o700); err != nil {
		t.Fatal(err)
	}
	for _, d := range []string{filepath.Join(state, "frostline-apps"), dir, filepath.Join(dir, "expanded"), bundle} {
		if err := os.Chmod(d, 0o755); err != nil { //nolint:gosec // readable by all, as the service writes them
			t.Fatal(err)
		}
	}
	if err := os.WriteFile(filepath.Join(bundle, "Info.plist"), []byte(infoPlist), 0o644); err != nil { //nolint:gosec // readable by all
		t.Fatal(err)
	}
	return &appFixture{state: state, session: ControlSession{AppDir: dir, AppName: "hello.app",
		FixtureRoutes: `["myapp://open","other://x","nope://y","myapp: bad"]`,
		Endpoint:      ControlEndpoint{Root: state, UID: uint32(os.Getuid())}}} //nolint:gosec // uid
}

func (f *appFixture) routes() (schemes, fixture []string) {
	return (&ObservationSession{session: f.session}).URLRoutes()
}

func TestURLRoutesReadTheInstalledBundleAndFilterFixtureRoutes(t *testing.T) {
	f := newAppFixture(t)
	schemes, fixture := f.routes()
	if !reflect.DeepEqual(schemes, []string{"myapp", "other"}) || !reflect.DeepEqual(fixture, []string{"myapp://open", "other://x"}) {
		t.Fatalf("schemes %v fixture %v", schemes, fixture)
	}
	f.session.FixtureRoutes = `{"not":"a list"}`
	if _, fixture = f.routes(); fixture == nil || len(fixture) != 0 {
		t.Fatalf("a malformed route list must give an empty list, not nil: %#v", fixture)
	}
}

func TestURLRoutesAreEmptyForEveryUnsafeLocation(t *testing.T) {
	f := newAppFixture(t)
	bundle := filepath.Join(f.session.AppDir, "expanded", "hello.app")
	good := filepath.Join(bundle, "Info.plist")
	other := t.TempDir()                           // a real bundle elsewhere, reachable only through a link or a wrong path
	if err := os.Chmod(other, 0o755); err != nil { //nolint:gosec // readable by all
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(other, "expanded", "hello.app"), 0o755); err != nil { //nolint:gosec // readable by all
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(other, "expanded", "hello.app", "Info.plist"), []byte(infoPlist), 0o644); err != nil { //nolint:gosec // readable by all
		t.Fatal(err)
	}
	empty := func(label string, mutate func(s *ControlSession)) {
		session := f.session
		mutate(&session)
		if schemes, fixture := (&ObservationSession{session: session}).URLRoutes(); len(schemes) != 0 || len(fixture) != 0 || schemes == nil {
			t.Errorf("%s: schemes %v fixture %v", label, schemes, fixture)
		}
	}
	empty("app directory outside frostline-apps", func(s *ControlSession) { s.AppDir = other })
	empty("relative app directory", func(s *ControlSession) { s.AppDir = "frostline-apps/dev.x-1234" })
	empty("unclean app directory", func(s *ControlSession) { s.AppDir += "/../dev.x-1234" })
	empty("nested app directory", func(s *ControlSession) { s.AppDir = filepath.Join(s.AppDir, "expanded") })
	// Plant a real Info.plist where each bad app name would land, so only the name check can refuse it.
	for _, place := range []string{filepath.Join(f.session.AppDir, "hello.app"), f.session.AppDir,
		filepath.Join(f.session.AppDir, "expanded"), filepath.Join(f.session.AppDir, "expanded", "a", "b")} {
		if err := os.MkdirAll(place, 0o755); err != nil { //nolint:gosec // readable by all
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(place, "Info.plist"), []byte(infoPlist), 0o644); err != nil { //nolint:gosec // readable by all
			t.Fatal(err)
		}
	}
	for _, name := range []string{"../hello.app", "a/b", ".", "", ".."} {
		empty("app name "+name, func(s *ControlSession) { s.AppName = name })
	}
	// A symlinked app directory that leads to a valid bundle.
	link := filepath.Join(f.state, "frostline-apps", "linked")
	if err := os.Symlink(other, link); err != nil {
		t.Fatal(err)
	}
	empty("symlinked app directory", func(s *ControlSession) { s.AppDir = link })
	// A symlinked Info.plist that leads to a valid file.
	if err := os.Remove(good); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(other, "expanded", "hello.app", "Info.plist"), good); err != nil {
		t.Fatal(err)
	}
	empty("symlinked Info.plist", func(*ControlSession) {})
	// A hard-linked Info.plist.
	if err := os.Remove(good); err != nil {
		t.Fatal(err)
	}
	if err := os.Link(filepath.Join(other, "expanded", "hello.app", "Info.plist"), good); err != nil {
		t.Fatal(err)
	}
	empty("hard-linked Info.plist", func(*ControlSession) {})
	// A world-writable directory on the way, and an oversize file.
	if err := os.Remove(good); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(good, []byte(infoPlist), 0o644); err != nil { //nolint:gosec // readable by all
		t.Fatal(err)
	}
	if schemes, _ := f.routes(); len(schemes) != 2 {
		t.Fatalf("the restored bundle should read again: %v", schemes)
	}
	if err := os.Chmod(filepath.Join(f.session.AppDir, "expanded"), 0o777); err != nil { //nolint:gosec // writable by anyone on purpose
		t.Fatal(err)
	}
	empty("world-writable directory", func(*ControlSession) {})
	if err := os.Chmod(filepath.Join(f.session.AppDir, "expanded"), 0o755); err != nil { //nolint:gosec // restores the layout
		t.Fatal(err)
	}
	if err := os.WriteFile(good, []byte(infoPlist+strings.Repeat(" ", 1<<20)), 0o644); err != nil { //nolint:gosec // readable by all
		t.Fatal(err)
	}
	empty("oversize Info.plist", func(*ControlSession) {})
}

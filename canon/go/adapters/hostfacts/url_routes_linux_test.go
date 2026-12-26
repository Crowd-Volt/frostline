package hostfacts

import (
	"context"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"frostline/domain/model"
)

const infoPlist = `<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict><key>CFBundleURLTypes</key><array>
<dict><key>CFBundleURLSchemes</key><array><string>MyApp</string><string>other</string></array></dict>
</array></dict></plist>`

type appFixture struct {
	state   string
	dir     string // the bundle folder the session record names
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
	return &appFixture{state: state, dir: dir, session: ControlSession{AppDir: model.NewGuestPath(dir), AppName: "hello.app",
		FixtureRoutes: `["myapp://open","other://x","nope://y","myapp: bad"]`,
		Endpoint:      ControlEndpoint{Root: state, UID: uint32(os.Getuid())}}} //nolint:gosec // uid
}

func (f *appFixture) routes() (schemes, fixture []string) {
	return (&ObservationSession{session: f.session}).URLRoutes(context.Background())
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

// The Safari that open-url puts in the app's place reads from the variant whose localhost the app had.
func TestTheSessionOfOpenURLHasItsVariant(t *testing.T) {
	session := newAppFixture(t).session
	session.Variant = "lean+ownlocalhost"
	d := &urlDevice{observer: observer{session: &ObservationSession{session: session}}, logs: &LogReads{UID: session.Endpoint.UID}}
	if got := d.Session().Variant; got != session.Variant {
		t.Fatalf("variant %q, want %q", got, session.Variant)
	}
}

func TestURLRoutesAreEmptyForEveryUnsafeLocation(t *testing.T) {
	f := newAppFixture(t)
	bundle := filepath.Join(f.dir, "expanded", "hello.app")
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
		if schemes, fixture := (&ObservationSession{session: session}).URLRoutes(t.Context()); len(schemes) != 0 || len(fixture) != 0 || schemes == nil {
			t.Errorf("%s: schemes %v fixture %v", label, schemes, fixture)
		}
	}
	empty("app directory outside frostline-apps", func(s *ControlSession) { s.AppDir = model.NewGuestPath(other) })
	empty("relative app directory", func(s *ControlSession) { s.AppDir = model.NewGuestPath("frostline-apps/dev.x-1234") })
	empty("unclean app directory", func(s *ControlSession) { s.AppDir = model.NewGuestPath(f.dir + "/../dev.x-1234") })
	empty("nested app directory", func(s *ControlSession) { s.AppDir = model.NewGuestPath(filepath.Join(f.dir, "expanded")) })
	// a folder of the same name outside the store: the record must name the store's own child, not just its name
	empty("app directory beside the store", func(s *ControlSession) {
		s.AppDir = model.NewGuestPath(filepath.Join(f.state, "elsewhere", filepath.Base(f.dir)))
	})
	// Plant a real Info.plist where each bad app name would land, so only the name check can refuse it.
	for _, place := range []string{filepath.Join(f.dir, "hello.app"), f.dir,
		filepath.Join(f.dir, "expanded"), filepath.Join(f.dir, "expanded", "a", "b")} {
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
	empty("symlinked app directory", func(s *ControlSession) { s.AppDir = model.NewGuestPath(link) })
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
	if err := os.Chmod(filepath.Join(f.dir, "expanded"), 0o777); err != nil { //nolint:gosec // writable by anyone on purpose
		t.Fatal(err)
	}
	empty("world-writable directory", func(*ControlSession) {})
	if err := os.Chmod(filepath.Join(f.dir, "expanded"), 0o755); err != nil { //nolint:gosec // restores the layout
		t.Fatal(err)
	}
	if err := os.WriteFile(good, []byte(infoPlist+strings.Repeat(" ", 1<<20)), 0o644); err != nil { //nolint:gosec // readable by all
		t.Fatal(err)
	}
	empty("oversize Info.plist", func(*ControlSession) {})
}

// The store and the bundle folder must be writable by the host alone, as each folder below them must.
func TestURLRoutesRefuseAStoreOthersCouldWrite(t *testing.T) {
	for _, which := range []string{"store", "bundle"} {
		f := newAppFixture(t)
		dir := f.dir
		if which == "store" {
			dir = filepath.Dir(f.dir)
		}
		if err := os.Chmod(dir, 0o777); err != nil { //nolint:gosec // writable by anyone on purpose
			t.Fatal(err)
		}
		if schemes, _ := f.routes(); len(schemes) != 0 {
			t.Errorf("%s writable by others: %v", which, schemes)
		}
	}
}

// REVIEW-1614: the plist itself must be writable by the host alone, as the old reader's leaf check required.
func TestURLRoutesRefuseAPlistOthersCouldWrite(t *testing.T) {
	f := newAppFixture(t)
	plist := filepath.Join(f.dir, "expanded", "hello.app", "Info.plist")
	for _, mode := range []os.FileMode{0o664, 0o646, 0o666, 0o620} {
		if err := os.Chmod(plist, mode); err != nil {
			t.Fatal(err)
		}
		if schemes, _ := f.routes(); len(schemes) != 0 {
			t.Errorf("Info.plist %o: %v", mode, schemes)
		}
	}
	for _, mode := range []os.FileMode{0o644, 0o600, 0o400} {
		if err := os.Chmod(plist, mode); err != nil {
			t.Fatal(err)
		}
		if schemes, _ := f.routes(); len(schemes) != 2 {
			t.Errorf("Info.plist %o: %v", mode, schemes)
		}
	}
}

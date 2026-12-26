//go:build linux

package appstore

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/ports"
)

// upload files a build whose program is BODY as Demo, as a launch of a caller's folder does.
func upload(t *testing.T, s Store, body string) *ports.AppAdded {
	t.Helper()
	entries := goodApp()
	entries[1].body = body
	st := mustStage(t, s, tarOf(t, entries))
	defer func() { _ = st.Close() }()
	if same := s.SameBuild("Demo", st); same != nil {
		return same
	}
	added, err := s.Install(st, &ports.AppPlan{Sig: "tree:upload", Via: "upload"})
	if err != nil {
		t.Fatal(err)
	}
	return added
}

// copied is the program a launch that was given ADDED copies, by the runtime's rule (frostline_appstage.filed_tree), "" when the
// build is in neither place. The caller keeps installs out.
func copied(added *ports.AppAdded) string {
	tree := added.Path
	if buildOf(tree) != added.Build {
		tree = aside(added.Build, added.Path)
		var st unix.Stat_t
		if ino, _, _ := strings.Cut(added.Build, "-"); unix.Stat(tree, &st) != nil || fmt.Sprintf("%x", st.Ino) != ino {
			return ""
		}
	}
	body, err := os.ReadFile(filepath.Join(tree, "Demo")) //nolint:gosec // the test's own registry
	if err != nil {
		return ""
	}
	return string(body)
}

func leftovers(t *testing.T, s Store) []string {
	t.Helper()
	left, err := filepath.Glob(filepath.Join(s.apps(), removedPrefix+"*"))
	if err != nil {
		t.Fatal(err)
	}
	return left
}

// Three launches of three folders of one name: each finds its own build until it has copied it, and nothing of it is left then.
func TestEachLaunchFindsItsOwnBuildUntilItHasItsCopy(t *testing.T) {
	s := testStore(t)
	first, second, third := upload(t, s, "first"), upload(t, s, "second"), upload(t, s, "third")
	if apps, err := os.ReadDir(s.apps()); err != nil || len(apps) != 4 { // Demo.app, the lock, and two moved aside
		t.Fatalf("%v, %v", apps, err)
	}
	for _, launch := range []struct {
		body  string
		added ports.AppAdded
	}{{"second", *second}, {"first", *first}, {"third", *third}} {
		if got := copied(&launch.added); got != launch.body {
			t.Fatalf("the launch of %q copies %q", launch.body, got)
		}
		launch.added.Release()
		launch.added.Release() // again does nothing
	}
	if left := leftovers(t, s); len(left) != 0 || copied(third) != "third" || copied(first) != "" {
		t.Fatalf("left %v; the last build filed stays under the name, the others go", left)
	}
	// a build nobody waits for is not kept
	upload(t, s, "fourth").Release()
	upload(t, s, "fifth").Release()
	if left := leftovers(t, s); len(left) != 0 {
		t.Fatalf("left %v", left)
	}
}

// One build on two devices, replaced before either has copied it: it stays until both have.
func TestABuildTwoLaunchesShareStaysUntilBothHaveIt(t *testing.T) {
	s := testStore(t)
	one, two := upload(t, s, "shared"), upload(t, s, "shared")
	if one.Build != two.Build {
		t.Fatalf("two builds: %s and %s", one.Build, two.Build)
	}
	defer upload(t, s, "other").Release()
	one.Release()
	if got := copied(two); got != "shared" {
		t.Fatalf("the second launch copies %q", got)
	}
	two.Release()
	if left := leftovers(t, s); len(left) != 0 {
		t.Fatalf("left %v", left)
	}
}

// The tree goes under the install lock: a launch step holds that while it copies, and none may take a half deleted tree for a whole app.
func TestTheLastLaunchWaitsForAStepThatStillCopies(t *testing.T) {
	s := testStore(t)
	first := upload(t, s, "first")
	upload(t, s, "second")
	kept := aside(first.Build, first.Path)
	step, err := unix.Open(filepath.Join(s.apps(), ".app-install.lock"), unix.O_RDONLY|unix.O_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	defer closeFD(step)
	if err = unix.Flock(step, unix.LOCK_SH); err != nil { // as the runtime holds it over its copy
		t.Fatal(err)
	}
	let := make(chan struct{})
	go func() { first.Release(); close(let) }()
	select {
	case <-let:
		t.Error("it did not wait")
	case <-time.After(200 * time.Millisecond):
	}
	if copied(first) != "first" {
		t.Errorf("%s went under the copy", kept)
	}
	if err = unix.Flock(step, unix.LOCK_UN); err != nil {
		t.Fatal(err)
	}
	<-let
	if left := leftovers(t, s); len(left) != 0 {
		t.Fatalf("left: %v", left)
	}
}

// An `up --state` asks what is filed now, and holds it. Somebody who files at that moment is no reason to say that nothing is.
func TestWhatIsFiledNowIsFoundWhileOthersFile(t *testing.T) {
	s := testStore(t)
	builds := make([]ports.StagedApp, 60) // staged before: a test ends in its own goroutine only
	for i := range builds {
		entries := goodApp()
		entries[1].body = fmt.Sprint(i)
		builds[i] = mustStage(t, s, tarOf(t, entries))
	}
	upload(t, s, "first").Release()
	filed := make(chan error, 1)
	go func() {
		for _, st := range builds {
			added, err := s.Install(st, &ports.AppPlan{Sig: "tree:upload", Via: "upload"})
			if err != nil {
				filed <- err
				return
			}
			added.Release()
		}
		filed <- nil
	}()
	for asked, over := 0, false; !over; asked++ {
		select {
		case err := <-filed:
			if err != nil {
				t.Fatal(err)
			}
			over = true
		default:
		}
		now := s.HoldFiled(filepath.Join(s.apps(), "Demo.app"))
		if now == nil {
			t.Errorf("look %d says that nothing is filed", asked)
			continue
		}
		unlock, err := s.lock() // as a launch step
		if err != nil {
			t.Fatal(err)
		}
		if copied(now) == "" {
			t.Errorf("look %d: what it holds is in neither place", asked)
		}
		unlock()
		now.Release()
	}
	for _, st := range builds {
		_ = st.Close()
	}
	if left := leftovers(t, s); len(left) != 0 {
		t.Fatalf("left: %v", left)
	}
}

// The name can be taken away in two more ways: an `app remove`, and an `app add` of other files.
func TestARemoveOrAnAddTakesNoBuildFromALaunch(t *testing.T) {
	s := testStore(t)
	removed := upload(t, s, "removed")
	if _, err := s.Remove(&ports.AppRemoval{Pick: func() (string, bool) { return "Demo", true }}); err != nil {
		t.Fatal(err)
	}
	if got := copied(removed); got != "removed" || isDir(removed.Path) {
		t.Fatalf("the launch copies %q, still filed %v", got, isDir(removed.Path))
	}
	removed.Release()
	replaced := upload(t, s, "replaced")
	st := mustStage(t, s, tarOf(t, goodApp()))
	defer func() { _ = st.Close() }()
	added, err := s.Install(st, &ports.AppPlan{})
	if err != nil || added.Release != nil {
		t.Fatalf("%+v, %v: an add waits for no launch", added, err)
	}
	if got := copied(replaced); got != "replaced" {
		t.Fatalf("the launch copies %q", got)
	}
	replaced.Release()
	if left := leftovers(t, s); len(left) != 0 {
		t.Fatalf("left %v", left)
	}
}

// An `app add` that lands while a launch unpacks its folder: the added app stays, also when the launch saw none before.
func TestAnUploadReplacesNoAddedAppHoweverLateItCame(t *testing.T) {
	s := testStore(t)
	other := goodApp()
	other[1].body = "mine"
	late := mustStage(t, s, tarOf(t, other))
	defer func() { _ = late.Close() }()
	if s.SameBuild("Demo", late) != nil {
		t.Fatal("nothing is filed yet")
	}
	st := mustStage(t, s, tarOf(t, goodApp()))
	defer func() { _ = st.Close() }()
	if _, err := s.Install(st, &ports.AppPlan{}); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Install(late, &ports.AppPlan{Sig: "tree:upload", Via: "upload"}); !errors.Is(err, ports.ErrAddedApp) {
		t.Fatalf("got %v", err)
	}
	if body, err := os.ReadFile(filepath.Join(s.Path("Demo"), "Demo")); err != nil || string(body) != "binary" { //nolint:gosec // the test's own
		t.Fatalf("the added app is %q now, %v", body, err)
	}
}

// Eight launches at once, each of its own folder, over and over: every one copies its own, and nothing is left behind.
func TestManyLaunchesOfOneNameNeverCross(t *testing.T) {
	s := testStore(t)
	var all sync.WaitGroup
	for n := range 8 {
		all.Go(func() {
			for i := range 25 {
				body := fmt.Sprintf("launch %d, build %d", n, i/2) // each build twice: the second finds it filed, or not any more
				added := upload(t, s, body)
				unlock, err := s.lock()
				if err != nil {
					t.Error(err)
					return
				}
				got := copied(added)
				unlock()
				if got != body {
					t.Errorf("%s copies %q", body, got)
				}
				added.Release()
			}
		})
	}
	all.Wait()
	if left := leftovers(t, s); len(left) != 0 || len(s.holds.wanted) != 0 {
		t.Fatalf("left %v, held %v", left, s.holds.wanted)
	}
}

// What is filed at a path now, held as a launch's own upload is: another build filed over it does not take it away.
func TestHoldFiledKeepsWhatIsFiledNow(t *testing.T) {
	s := testStore(t)
	if now := s.HoldFiled(filepath.Join(s.apps(), "Demo.app")); now != nil {
		t.Fatalf("held %+v of an empty registry", now)
	}
	before := time.Now().Add(-time.Second)
	first := upload(t, s, "first")
	first.Release()
	now := s.HoldFiled(first.Path)
	if now == nil || now.Build != first.Build || now.Path != first.Path || now.Info.BundleID == nil || *now.Info.BundleID != *first.Info.BundleID ||
		now.At.Before(before) || now.At.After(time.Now().Add(time.Second)) {
		t.Fatalf("held %+v, filed %+v", now, first)
	}
	upload(t, s, "second").Release()
	if got := copied(now); got != "first" {
		t.Fatalf("the launch copies %q", got)
	}
	now.Release()
	if left := leftovers(t, s); len(left) != 0 {
		t.Fatalf("left %v", left)
	}
}

// Every up on a device that is up asks for the signature of what is filed: a build is read once, the next one filed there anew, and one
// that was replaced before it was read has none.
func TestTheSignatureOfABuildIsReadOnce(t *testing.T) {
	s := testStore(t)
	upload(t, s, "first").Release()
	path := filepath.Join(s.apps(), "Demo.app")
	first := s.HoldFiled(path)
	if first == nil {
		t.Fatal("the first build is not filed")
	}
	defer first.Release()
	sig := s.Signature(first)
	if err := os.WriteFile(filepath.Join(path, "Demo"), []byte("tsrif"), 0o600); err != nil { // no build of the registry is written into
		t.Fatal(err)
	}
	if again := s.Signature(first); sig == "" || again != sig {
		t.Fatalf("read %q, then %q", sig, again)
	}
	upload(t, s, "second").Release()
	second := s.HoldFiled(path)
	if second == nil {
		t.Fatal("the second build is not filed")
	}
	defer second.Release()
	next := s.Signature(second)
	if next == "" || next == sig || s.Signature(first) != sig {
		t.Fatalf("the next build has %q, the one before %q", next, sig)
	}
	for n := range 2 * maxSigned {
		s.holds.sign(fmt.Sprint("build ", n), "a")
	}
	if kept := len(s.holds.signed); kept > maxSigned {
		t.Fatalf("%d signatures are kept", kept)
	}
	if got := s.Signature(second); got != next {
		t.Fatalf("read %q anew, not %q", got, next)
	}
	if got := s.Signature(first); got != "" || s.holds.signature(first.Build) != "" {
		t.Fatalf("another build is filed there, and the one before it has %q", got)
	}
}

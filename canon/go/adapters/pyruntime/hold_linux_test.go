package pyruntime

import (
	"frostline/ports"
	"os"
	"path/filepath"
	"syscall"
	"testing"
	"time"
)

func held(ref ports.ControlRef) bool {
	_, ok := ClockReads{}.Held(ref)
	return ok
}

const stepLaunch = "20261128T101112Z-ab12"

// stepFixture is a state folder with a session whose app run has a control folder.
type stepFixture struct {
	control string
	pages   string
	session ports.ControlRef
}

func newStepFixture(t *testing.T) *stepFixture {
	t.Helper()
	state := t.TempDir()
	must := func(err error) {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
	}
	must(os.Chmod(state, 0o700)) //nolint:gosec // owner-only for the pinned-directory check
	f := &stepFixture{control: filepath.Join(state, "control", stepLaunch), pages: filepath.Join(state, "protected", "time-pages")}
	for _, dir := range []string{f.control, f.pages} {
		must(os.MkdirAll(dir, 0o700))
	}
	for _, dir := range []string{filepath.Join(state, "control"), filepath.Join(state, "protected")} {
		must(os.Chmod(dir, 0o700)) //nolint:gosec // as above
	}
	f.session = ports.ControlRef{Root: state, Launch: stepLaunch, UID: uint32(os.Getuid())} //nolint:gosec // uid
	return f
}

func (f *stepFixture) status(t *testing.T, id, state string, age time.Duration) {
	t.Helper()
	path := filepath.Join(f.control, "frostline-frame-step-"+id+".status")
	if err := os.WriteFile(path, []byte(`{"id":"`+id+`","state":"`+state+`"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	at := time.Now().Add(-age)
	if err := os.Chtimes(path, at, at); err != nil {
		t.Fatal(err)
	}
}

// runner is the frame runner: it holds an exclusive lock on the device's time page for as long as it lives.
func (f *stepFixture) runner(t *testing.T) {
	t.Helper()
	file, err := os.OpenFile(filepath.Join(f.pages, stepLaunch+".page"), os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = file.Close() })
	if err = syscall.Flock(int(file.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		t.Fatal(err)
	}
}

func TestAFrameStepTakeHoldsTheClockOnlyWhileItsRunnerLives(t *testing.T) {
	f := newStepFixture(t)
	if held(f.session) {
		t.Fatal("a device with no take is held")
	}
	f.status(t, "a", "paused", 0)
	// The status is there and the page is not: the runner is gone, and its status holds nothing.
	if held(f.session) {
		t.Fatal("a dead runner's status holds the clock")
	}
	f.runner(t)
	if !held(f.session) {
		t.Fatal("a take whose runner lives does not hold the clock")
	}
}

func TestOnlyTheStatesThatHoldTheClockAreHeldAndTheNewestStatusWins(t *testing.T) {
	f := newStepFixture(t)
	f.runner(t)
	for state, want := range map[string]bool{"warmup": true, "stepping": true, "paused": true, "frozen": true, "done": false, "failed": false, "": false} {
		f.status(t, "a", state, 0)
		if got := held(f.session); got != want {
			t.Errorf("state %q: held %v, want %v", state, got, want)
		}
	}
	// A newer record that holds nothing does not hide an older one that still does: the newest first is looked at, and only a hold stops.
	f.status(t, "old", "paused", time.Minute)
	f.status(t, "new", "done", 0)
	if !held(f.session) {
		t.Error("an older take that still holds is not seen")
	}
}

func TestATimeScaleRequestTakesTheClockBackFromATake(t *testing.T) {
	f := newStepFixture(t)
	f.runner(t)
	f.status(t, "a", "paused", 0)
	if err := os.WriteFile(filepath.Join(f.control, "frostline-time-scale-a.json"), []byte(`{}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if held(f.session) {
		t.Fatal("a take that a time-scale request replaced still holds")
	}
}

func TestAStatusThatIsALinkOrSaysNothingUsableIsNotAHold(t *testing.T) {
	f := newStepFixture(t)
	f.runner(t)
	other := filepath.Join(t.TempDir(), "elsewhere")
	if err := os.WriteFile(other, []byte(`{"id":"x","state":"paused"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(other, filepath.Join(f.control, "frostline-frame-step-x.status")); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(f.control, "frostline-frame-step-y.status"), []byte(`not json`), 0o600); err != nil {
		t.Fatal(err)
	}
	if held(f.session) {
		t.Fatal("a link or a broken record holds the clock")
	}
}

// A launch name is checked here, whoever built the reference: it names a folder and a time page below the state, so nothing but the
// name the runner gives a launch opens either.
func TestALaunchNameThatIsNotARunnersIsNoFolderAndNoPage(t *testing.T) {
	f := newStepFixture(t)
	f.runner(t)
	f.status(t, "a", "paused", 0)
	for _, name := range []string{"../control/" + stepLaunch, stepLaunch + "/..", "x", ""} {
		ref := f.session
		ref.Launch = name
		if held(ref) {
			t.Errorf("launch %q holds the clock", name)
		}
		if runnerAlive(ref) != ports.AliveUnknown {
			t.Errorf("launch %q has a runner", name)
		}
	}
	if !held(f.session) {
		t.Fatal("the fixture's own launch holds nothing")
	}
}

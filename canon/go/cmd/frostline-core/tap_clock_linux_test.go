package main

import (
	"context"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/adapters/guest/validated"
	"frostline/adapters/hostfacts"
	"frostline/domain/model"
	"frostline/ports/fake"
	"frostline/schema"
)

const clockRun = "20261125T101112Z-ab12"

// clockState is a state folder with the launch's host-owned control folder, and the evidence of a session that uses it.
func clockState(t *testing.T, record string, scale model.TimeScale) *tapEvidence {
	t.Helper()
	root := t.TempDir()
	control := filepath.Join(root, "control", clockRun)
	if err := os.MkdirAll(control, 0o700); err != nil {
		t.Fatal(err)
	}
	if record != "" {
		if err := os.WriteFile(filepath.Join(control, "frostline-time-page.state.json"), []byte(record), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	return &tapEvidence{native: &nativeTap{uid: uint32(os.Getuid())}, //nolint:gosec // a uid
		session: hostfacts.ControlSession{TimeScale: scale, Launch: hostfacts.NewLaunchName(filepath.Join(root, "demoapp-launch", "r", clockRun)),
			Endpoint: hostfacts.ControlEndpoint{Root: root, UID: uint32(os.Getuid())}}} //nolint:gosec // a uid
}

// segment is the record the runner writes at a live commit: device time = app + (host time - host) / n.
func segment(n int, host, app model.MonotonicNS) string {
	return `{"clock":"live","why":null,"n":` + strconv.Itoa(n) + `,"t_ns":1,"seq":4,"host_mono_ns":` +
		strconv.FormatInt(int64(host), 10) + `,"app_mono_ns":` + strconv.FormatInt(int64(app), 10) + `}`
}

// readThrough reads the frames directory as the tap-ready wait does, through the real decoders.
func readThrough(t *testing.T, d *displayDir) func() (reading, error) {
	t.Helper()
	pinned := d.open()
	return func() (reading, error) { return readDisplay(t.Context(), pinned, 402, 874) }
}

// A device that was frozen for 30 s and resumed: its clock is 30 s behind the host's, and so are the times DisplayHost stamps
// on its records. A screen that is changing now must not read as 30 s old.
func TestTapReadyOnAResumedDeviceThatLagsByThirtySeconds(t *testing.T) {
	const (
		lag    = 30_000 * ms
		resume = 100_000 * ms
	)
	e := clockState(t, segment(1, resume, resume-lag), 1)
	dir := newDisplayDir(t)
	onHost := e.readyClock()
	if onHost == nil {
		t.Fatal("a resumed device at real rate has a clock that maps")
	}
	for name, test := range map[string]struct { //nolint:govet // table order
		changedAgo model.MonotonicNS
		waited     bool
	}{
		"changing now":          {50 * ms, true},
		"just inside the quiet": {240 * ms, true},
		"quiet for a second":    {1_000 * ms, false},
	} {
		now := resume + 5_000*ms
		dir.set(7, uint64(now-lag-test.changedAgo), [4]int32{0, 300, 402, 200}, "") //nolint:gosec // a positive test time
		clock := fake.NewClock(now)
		result, err := quietWait(t.Context(), clock, onHost, readThrough(t, dir))
		if err != nil {
			t.Fatal(err)
		}
		if result.Waited != test.waited || result.LastPresent != time.Duration(test.changedAgo) {
			t.Fatalf("%s: %+v", name, result)
		}
	}
	// Without the mapping the same record reads as 30 s old, and the tap would go at once.
	now := resume + 5_000*ms
	dir.set(8, uint64(now-lag-50*ms), [4]int32{0, 300, 402, 200}, "") //nolint:gosec // a positive test time
	early, err := quietWait(t.Context(), fake.NewClock(now), hostTimes, readThrough(t, dir))
	if err != nil || early.Waited || early.LastPresent < 30*time.Second {
		t.Fatalf("the case proves nothing: %+v, %v", early, err)
	}
	// The settle compares a present record's time with the input's receipt on the host clock too.
	if got := e.drawnAt(now - lag); got != now {
		t.Fatalf("drawn at %d, want %d", got, now)
	}
}

func TestDeviceClockReadsWhatPythonReads(t *testing.T) {
	const at = 90_000 * ms
	for name, test := range map[string]struct { //nolint:govet // table order
		record string
		scale  model.TimeScale
		want   model.MonotonicNS // 0: cannot be mapped
		ready  bool
	}{
		"never switched":      {"", 1, at, true},
		"on the host clock":   {segment(1, 7_000*ms, 7_000*ms), 1, at, true},
		"resumed":             {segment(1, 100_000*ms, 70_000*ms), 1, at + 30_000*ms, true},
		"held by a freeze":    {`{"clock":"held","why":null,"n":1,"host_mono_ns":9,"app_mono_ns":5}`, 1, 0, false},
		"the runner not sure": {`{"clock":"unknown","why":"x","n":1,"host_mono_ns":9,"app_mono_ns":5}`, 1, 0, false},
		"no segment in it":    {`{"clock":"live","why":null,"n":1,"t_ns":5}`, 1, 0, false},
		// Device time 90 s is 10 s past the segment's start, which is 40 host seconds at rate 4.
		"slowed while running":     {segment(4, 100_000*ms, 80_000*ms), 1, 140_000 * ms, false},
		"a fixed scale":            {"", 8, 0, false},
		"a fixed scale, a segment": {segment(8, 100_000*ms, 80_000*ms), 8, 180_000 * ms, false},
		"not a record":             {`{"clock":`, 1, 0, false},
		"too large":                {`{"clock":"live","why":"` + strings.Repeat("a", 5000) + `"}`, 1, 0, false},
		"a rate out of range":      {segment(5000, 100_000*ms, 80_000*ms), 1, 0, false},
		"a time that is no time":   {segment(1, 100_000*ms, -5), 1, 0, false},
	} {
		e := clockState(t, test.record, test.scale)
		got, mapped := hostfacts.ReadDeviceClock(&e.session, e.native.uid).HostTime(at)
		if got != test.want || mapped != (test.want != 0) {
			t.Fatalf("%s: %d, %v; want %d", name, got, mapped, test.want)
		}
		if (e.readyClock() != nil) != test.ready {
			t.Fatalf("%s: the tap-ready age shortcut is allowed %v, want %v", name, !test.ready, test.ready)
		}
		if drawn := e.drawnAt(at); drawn != test.want {
			t.Fatalf("%s: drawn at %d", name, drawn)
		}
	}
}

// A record that is not the host's own proves nothing: it is never read through a link, from a folder others can enter or from
// anything but a regular file, and it is not taken to mean "no freeze happened".
func TestDeviceClockRefusesARecordItCannotTrust(t *testing.T) {
	good := segment(1, 100_000*ms, 70_000*ms)
	for name, spoil := range map[string]func(t *testing.T, control string){
		"a link": func(t *testing.T, control string) {
			elsewhere := filepath.Join(t.TempDir(), "record")
			record := filepath.Join(control, "frostline-time-page.state.json")
			if err := os.WriteFile(elsewhere, []byte(good), 0o600); err != nil {
				t.Fatal(err)
			}
			if err := os.Remove(record); err != nil {
				t.Fatal(err)
			}
			if err := os.Symlink(elsewhere, record); err != nil {
				t.Fatal(err)
			}
		},
		"an open folder": func(t *testing.T, control string) {
			if err := os.Chmod(control, 0o755); err != nil { //nolint:gosec // the case under test
				t.Fatal(err)
			}
		},
		"a directory": func(t *testing.T, control string) {
			record := filepath.Join(control, "frostline-time-page.state.json")
			if err := os.Remove(record); err != nil {
				t.Fatal(err)
			}
			if err := os.Mkdir(record, 0o700); err != nil {
				t.Fatal(err)
			}
		},
	} {
		e := clockState(t, good, 1)
		spoil(t, filepath.Join(e.session.Endpoint.Root, "control", clockRun))
		if _, mapped := hostfacts.ReadDeviceClock(&e.session, e.native.uid).HostTime(5_000 * ms); mapped || e.readyClock() != nil {
			t.Fatalf("%s: the record was trusted", name)
		}
	}
}

// The call starts in the orientation the device publishes, and the target resolution sees the same one: a `tap --text` on a
// landscape scene must not take the tree's display points for interface points.
func TestTheTapAdoptsTheSceneOrientation(t *testing.T) {
	e := clockState(t, "", 1)
	e.native.state = e.session.Endpoint.Root
	display := filepath.Join(e.native.state, "frames")
	if err := os.Mkdir(display, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(display, "scene-orientation"), []byte("3\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	e.session.Frames = model.NewGuestPath(display)
	e.session.Geometry = model.Geometry{Width: 402, Height: 874, Orientation: model.Portrait}
	if got := e.adoptOrientation(t.Context()); got != model.LandscapeRight || e.session.Geometry.Orientation != got {
		t.Fatalf("adopted %v, evidence holds %v", got, e.session.Geometry.Orientation)
	}
	e.treeOf = func(context.Context) (validated.Tree, error) { return targetTree(t, logIn800), nil }
	label := "Log In"
	if _, err := e.resolveTarget(t.Context(), &schema.TapArgs{Text: &label}); err == nil {
		t.Fatal("a text target resolved on a landscape scene")
	}
	// A caller who works in display points stays in portrait.
	e.displayPoints = true
	e.session.Geometry.Orientation = model.Portrait
	if got := e.adoptOrientation(t.Context()); got != model.Portrait {
		t.Fatalf("display points: %v", got)
	}
}

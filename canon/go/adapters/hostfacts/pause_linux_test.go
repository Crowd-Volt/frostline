package hostfacts

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/domain/model"
	"frostline/ports"
)

// fakeSystemd is systemd's freezer for one unit: freeze and thaw set its FreezerState (and the unit's cgroup.freeze, as systemd
// does), and every call is recorded.
type fakeSystemd struct {
	state string
	fails error
	calls []string
}

func pauserFor(t *testing.T, sd *fakeSystemd, unit string) (*Pauser, string) {
	t.Helper()
	uid := uint32(os.Getuid()) //nolint:gosec // a uid
	f := &ForkSource{UID: uid, roots: burstRoots{cgroup: t.TempDir()}, freezerState: func(string) string { return sd.state }}
	dir := fakeUnitAt(t, f.appSlice(unit+".service"), "")
	p := &Pauser{Fork: f,
		session: func(_ context.Context, device model.DeviceID) (ControlSession, error) {
			if device == "none" {
				return ControlSession{}, ErrNoControlSession
			}
			return ControlSession{Unit: unit, Prefix: model.NewGuestPath("/s/dn-aaaaaa/p")}, nil
		},
		systemctl: func(_ context.Context, verb, name string) error {
			sd.calls = append(sd.calls, verb+" "+name)
			if sd.fails != nil {
				return sd.fails
			}
			value := map[string]string{"freeze": "1", "thaw": "0"}[verb]
			sd.state = map[string]string{"freeze": systemdFrozen, "thaw": systemdRunning}[verb]
			return os.WriteFile(filepath.Join(dir, "cgroup.freeze"), []byte(value), 0o600)
		},
	}
	return p, dir
}

func TestPauseAndResumeAreSystemdsFreezerOnTheSessionsUnit(t *testing.T) {
	sd := &fakeSystemd{state: systemdRunning}
	p, _ := pauserFor(t, sd, "ios-linux-app-h85-I-a")
	ctx := t.Context()
	if already, err := p.Pause(ctx, "d1"); err != nil || already {
		t.Fatalf("pause: %v %v", already, err)
	}
	if paused, err := p.Paused(ctx, "d1"); err != nil || !paused {
		t.Fatalf("paused: %v %v", paused, err)
	}
	if already, err := p.Pause(ctx, "d1"); err != nil || !already {
		t.Fatalf("a second pause: %v %v", already, err)
	}
	if already, err := p.Resume(ctx, "d1"); err != nil || already {
		t.Fatalf("resume: %v %v", already, err)
	}
	if already, err := p.Resume(ctx, "d1"); err != nil || !already {
		t.Fatalf("a second resume: %v %v", already, err)
	}
	if want := []string{"freeze ios-linux-app-h85-I-a.service", "thaw ios-linux-app-h85-I-a.service"}; strings.Join(sd.calls, ",") != strings.Join(want, ",") {
		t.Fatalf("systemctl calls %v", sd.calls)
	}
}

// A device whose unit a live fork hold of this core holds still (cgroup.freeze set, systemd running) is not paused over the hold,
// and a resume leaves the hold to the fork; a unit systemd is changing, or holds in another state, is refused; a device with no
// session is not paused.
func TestPauseRefusesWhatItDoesNotOwn(t *testing.T) {
	ctx := t.Context()
	sd := &fakeSystemd{state: systemdRunning}
	p, dir := pauserFor(t, sd, "ios-linux-app-h85-I-b")
	if err := freezeUnit(dir, true); err != nil {
		t.Fatal(err)
	}
	hold := &held{unit: dir}
	liveHolds.Store(dir, hold)
	t.Cleanup(func() { liveHolds.CompareAndDelete(dir, hold) })
	var refused *ports.ErrPause
	if _, err := p.Pause(ctx, "d1"); !errors.As(err, &refused) || !strings.Contains(refused.Why, "a fork is copying") {
		t.Fatalf("pause over a fork hold: %v", err)
	}
	if already, err := p.Resume(ctx, "d1"); err != nil || !already || freezeValue(t, dir) != "1" {
		t.Fatalf("resume over a fork hold: %v %v %s", already, err, freezeValue(t, dir))
	}
	if paused, _ := p.Paused(ctx, "d1"); paused {
		t.Fatal("a fork hold reads as a pause")
	}
	liveHolds.CompareAndDelete(dir, hold)
	if err := freezeUnit(dir, false); err != nil {
		t.Fatal(err)
	}
	for _, state := range []string{systemdFreezing, systemdThawing} {
		sd.state = state
		if _, err := p.Pause(ctx, "d1"); !errors.As(err, &refused) || !strings.Contains(refused.Why, "try again") {
			t.Fatalf("pause while %s: %v", state, err)
		}
	}
	if len(sd.calls) != 0 {
		t.Fatalf("systemctl was run: %v", sd.calls)
	}
	if paused, err := p.Paused(ctx, "none"); err != nil || paused {
		t.Fatalf("no session: %v %v", paused, err)
	}
	if _, err := p.Pause(ctx, "none"); err == nil {
		t.Fatal("a device with no session was paused")
	}
}

// The kernel's freeze is what pause, resume and the gate go by when systemd's record disagrees (systemd 255 does not show a raw
// cgroup.freeze write, and keeps "frozen" over a raw thaw): a unit stopped by a freeze that is no live fork hold (a fork's thaw that
// gave up) reads as paused, pauses as already, and a resume thaws it directly; a unit systemd records frozen while the kernel runs
// it is not paused, and a pause thaws systemd's record before it freezes.
func TestTheKernelsFreezeDecidesWhenSystemdDisagrees(t *testing.T) {
	ctx := t.Context()
	sd := &fakeSystemd{state: systemdRunning}
	p, dir := pauserFor(t, sd, "ios-linux-app-h85-I-d")
	if err := freezeUnit(dir, true); err != nil { // a fork's thaw that gave up: no hold of this core, systemd running
		t.Fatal(err)
	}
	if paused, err := p.Paused(ctx, "d1"); err != nil || !paused {
		t.Fatalf("a stray freeze: paused %v %v", paused, err)
	}
	if already, err := p.Pause(ctx, "d1"); err != nil || !already {
		t.Fatalf("pause of a stopped unit: %v %v", already, err)
	}
	if already, err := p.Resume(ctx, "d1"); err != nil || already || freezeValue(t, dir) != "0" {
		t.Fatalf("resume of a stray freeze: %v %v %s", already, err, freezeValue(t, dir))
	}
	if len(sd.calls) != 0 {
		t.Fatalf("systemctl was run for a stray freeze: %v", sd.calls)
	}
	sd.state = systemdFrozen // a raw thaw under a pause: systemd still says frozen, the kernel runs the unit
	if paused, _ := p.Paused(ctx, "d1"); paused {
		t.Fatal("a running unit reads as paused")
	}
	if already, err := p.Pause(ctx, "d1"); err != nil || already || freezeValue(t, dir) != "1" {
		t.Fatalf("pause under a stale systemd record: %v %v %s", already, err, freezeValue(t, dir))
	}
	if want := "thaw ios-linux-app-h85-I-d.service,freeze ios-linux-app-h85-I-d.service"; strings.Join(sd.calls, ",") != want {
		t.Fatalf("systemctl calls %v", sd.calls)
	}
}

// A freeze systemctl refuses, or one systemd does not then report, is an error the caller is told.
func TestAPauseSystemdDoesNotConfirmIsAnError(t *testing.T) {
	sd := &fakeSystemd{state: systemdRunning, fails: &ports.ErrPause{Why: "systemctl --user freeze x failed: no freezer"}}
	p, _ := pauserFor(t, sd, "ios-linux-app-h85-I-c")
	var refused *ports.ErrPause
	if _, err := p.Pause(t.Context(), "d1"); !errors.As(err, &refused) || !strings.Contains(refused.Why, "no freezer") {
		t.Fatalf("%v", err)
	}
	sd.fails = nil
	p.systemctl = func(context.Context, string, string) error { return nil } // answers, but nothing froze
	if _, err := p.Pause(t.Context(), "d1"); !errors.As(err, &refused) || !strings.Contains(refused.Why, "did not report") {
		t.Fatalf("%v", err)
	}
}

// A fork's thaw retried in the background waits for the unit's freeze lock (a pause's check-then-freeze is never between its read
// and its write), and leaves a freeze a pause made since: systemd says frozen and did not show the hold's own raw freeze. A
// systemd that showed the hold's own freeze says "frozen" of the hold itself, which is thawed, and so is a hold not asked yet.
func TestAThawRetryLeavesAPauseAndWaitsForTheUnitLock(t *testing.T) {
	unit := fakeUnit(t, "")
	sd := systemdFrozen
	f := &ForkSource{freezerState: func(string) string { return sd }}
	h := &held{unit: unit, fork: f, bg: t.Context(), state: t.TempDir(), uid: uint32(os.Getuid())} //nolint:gosec // a uid
	frozen := func() {
		t.Helper()
		if err := freezeUnit(unit, true); err != nil {
			t.Fatal(err)
		}
	}
	no, yes := false, true
	frozen()
	h.reflects = &no
	if !h.thawOnce(t.Context()) || freezeValue(t, unit) != "1" {
		t.Fatalf("a pause's freeze was thawed: %s", freezeValue(t, unit))
	}
	for _, reflects := range []*bool{&yes, nil} {
		h.reflects = reflects
		if !h.thawOnce(t.Context()) || freezeValue(t, unit) != "0" {
			t.Fatalf("reflects %v: the hold's own freeze was left: %s", reflects, freezeValue(t, unit))
		}
		frozen()
	}
	sd, h.reflects = systemdRunning, &no
	unlock := lockUnit(unit)
	done := make(chan bool, 1)
	go func() { done <- h.thawOnce(t.Context()) }()
	select {
	case <-done:
		t.Fatal("a thaw try ran while a pause held the unit's lock")
	case <-time.After(100 * time.Millisecond):
	}
	if freezeValue(t, unit) != "1" {
		t.Fatal("the unit was thawed under the lock")
	}
	unlock()
	select {
	case ok := <-done:
		if !ok || freezeValue(t, unit) != "0" {
			t.Fatalf("after the lock: %v %s", ok, freezeValue(t, unit))
		}
	case <-time.After(30 * time.Second):
		t.Fatal("the thaw try never ran")
	}
}

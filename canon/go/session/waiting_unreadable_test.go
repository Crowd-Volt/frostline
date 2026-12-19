package session

import (
	"errors"
	"slices"
	"testing"
	"time"
)

// SEC-3424-delta2 F-D: a device the start's pass leaves waiting (its ended core's launch has written no record of its own yet) is
// unreadable until a pass of that device settles it. Its launch's run can go live, and its record be written, before the device's
// watcher passes: in that gap the device is never free, for another session's look or claim, whatever kind of claim waits on it.
func TestAWaitingDeviceIsUnreadableUntilItsPassSettlesIt(t *testing.T) {
	for _, kind := range []string{"a first launch", "a launch again"} {
		t.Run(kind, func(t *testing.T) {
			t.Cleanup(func() { endedUnsettled.Store(false); settledOn("dev", true) })
			var core *Store
			var devices runs
			if kind == "a launch again" {
				core, devices, _ = heldFromRun0(t)
			} else {
				core, devices, _ = claimCore(t)
			}
			started := &Started{Name: "dev", Ends: EndsSession}
			if err := core.ClaimStarted("sessa", started); err != nil { // the ended core's launch: its token, then it ended
				t.Fatal(err)
			}
			restarted := restartedCore(core)
			before := func(string) (NewestRun, bool) { return NewestRun{ID: "run-0", Before: true}, true }
			if _, _, waiting, err := restarted.SettleUnbound("", false, before); err != nil || !slices.Equal(waiting, []string{"dev"}) {
				t.Fatalf("the start pass: waiting %v, %v", waiting, err)
			}
			devices.setDev("run-1", true) // the ended core's launch's run, live; its record written, no pass of dev yet
			if got := restarted.Owners("dev"); len(got) != 1 || !IsUnreadable(got[0]) {
				t.Errorf("before dev's pass: Owners(dev) = %v, want the unread owner", got)
			}
			if err := restarted.ClaimStarted("sesst", &Started{Name: "dev", Ends: EndsSession}); !errors.Is(err, ErrUnreadable) {
				t.Errorf("another session's claim of dev before its pass = %v, want ErrUnreadable", err)
			}
			if _, _, waiting, err := restarted.SettleUnbound("dev", false, before); err != nil || len(waiting) != 1 {
				t.Fatalf("a pass of dev that still finds the record of the start: waiting %v, %v", waiting, err)
			}
			if got := restarted.Owners("dev"); len(got) != 1 || !IsUnreadable(got[0]) {
				t.Errorf("after a pass that leaves dev waiting: Owners(dev) = %v, want the unread owner", got)
			}
			written := func(string) (NewestRun, bool) { return NewestRun{ID: "run-1", Launch: started.Launch}, true }
			if b, _, _, err := restarted.SettleUnbound("dev", false, written); err != nil || b != 1 {
				t.Fatalf("dev's pass once its record is written: bound %d, %v", b, err)
			}
			if got := restarted.Owners("dev"); !slices.Equal(got, []ID{"sessa"}) {
				t.Errorf("after the pass that binds it: Owners(dev) = %v, want [sessa]", got)
			}
		})
	}
}

// unsettledCleared clears, at t's end, what settle passes leave in the process (endedUnsettled and every device's mark), so no
// later test starts from them, in whatever order the tests run.
func unsettledCleared(t *testing.T) {
	t.Helper()
	t.Cleanup(func() {
		endedUnsettled.Store(false)
		devicesUnsettled.mu.Lock()
		defer devicesUnsettled.mu.Unlock()
		clear(devicesUnsettled.on)
	})
}

// SEC-3506 R2 (the reviewer's P1): a pass over every device while the core serves (the start's retry) finds this core's launch again
// under way, with a newer record and another token. It leaves the launch alone (its Again stays), and the launch's new run is the
// session's until Launched names it: no other session takes it.
func TestARetryPassLeavesThisCoresLaunchAgainAlone(t *testing.T) {
	core, devices, _ := heldFromRun0(t)
	restarted := restartedCore(core)
	first := &Started{Name: "dev", Ends: EndsSession}
	if err := restarted.ClaimStarted("sessa", first); err != nil { // sessa launches dev again in this core: run-1, settled
		t.Fatal(err)
	}
	devices.setDev("run-1", false)
	if err := restarted.Launched("sessa", "dev", "run-1"); err != nil {
		t.Fatal(err)
	}
	second := &Started{Name: "dev", Ends: EndsSession}
	if err := restarted.ClaimStarted("sessa", second); err != nil { // and again: under way
		t.Fatal(err)
	}
	retry := func(string) (NewestRun, bool) { return NewestRun{ID: "run-1", Launch: first.Launch}, true }
	if b, d, w, err := restarted.SettleUnbound("", false, retry); err != nil || b+d+len(w) != 0 {
		t.Fatalf("a retry pass over this core's launch again: bound %d dropped %d waiting %v, %v; want it left alone", b, d, w, err)
	}
	if claim := claimOf(restarted.Read("sessa")); claim == nil || claim.Again != second.Launch {
		t.Errorf("after the retry pass sessa's claim is %+v, want its launch again's token %q", claim, second.Launch)
	}
	devices.setDev("run-2", true) // the launch's new run, live before Launched
	if got := restarted.Owners("dev"); !slices.Equal(got, []ID{"sessa"}) {
		t.Errorf("run-2 live before Launched: Owners(dev) = %v, want [sessa]", got)
	}
	if err := restarted.ClaimStarted("sesst", &Started{Name: "dev", Ends: EndsSession}); !errors.Is(err, ErrOwned) {
		t.Errorf("another session's claim meanwhile = %v, want ErrOwned", err)
	}
}

// SEC-3506 R1 (the reviewer's P2): a pass over every device during this core's own fresh launch neither waits on it nor marks its
// device. When that launch fails and its Launched cannot write, the claim it leaves lapses as on main: past launchWindow the device
// is free, never unreadable for good.
func TestARetryPassNeverMarksThisCoresOwnLaunch(t *testing.T) {
	core, devices, failOpen := claimCore(t)
	now := time.Unix(1_800_000_000, 0)
	core.now = func() time.Time { return now }
	if err := core.ClaimStarted("sessa", &Started{Name: "dev", Ends: EndsSession}); err != nil {
		t.Fatal(err)
	}
	before := func(string) (NewestRun, bool) { return NewestRun{ID: "run-0", Before: true}, true }
	if _, _, waiting, err := core.SettleUnbound("", false, before); err != nil || len(waiting) != 0 || unsettledNow("dev") {
		t.Fatalf("a retry pass during sessa's own launch: waiting %v, %v, dev marked %v; want nothing waiting or marked", waiting, err, unsettledNow("dev"))
	}
	*failOpen = "sessa.json"
	if err := core.Launched("sessa", "dev", ""); err == nil { // the launch made no run, and its Launched cannot read the record
		t.Fatal("Launched read a record the test made unreadable")
	}
	*failOpen = ""
	now = now.Add(launchWindow + time.Minute)
	devices.setDev("run-p", true) // a person's run
	if got := core.Owners("dev"); len(got) != 0 {
		t.Errorf("past launchWindow: Owners(dev) = %v, want none", got)
	}
	if err := core.ClaimStarted("sesst", &Started{Name: "dev", Ends: EndsSession}); err != nil {
		t.Errorf("another session's claim past launchWindow = %v, want it taken", err)
	}
}

// A device's pass that settles it clears its mark: a later claim of this core's whose launch fails and whose Launched cannot write
// lapses as any claim does (launchWindow), and the device is not left unreadable by the mark of a wait that ended.
func TestASettledDeviceKeepsNoMark(t *testing.T) {
	core, devices, failOpen := claimCore(t)
	now := time.Unix(1_800_000_000, 0)
	core.now = func() time.Time { return now }
	if err := core.ClaimStarted("sessa", &Started{Name: "dev", Ends: EndsSession}); err != nil { // the ended core's launch
		t.Fatal(err)
	}
	restarted := restartedCore(core)
	before := func(string) (NewestRun, bool) { return NewestRun{ID: "run-0", Before: true}, true }
	if _, _, waiting, err := restarted.SettleUnbound("", false, before); err != nil || !slices.Equal(waiting, []string{"dev"}) {
		t.Fatalf("the start pass: waiting %v, %v", waiting, err)
	}
	if _, dropped, _, err := restarted.SettleUnbound("dev", true, before); err != nil || dropped != 1 { // the window: no record came
		t.Fatalf("the final pass: dropped %d, %v", dropped, err)
	}
	if err := restarted.ClaimStarted("sessa", &Started{Name: "dev", Ends: EndsSession}); err != nil { // this core's own launch
		t.Fatal(err)
	}
	*failOpen = "sessa.json"
	if err := restarted.Launched("sessa", "dev", ""); err == nil { // it made no run, and its Launched cannot read the record
		t.Fatal("Launched read a record the test made unreadable")
	}
	*failOpen = ""
	now = now.Add(launchWindow + time.Minute)
	devices.setDev("run-p", true) // a person's run
	if got := restarted.Owners("dev"); len(got) != 0 {
		t.Errorf("past launchWindow, after dev's wait ended: Owners(dev) = %v, want none", got)
	}
}

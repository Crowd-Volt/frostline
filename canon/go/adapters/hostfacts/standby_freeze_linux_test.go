package hostfacts

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func freezerFor(t *testing.T, unit string, still func() bool) (*StandbyFreezer, *fakeSystemd, string) {
	t.Helper()
	sd := &fakeSystemd{state: systemdRunning}
	p, dir := pauserFor(t, sd, unit)
	writeCPU(t, dir, 0)
	f := NewStandbyFreezer(p, func(context.Context, string, string) bool { return still() })
	f.window, f.minAge = 20*time.Millisecond, 0
	return f, sd, dir
}

func writeCPU(t *testing.T, dir string, usec int64) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(dir, "cpu.stat"), []byte("usage_usec "+strconv.FormatInt(usec, 10)+"\nuser_usec 0\n"), 0o600); err != nil {
		t.Error(err)
	}
}

func frozenWithin(dir string, d time.Duration) bool {
	for end := time.Now().Add(d); time.Now().Before(end); time.Sleep(2 * time.Millisecond) {
		if held, err := readFreeze(dir); err == nil && held == "1" {
			return true
		}
	}
	return false
}

// A free standby that stays idle for a window is frozen through systemd, once; its Release thaws it before it returns.
func TestAnIdleFreeStandbyIsFrozenAndItsReleaseThawsIt(t *testing.T) {
	unit := "ios-linux-app-h85-I-s1"
	f, sd, dir := freezerFor(t, unit, func() bool { return true })
	f.Watch("d1", unit)
	f.Watch("d1", unit) // the same standby again: one watch
	if !frozenWithin(dir, 2*time.Second) {
		t.Fatal("an idle free standby was not frozen")
	}
	if err := f.Release(t.Context(), "d1", unit); err != nil {
		t.Fatal(err)
	}
	if held, _ := readFreeze(dir); held != "0" {
		t.Fatalf("released standby left frozen (cgroup.freeze %q)", held)
	}
	assertFreezeThenThaws(t, sd.calls, unit)
}

// A standby younger than its minimum age is not frozen however idle it is (its runner's one-time resource-view check runs
// 20 s after the mount: frozen first, the check would run at the thaw, beside the claim).
func TestAStandbyIsNotFrozenBeforeItsMinimumAge(t *testing.T) {
	unit := "ios-linux-app-h85-I-s1"
	f, sd, dir := freezerFor(t, unit, func() bool { return true })
	f.minAge = 300 * time.Millisecond
	started := time.Now()
	f.Watch("d1", unit)
	if !frozenWithin(dir, 3*time.Second) {
		t.Fatal("an idle free standby was not frozen after its minimum age")
	}
	if waited := time.Since(started); waited < f.minAge {
		t.Fatalf("frozen after %v, before its minimum age %v", waited, f.minAge)
	}
	if err := f.Release(t.Context(), "d1", unit); err != nil {
		t.Fatal(err)
	}
	assertFreezeThenThaws(t, sd.calls, unit)
}

// assertFreezeThenThaws: one freeze, then only thaws (the watch's own undo when it ends after a freeze, and the Release's, which
// is always sent after a freeze was tried: SEC-3471-delta D2).
func assertFreezeThenThaws(t *testing.T, calls []string, unit string) {
	t.Helper()
	if len(calls) < 2 || calls[0] != "freeze "+unit+".service" {
		t.Fatalf("systemctl calls %v, want a freeze then thaws", calls)
	}
	for _, call := range calls[1:] {
		if call != "thaw "+unit+".service" {
			t.Fatalf("systemctl calls %v, want a freeze then thaws", calls)
		}
	}
}

// A standby that keeps using CPU is never frozen; a standby that is no longer free when its window ends is left alone; a Release
// of a standby that was never frozen calls no systemctl. No wall-clock race: the CPU reader grows a whole CPU
// second at every read, and the test waits for reads, not for time.
func TestABusyOrTakenStandbyIsNotFrozen(t *testing.T) {
	unit := "ios-linux-app-h85-I-s2"
	f, sd, dir := freezerFor(t, unit, func() bool { return true })
	var reads atomic.Int64
	f.cpu = func(string) time.Duration { return time.Duration(reads.Add(1)) * time.Second }
	f.Watch("d1", unit)
	for end := time.Now().Add(10 * time.Second); reads.Load() < 12 && time.Now().Before(end); time.Sleep(time.Millisecond) {
	}
	if err := f.Release(t.Context(), "d1", unit); err != nil {
		t.Fatal(err)
	}
	if held, _ := readFreeze(dir); reads.Load() < 12 || held != "0" || len(sd.calls) != 0 {
		t.Fatalf("a busy standby: %d reads, cgroup.freeze %q, systemctl calls %v", reads.Load(), held, sd.calls)
	}

	unit = "ios-linux-app-h85-I-s3"
	var asked atomic.Int32
	f, sd, dir = freezerFor(t, unit, func() bool { asked.Add(1); return false })
	f.Watch("d1", unit)
	<-watchDone(t, f) // the watch ends by itself once it reads the record no longer free
	if err := f.Release(t.Context(), "d1", unit); err != nil {
		t.Fatal(err)
	}
	if held, _ := readFreeze(dir); asked.Load() != 1 || held != "0" || len(sd.calls) != 0 {
		t.Fatalf("a taken standby: still asked %d times, cgroup.freeze %q, systemctl calls %v", asked.Load(), held, sd.calls)
	}
}

// watchDone is the done channel of d1's watch; a test with no such watch fails here.
func watchDone(t *testing.T, f *StandbyFreezer) <-chan struct{} {
	t.Helper()
	f.mu.Lock()
	w := f.watches["d1"]
	f.mu.Unlock()
	if w == nil {
		t.Fatal("no watch for d1")
		return nil
	}
	return w.done
}

// SEC-3471 F6: a record that goes not free during the freeze through a writer that never calls Release (reconcile's orphan
// write) is thawed by the watch itself, after the freeze.
func TestAStandbyNoLongerFreeAfterItsFreezeIsThawedWithoutARelease(t *testing.T) {
	unit := "ios-linux-app-h85-I-s5"
	var reads atomic.Int32
	f, sd, dir := freezerFor(t, unit, func() bool { return reads.Add(1) == 1 })
	f.Watch("d1", unit)
	<-watchDone(t, f)
	if held, _ := readFreeze(dir); held != "0" || reads.Load() != 2 {
		t.Fatalf("cgroup.freeze %q after %d reads of the record, calls %v", held, reads.Load(), sd.calls)
	}
	if want := "freeze " + unit + ".service,thaw " + unit + ".service"; strings.Join(sd.calls, ",") != want {
		t.Fatalf("systemctl calls %v, want %s", sd.calls, want)
	}
}

// SEC-3471 F2: a thaw that fails, or that systemd does not confirm (the unit still frozen), is Release's error, so the claim
// that asked is refused rather than published to a frozen runner.
func TestAReleaseWhoseThawFailsSaysSo(t *testing.T) {
	for name, breakThaw := range map[string]func(sd *fakeSystemd){
		"thaw fails":       func(sd *fakeSystemd) { sd.fails = errors.New("Failed to thaw unit") },
		"thaw unconfirmed": func(sd *fakeSystemd) { sd.stuck = true },
	} {
		unit := "ios-linux-app-h85-I-s6"
		f, sd, dir := freezerFor(t, unit, func() bool { return true })
		f.Watch("d1", unit)
		<-watchDone(t, f)
		if held, _ := readFreeze(dir); held != "1" {
			t.Fatalf("%s: not frozen first (cgroup.freeze %q)", name, held)
		}
		breakThaw(sd)
		if err := f.Release(t.Context(), "d1", unit); err == nil {
			t.Fatalf("%s: Release said the frozen standby runs again (calls %v)", name, sd.calls)
		}
	}
}

// SEC-3471 F1: a Release that comes while systemctl is freezing does not cut the call off. The reviewer's model: a systemctl
// whose client is killed still has its freeze applied by systemd 50 ms later, after the cgroup read "0". Here a cut-off call
// does exactly that; the freezer never cuts one off, and the unit runs after the Release.
func TestAReleaseDuringASystemctlFreezeLeavesItRunning(t *testing.T) {
	unit := "ios-linux-app-h85-I-s7"
	f, sd, dir := freezerFor(t, unit, func() bool { return true })
	var mu sync.Mutex
	state := systemdRunning
	set := func(value, st string) {
		mu.Lock()
		defer mu.Unlock()
		state = st
		_ = os.WriteFile(filepath.Join(dir, "cgroup.freeze"), []byte(value), 0o600)
	}
	f.pauser.Fork.freezerState = func(string) string { mu.Lock(); defer mu.Unlock(); return state }
	inFreeze := make(chan struct{}, 1)
	var late sync.WaitGroup
	f.pauser.systemctl = func(ctx context.Context, verb, name string) error {
		mu.Lock()
		sd.calls = append(sd.calls, verb+" "+name)
		mu.Unlock()
		if verb == "thaw" {
			set("0", systemdRunning)
			return nil
		}
		inFreeze <- struct{}{}
		select {
		case <-ctx.Done(): // the client is killed; systemd applies the freeze anyway, a little later
			late.Add(1)
			go func() { defer late.Done(); time.Sleep(50 * time.Millisecond); set("1", systemdFrozen) }()
			return ctx.Err()
		case <-time.After(100 * time.Millisecond):
			set("1", systemdFrozen)
			return nil
		}
	}
	f.Watch("d1", unit)
	<-inFreeze
	if err := f.Release(t.Context(), "d1", unit); err != nil {
		t.Fatal(err)
	}
	late.Wait()
	if held, _ := readFreeze(dir); held != "0" {
		mu.Lock()
		defer mu.Unlock()
		t.Fatalf("a Release during the freeze left it frozen (cgroup.freeze %q, calls %v)", held, sd.calls)
	}
}

// SEC-3471 F1: after a freeze was asked for, systemd's FreezerState decides a thaw even when cgroup.freeze still reads 0;
// with no freeze asked for, cgroup.freeze alone does (no systemctl on a take of a standby never frozen).
func TestAThawAfterAFreezeAsksSystemd(t *testing.T) {
	unit := "ios-linux-app-h85-I-s8"
	f, sd, _ := freezerFor(t, unit, func() bool { return true })
	sd.state = systemdFreezing
	if err := f.thaw(t.Context(), unit, false); err != nil || len(sd.calls) != 0 {
		t.Fatalf("no freeze asked for: err %v, calls %v", err, sd.calls)
	}
	if err := f.thaw(t.Context(), unit, true); err != nil || strings.Join(sd.calls, ",") != "thaw "+unit+".service" {
		t.Fatalf("after a freeze: err %v, calls %v", err, sd.calls)
	}
}

// A claim that lands while the standby is being frozen (the record is no longer free right after the freeze) has it thawed by the
// watch itself, whatever the order of its Release.
func TestAClaimDuringTheFreezeThawsIt(t *testing.T) {
	unit := "ios-linux-app-h85-I-s4"
	var reads atomic.Int32
	f, sd, dir := freezerFor(t, unit, func() bool { return reads.Add(1) == 1 }) // free before the freeze, claimed after it
	f.Watch("d1", unit)
	for end := time.Now().Add(2 * time.Second); reads.Load() < 2 && time.Now().Before(end); time.Sleep(2 * time.Millisecond) {
	}
	if err := f.Release(t.Context(), "d1", unit); err != nil {
		t.Fatal(err)
	}
	if held, _ := readFreeze(dir); held != "0" {
		t.Fatalf("a claim during the freeze left it frozen (cgroup.freeze %q, calls %v)", held, sd.calls)
	}
	assertFreezeThenThaws(t, sd.calls, unit)
}

// SEC-3471 F4: a Release whose caller has gone (its ctx cancelled: a claimer's Ctrl-C after its write) still thaws the unit;
// a systemctl given a cancelled ctx would fail at once.
func TestAReleaseOnACancelledContextStillThaws(t *testing.T) {
	unit := "ios-linux-app-h85-I-s9"
	f, sd, dir := freezerFor(t, unit, func() bool { return true })
	f.Watch("d1", unit)
	<-watchDone(t, f)
	fake := f.pauser.systemctl
	f.pauser.systemctl = func(ctx context.Context, verb, name string) error {
		if err := ctx.Err(); err != nil {
			return fmt.Errorf("systemctl %s: %w", verb, err)
		}
		return fake(ctx, verb, name)
	}
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if err := f.Release(ctx, "d1", unit); err != nil {
		t.Fatalf("Release on a cancelled ctx: %v (calls %v)", err, sd.calls)
	}
	if held, _ := readFreeze(dir); held != "0" {
		t.Fatalf("a Release on a cancelled ctx left it frozen (cgroup.freeze %q)", held)
	}
}

// SEC-3471-delta D2 (its probe P1t): a freeze call that runs out of pauseWait still lands in systemd later, and until then
// systemd may say running, freezing or nothing at all. A Release in that gap sends the thaw anyway; systemd orders it after the
// freeze, as does the refused freeze's own undo: the claimed unit ends up running (or the Release says it failed), never frozen
// under an ok.
func TestAFreezeThatRanOutOfTimeIsThawedWhateverSystemdSays(t *testing.T) {
	for _, gap := range []string{systemdRunning, systemdFreezing, systemdUnknown} {
		t.Run(gap, func(t *testing.T) {
			unit := "ios-linux-app-h85-I-t" + gap
			f, sd, dir := freezerFor(t, unit, func() bool { return true })
			var mu sync.Mutex
			var late sync.WaitGroup
			state, pending := systemdRunning, false
			apply := func(value, st string) { // with mu held
				state = st
				if err := os.WriteFile(filepath.Join(dir, "cgroup.freeze"), []byte(value), 0o600); err != nil {
					t.Error(err)
				}
			}
			f.pauser.Fork.freezerState = func(string) string { mu.Lock(); defer mu.Unlock(); return state }
			f.pauser.systemctl = func(_ context.Context, verb, _ string) error {
				mu.Lock()
				defer mu.Unlock()
				sd.calls = append(sd.calls, verb)
				if verb == "thaw" { // after the freeze systemd still holds: that freeze is undone
					pending = false
					apply("0", systemdRunning)
					return nil
				}
				state, pending = gap, true
				late.Add(1)
				go func() {
					defer late.Done()
					time.Sleep(50 * time.Millisecond)
					mu.Lock()
					defer mu.Unlock()
					if pending {
						apply("1", systemdFrozen)
					}
				}()
				return errors.New("systemctl --user freeze: timed out")
			}
			f.Watch("d1", unit)
			<-watchDone(t, f)
			err := f.Release(t.Context(), "d1", unit)
			late.Wait()
			held, _ := readFreeze(dir)
			mu.Lock()
			defer mu.Unlock()
			if err == nil && held != "0" {
				t.Fatalf("Release answered ok and the late freeze then held the unit: cgroup.freeze %q, calls %v", held, sd.calls)
			}
			if len(sd.calls) < 2 || sd.calls[0] != "freeze" || sd.calls[1] != "thaw" { // the refused freeze undoes itself at once
				t.Fatalf("calls %v, want the freeze then its thaw", sd.calls)
			}
		})
	}
}

// SEC-3471-delta D3 (its probes P3 and P3b): the thaw fails and systemd cannot say the unit's state either (both time out on a
// busy user manager), while the kernel does not report it frozen (no cgroup.events, or one still reading frozen 0 mid-freeze).
// The unit is still held by cgroup.freeze 1: the Release must say it failed.
func TestAThawThatFailsWhileSystemdCannotAnswerIsAFailure(t *testing.T) {
	for _, events := range []string{"", "populated 1\nfrozen 0\n"} {
		unit := "ios-linux-app-h85-I-p3"
		f, sd, dir := freezerFor(t, unit, func() bool { return true })
		f.Watch("d1", unit)
		<-watchDone(t, f)
		silenceKernel(t, dir, events)
		sd.fails = errors.New("systemctl --user thaw: timed out")
		sd.state = systemdUnknown
		err := f.Release(t.Context(), "d1", unit)
		if held, _ := readFreeze(dir); err == nil {
			t.Fatalf("events %q: Release answered ok over cgroup.freeze %q, calls %v", events, held, sd.calls)
		}
	}
}

// SEC-3471-delta D4: a thaw answered ok that changed nothing, with systemd unable to say the state afterwards: the kernel's
// cgroup.freeze still asks for the freeze, so the thaw is not confirmed, whatever cgroup.events says.
func TestAThawSystemdCannotConfirmNeedsTheCgroupThawed(t *testing.T) {
	for _, events := range []string{"", "populated 1\nfrozen 0\n"} {
		unit := "ios-linux-app-h85-I-d4"
		f, sd, dir := freezerFor(t, unit, func() bool { return true })
		f.Watch("d1", unit)
		<-watchDone(t, f)
		silenceKernel(t, dir, events)
		sd.stuck = true
		sd.state = systemdUnknown
		err := f.Release(t.Context(), "d1", unit)
		if held, _ := readFreeze(dir); err == nil || held != "1" {
			t.Fatalf("events %q: Release err %v over cgroup.freeze %q, calls %v", events, err, held, sd.calls)
		}
	}
}

// SEC-3529 E1: systemd cannot say after a thaw, and cgroup.freeze reads 0 but cgroup.events still says frozen (a frozen parent
// cgroup holds it, or the kernel is mid-transition): the unit is not running, so the thaw is not confirmed.
func TestAThawSystemdCannotConfirmNeedsTheKernelThawedToo(t *testing.T) {
	unit := "ios-linux-app-h85-I-e1"
	f, sd, dir := freezerFor(t, unit, func() bool { return true })
	f.Watch("d1", unit)
	<-watchDone(t, f)
	silenceKernel(t, dir, "populated 1\nfrozen 1\n") // the kernel keeps reporting it frozen after the thaw's write
	sd.state = systemdUnknown
	f.pauser.systemctl = func(_ context.Context, verb, _ string) error { // the thaw writes cgroup.freeze 0; systemd stays silent
		sd.calls = append(sd.calls, verb)
		return os.WriteFile(filepath.Join(dir, "cgroup.freeze"), []byte("0"), 0o600)
	}
	err := f.Release(t.Context(), "d1", unit)
	if held, _ := readFreeze(dir); err == nil || held != "0" {
		t.Fatalf("Release err %v over cgroup.freeze %q with cgroup.events frozen 1, calls %v", err, held, sd.calls)
	}
}

// After a core restart the new core has no watch of a standby whose record went free under the earlier core. That
// core may have sent a freeze systemd had not applied yet (cgroup.freeze still 0), so the Release sends the thaw whatever the
// cgroup reads; one the freeze already holds is thawed too.
func TestAStandbyAnEarlierCoreWatchedIsThawedAtItsRelease(t *testing.T) {
	for _, held := range []string{"0", "1"} {
		unit := "ios-linux-app-h85-I-r" + held
		f, sd, dir := freezerFor(t, unit, func() bool { return true }) // a new core: no Watch
		if err := os.WriteFile(filepath.Join(dir, "cgroup.freeze"), []byte(held), 0o600); err != nil {
			t.Fatal(err)
		}
		if held == "1" {
			sd.state = systemdFrozen
		}
		if err := f.Release(t.Context(), "d1", unit); err != nil {
			t.Fatalf("cgroup.freeze %s: %v", held, err)
		}
		if now, _ := readFreeze(dir); now != "0" || len(sd.calls) != 1 || sd.calls[0] != "thaw "+unit+".service" {
			t.Fatalf("cgroup.freeze %s: now %q, systemctl calls %v, want one thaw", held, now, sd.calls)
		}
	}
}

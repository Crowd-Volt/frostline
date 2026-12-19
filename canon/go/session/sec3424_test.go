package session

import (
	"cmp"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"syscall"
	"testing"
	"time"
)

// failNth makes the nth open of sessa's record by core (and the stores it derives) fail with EMFILE, counting from now: 0 fails
// none. It answers the count of opens so far.
func failNth(core *Store, nth int) *int {
	opens := new(int)
	core.openFile = func(path string) (recordFile, error) {
		if filepath.Base(path) == "sessa.json" {
			*opens++
			if *opens == nth {
				return nil, &fs.PathError{Op: "open", Path: path, Err: syscall.EMFILE}
			}
		}
		return openRecord(path)
	}
	return opens
}

// claimOf is the record's claim of dev, nil for none.
func claimOf(r *Record) *Started {
	if r == nil {
		return nil
	}
	if i := slices.IndexFunc(r.Devices, func(d Started) bool { return d.Name == "dev" }); i >= 0 {
		return &r.Devices[i]
	}
	return nil
}

// setDev sets the run devices answers for dev.
func (r runs) setDev(run string, live bool) {
	r["dev"] = struct {
		run  string
		live bool
	}{run, live}
}

// heldFromRun0 is claimCore where sessa launched dev as run-0, which settled and ended: sessa holds dev from run-0 (--keep).
func heldFromRun0(t *testing.T) (core *Store, devices runs, failOpen *string) {
	t.Helper()
	core, devices, failOpen = claimCore(t)
	if err := core.ClaimStarted("sessa", &Started{Name: "dev", Ends: EndsSession}); err != nil {
		t.Fatal(err)
	}
	devices.setDev("run-0", true)
	if err := core.Launched("sessa", "dev", "run-0"); err != nil {
		t.Fatal(err)
	}
	devices.setDev("run-0", false)
	if got := core.Owners("dev"); !slices.Equal(got, []ID{"sessa"}) {
		t.Fatalf("sessa's kept claim of its ended run-0: Owners(dev) = %v", got)
	}
	return core, devices, failOpen
}

// SEC-3424 M-a: Update answers the error of a record it cannot read, never "no such session".
func TestAnUpdateThatCannotReadItsRecordSaysSo(t *testing.T) {
	core, _, failOpen := claimCore(t)
	*failOpen = "sessa.json"
	changed := false
	if r, err := core.Update("sessa", func(*Record) { changed = true }); !errors.Is(err, ErrUnreadable) || r != nil || changed {
		t.Errorf("Update of an unreadable record = %v, %v (changed %v), want ErrUnreadable and no change", r, err, changed)
	}
	*failOpen = ""
	if r, err := core.Update("nosuch", func(*Record) { changed = true }); err != nil || r != nil || changed {
		t.Errorf("Update of no record = %v, %v (changed %v), want nil, nil", r, err, changed)
	}
}

// SEC-3424 M-a: whichever open of sessa's record fails while sessa claims dev, the claim is either refused with nothing written
// and no launch under way, or answered with the claim written under the token it answers: never answered as made and unwritten.
func TestAClaimAnswersWhatItWroteWhicheverOpenOfItsRecordFails(t *testing.T) {
	probe, _, _ := claimCore(t)
	opens := failNth(probe, 0)
	if err := probe.ClaimStarted("sessa", &Started{Name: "dev", Ends: EndsSession}); err != nil {
		t.Fatal(err)
	}
	if *opens < 2 {
		t.Fatalf("a claim opens sessa.json %d times: the home read and the Update's read at least", *opens)
	}
	for nth := 1; nth <= *opens; nth++ {
		t.Run(fmt.Sprintf("open %d of %d", nth, *opens), func(t *testing.T) {
			core, _, _ := claimCore(t)
			failNth(core, nth)
			started := &Started{Name: "dev", Ends: EndsSession}
			err := core.ClaimStarted("sessa", started)
			core.openFile = nil
			claim := claimOf(core.Read("sessa"))
			if err != nil {
				if !errors.Is(err, ErrUnreadable) || claim != nil || started.Launch != "" || core.launching.has("sessa", "dev") {
					t.Errorf("a refused claim: %v, claim %+v, token %q, under way %v", err, claim, started.Launch, core.launching.has("sessa", "dev"))
				}
				return
			}
			if claim == nil || started.Launch == "" || claim.Launch != started.Launch || !core.launchingNow("sessa", "dev") {
				t.Errorf("a claim answered as made: claim %+v, token %q, under way %v", claim, started.Launch, core.launchingNow("sessa", "dev"))
			}
			if nth == *opens {
				t.Error("the Update's own read failed and the claim was answered as made")
			}
		})
	}
}

// SEC-3424 M-a: whichever open of sessa's record fails while sessa's launch of dev settles on run-1, the claim holds run-1: written
// to the record, or bound in the core's memory with the settle answered as not written. Another session never takes dev.
func TestASettleHoldsItsRunWhicheverOpenOfItsRecordFails(t *testing.T) {
	launched := func(t *testing.T) (*Store, runs) {
		t.Helper()
		core, devices, _ := claimCore(t)
		if err := core.ClaimStarted("sessa", &Started{Name: "dev", Ends: EndsSession}); err != nil {
			t.Fatal(err)
		}
		devices.setDev("run-1", true)
		return core, devices
	}
	probe, _ := launched(t)
	opens := failNth(probe, 0)
	if err := probe.Launched("sessa", "dev", "run-1"); err != nil {
		t.Fatal(err)
	}
	if *opens < 2 {
		t.Fatalf("a settle opens sessa.json %d times: the home read and the Update's read at least", *opens)
	}
	for nth := 1; nth <= *opens; nth++ {
		t.Run(fmt.Sprintf("open %d of %d", nth, *opens), func(t *testing.T) {
			core, _ := launched(t)
			failNth(core, nth)
			err := core.Launched("sessa", "dev", "run-1")
			core.openFile = nil
			claim := claimOf(core.Read("sessa"))
			switch {
			case err != nil && (!errors.Is(err, ErrUnreadable) || core.launching.bound("sessa", "dev") != "run-1"):
				t.Errorf("a settle not written: %v, bound %q", err, core.launching.bound("sessa", "dev"))
			case err == nil && (claim == nil || claim.Run != "run-1" || core.launching.has("sessa", "dev")):
				t.Errorf("a settle answered as written: claim %+v, launch kept %v", claim, core.launching.has("sessa", "dev"))
			}
			if got := core.Owners("dev"); !slices.Equal(got, []ID{"sessa"}) {
				t.Errorf("Owners(dev) on run-1 = %v, want sessa", got)
			}
			if err := core.ClaimStarted("sesst", &Started{Name: "dev", Ends: EndsSession}); !errors.Is(err, ErrOwned) {
				t.Errorf("sesst's claim of dev = %v, want ErrOwned", err)
			}
		})
	}
}

// SEC-3424 M-a, L-a: whichever open of sessa's record fails while sessa launches again a device it holds from run-0, the claim is
// either refused with its record and the core unchanged, or answered with the new launch's token written (Again) and under way.
func TestALaunchAgainAnswersWhatItWroteWhicheverOpenOfItsRecordFails(t *testing.T) {
	probe, _, _ := heldFromRun0(t)
	opens := failNth(probe, 0)
	if err := probe.ClaimStarted("sessa", &Started{Name: "dev", Ends: EndsSession}); err != nil {
		t.Fatal(err)
	}
	for nth := 1; nth <= *opens; nth++ {
		t.Run(fmt.Sprintf("open %d of %d", nth, *opens), func(t *testing.T) {
			core, _, _ := heldFromRun0(t)
			failNth(core, nth)
			started := &Started{Name: "dev", Ends: EndsSession}
			err := core.ClaimStarted("sessa", started)
			core.openFile = nil
			claim := claimOf(core.Read("sessa"))
			if claim == nil || claim.Run != "run-0" {
				t.Fatalf("the claim of run-0: %+v", claim)
			}
			if err != nil {
				if !errors.Is(err, ErrUnreadable) || claim.Again != "" || started.Launch != "" || core.launching.has("sessa", "dev") {
					t.Errorf("a refused launch again: %v, claim %+v, token %q", err, claim, started.Launch)
				}
				return
			}
			if len(started.Launch) != 32 || claim.Again != started.Launch || !core.launchingNow("sessa", "dev") {
				t.Errorf("a launch again answered: claim %+v, token %q, under way %v", claim, started.Launch, core.launchingNow("sessa", "dev"))
			}
		})
	}
}

// SEC-3424 M-b: sessa launches again dev, which it holds from its ended run-0; the new launch's run-1 cannot be written. The binding
// is newer than the record's run-0, so the claim holds run-1: dev stays sessa's, another session's claim is refused, and a person's
// write of its data while run-1 is live leaves the claim.
func TestALaunchAgainThatCannotSettleHoldsItsNewRun(t *testing.T) {
	core, devices, failOpen := heldFromRun0(t)
	started := &Started{Name: "dev", Ends: EndsSession}
	if err := core.ClaimStarted("sessa", started); err != nil {
		t.Fatal(err)
	}
	devices.setDev("run-1", true)
	*failOpen = "sessa.json"
	if err := core.Launched("sessa", "dev", "run-1"); !errors.Is(err, ErrUnreadable) {
		t.Fatalf("Launched(run-1) with sessa.json unreadable = %v", err)
	}
	*failOpen = ""
	if got := core.Owners("dev"); !slices.Equal(got, []ID{"sessa"}) {
		t.Errorf("Owners(dev) on run-1 = %v, want sessa", got)
	}
	if err := core.ClaimStarted("sesst", &Started{Name: "dev", Ends: EndsSession}); !errors.Is(err, ErrOwned) {
		t.Errorf("sesst's claim of dev = %v, want ErrOwned", err)
	}
	if err := core.Release("dev"); err != nil {
		t.Fatal(err)
	}
	if got := core.Owners("dev"); !slices.Equal(got, []ID{"sessa"}) {
		t.Errorf("after a release while run-1 is live, Owners(dev) = %v, want sessa", got)
	}
	// the session's next launch again writes the bound run first: the claim is run-1's on disk
	devices.setDev("run-1", false)
	next := &Started{Name: "dev", Ends: EndsSession}
	if err := core.ClaimStarted("sessa", next); err != nil {
		t.Fatal(err)
	}
	if claim := claimOf(core.Read("sessa")); claim == nil || claim.Run != "run-1" || claim.Again != next.Launch {
		t.Errorf("the next launch again: claim %+v, token %q", claim, next.Launch)
	}
}

// SEC-3424 L-a: the server's view (server.go) and a fork's or a relaunch's own view (fork.go, one per call) are views of the
// account's AccountBook: a claim the server's view bound in memory holds in the fork's view too.
func TestAFreshViewOfTheAccountBookSeesTheBinding(t *testing.T) {
	state := t.TempDir()
	t.Setenv("FROSTLINE_STATE", state)
	t.Setenv(ScopeEnv, "")
	book := func() *Store { // the account's book, as the core's main and a fork open it
		t.Helper()
		b := AccountBook()
		if b == nil {
			t.Fatal("no account book")
		}
		return b
	}
	if _, err := book().Start("sessa", StartOptions{Kind: KindMCP, Keep: true}); err != nil {
		t.Fatal(err)
	}
	devices := runs{}
	current := func(device string) (string, bool) { return devices[device].run, devices[device].live }
	server := book().WithCurrent(current)
	if err := server.ClaimStarted("sessa", &Started{Name: "dev", Ends: EndsSession}); err != nil {
		t.Fatal(err)
	}
	devices.setDev("run-1", true)
	failNth(server, 1)
	if err := server.Launched("sessa", "dev", "run-1"); !errors.Is(err, ErrUnreadable) {
		t.Fatalf("Launched(run-1) with sessa.json unreadable = %v", err)
	}
	server.openFile = nil
	fork := book().WithCurrent(current)
	if got := fork.Owners("dev"); !slices.Equal(got, []ID{"sessa"}) {
		t.Errorf("a fork's view: Owners(dev) = %v, want sessa", got)
	}
	if _, err := book().Start("sessb", StartOptions{Kind: KindMCP, Keep: true}); err != nil {
		t.Fatal(err)
	}
	if err := fork.ClaimStarted("sessb", &Started{Name: "dev", Ends: EndsSession}); !errors.Is(err, ErrOwned) {
		t.Errorf("sessb's claim of dev through a fork's view = %v, want ErrOwned", err)
	}
	if got := server.Owners("dev"); !slices.Equal(got, []ID{"sessa"}) {
		t.Errorf("the server's view after sessb's claim: Owners(dev) = %v, want sessa", got)
	}
}

// SEC-3424 L-a: a core that starts after one whose launch of dev could not settle (a claim no launch settled, or a launch again)
// settles it by its launch token; while it cannot write the records (reads work, writes fail), dev reads as unreadable, never
// free: no session's claim takes it and a release leaves it. Once a pass writes them, the claim holds the launch's run.
func TestACoreThatCannotWriteTheSettleKeepsTheDeviceUnreadable(t *testing.T) {
	for name, again := range map[string]bool{"a claim no launch settled": false, "a launch again": true} {
		t.Run(name, func(t *testing.T) {
			t.Cleanup(func() { endedUnsettled.Store(false) })
			var core *Store
			var devices runs
			var failOpen *string
			if again {
				core, devices, failOpen = heldFromRun0(t)
			} else {
				core, devices, failOpen = claimCore(t)
			}
			started := &Started{Name: "dev", Ends: EndsSession}
			if err := core.ClaimStarted("sessa", started); err != nil {
				t.Fatal(err)
			}
			devices.setDev("run-1", true)
			*failOpen = "sessa.json"
			if err := core.Launched("sessa", "dev", "run-1"); !errors.Is(err, ErrUnreadable) {
				t.Fatalf("Launched(run-1) with sessa.json unreadable = %v", err)
			}
			*failOpen = ""
			restarted := restartedCore(core)
			newest := func(device string) (NewestRun, bool) {
				if device == "dev" {
					return NewestRun{ID: "run-1", Launch: started.Launch, Before: true}, true
				}
				return NewestRun{}, false
			}
			settle := restartedCore(core).in(core.base) // the start's settle pass (AccountBook) in the new core, with none of the ended core's launches in its memory
			// sessa's record reads, and cannot be written: a folder where the write puts its new copy (write)
			blocked := filepath.Join(core.base, ".sessa."+strconv.Itoa(os.Getpid())+".tmp")
			if err := os.Mkdir(blocked, 0o700); err != nil {
				t.Fatal(err)
			}
			if _, _, _, err := settle.SettleUnbound("", false, newest); err == nil {
				t.Fatal("a settle pass that cannot write answered nil")
			}
			unread := []ID{unreadableID}
			if got := restarted.Owners("dev"); !slices.Equal(got, unread) {
				t.Errorf("while the settle cannot write, Owners(dev) = %v, want the unread owner", got)
			}
			if err := restarted.ClaimStarted("sesst", &Started{Name: "dev", Ends: EndsSession}); !errors.Is(err, ErrUnreadable) {
				t.Errorf("sesst's claim of dev = %v, want ErrUnreadable", err)
			}
			if err := restarted.Release("dev"); err != nil {
				t.Errorf("Release: %v", err)
			}
			if got := restarted.Owners("dev"); !slices.Equal(got, unread) {
				t.Errorf("after another's claim and a release, Owners(dev) = %v, want the unread owner", got)
			}
			if err := os.Remove(blocked); err != nil {
				t.Fatal(err)
			}
			// the records can be written again, and no pass has run since: still unsettled, so another's claim (whose prune
			// could now drop it) and a release leave the claim, and dev still reads as unreadable
			if err := restarted.ClaimStarted("sesst", &Started{Name: "dev", Ends: EndsSession}); !errors.Is(err, ErrUnreadable) {
				t.Errorf("sesst's claim of dev before the next pass = %v, want ErrUnreadable", err)
			}
			if err := restarted.Release("dev"); err != nil {
				t.Errorf("Release before the next pass: %v", err)
			}
			if claim := claimOf(core.Read("sessa")); claim == nil {
				t.Fatal("sessa's unsettled claim was dropped before the next pass")
			}
			if bound, _, _, err := settle.SettleUnbound("", false, newest); err != nil || bound != 1 {
				t.Fatalf("the pass that writes: %d bound, %v", bound, err)
			}
			if got := restarted.Owners("dev"); !slices.Equal(got, []ID{"sessa"}) {
				t.Errorf("after the settle, Owners(dev) = %v, want sessa", got)
			}
			if claim := claimOf(core.Read("sessa")); claim == nil || claim.Run != "run-1" || claim.Again != "" || claim.Launch != started.Launch {
				t.Errorf("the settled claim: %+v, token %q", claim, started.Launch)
			}
		})
	}
}

// SEC-3424: a store that could not open (AccountBook's nil) or a view of one changes nothing and says why: Update, Lock and
// SettleUnbound answer ErrUnreadable, never a nil dereference or a write outside the account's folder.
func TestAnUnopenedStoreRefusesEveryChange(t *testing.T) {
	t.Cleanup(func() { endedUnsettled.Store(false) })
	view := (*Store)(nil).WithCurrent(func(string) (string, bool) { return "", false })
	for name, s := range map[string]*Store{"nil": nil, "a view of nil": view, "no folder": {now: time.Now}} {
		if _, err := s.Update("sessa", func(*Record) {}); !errors.Is(err, ErrUnreadable) {
			t.Errorf("%s: Update = %v", name, err)
		}
		if _, err := s.Lock("sessa"); !errors.Is(err, ErrUnreadable) {
			t.Errorf("%s: Lock = %v", name, err)
		}
		if _, _, _, err := s.SettleUnbound("", true, func(string) (NewestRun, bool) { return NewestRun{}, false }); !errors.Is(err, ErrUnreadable) {
			t.Errorf("%s: SettleUnbound = %v", name, err)
		}
		if !endedUnsettled.Load() {
			t.Errorf("%s: a settle of every device that read nothing left the ended core's claims as settled", name)
		}
		endedUnsettled.Store(false)
		if _, _, _, err := s.SettleUnbound("dev", true, func(string) (NewestRun, bool) { return NewestRun{}, false }); !errors.Is(err, ErrUnreadable) || !unsettledNow("dev") {
			t.Errorf("%s: a settle of dev that read nothing = %v, unsettled %v", name, err, unsettledNow("dev"))
		}
		settledOn("dev", true)
	}
}

// SEC-3424 M-a: a record that home read and that is gone when the Update reads it again (the session ended meanwhile) is no
// claim made and no settle written: the claim is refused with no launch under way, and the settle says it was not written.
func TestARecordGoneBetweenItsReadsIsNoClaim(t *testing.T) {
	gone := func(core *Store) {
		reads := 0
		core.openFile = func(path string) (recordFile, error) {
			if filepath.Base(path) == "sessa.json" {
				if reads++; reads > 1 { // home's read finds it; every later one does not
					return nil, &fs.PathError{Op: "open", Path: path, Err: syscall.ENOENT}
				}
			}
			return openRecord(path)
		}
	}
	core, devices, _ := claimCore(t)
	gone(core)
	started := &Started{Name: "dev", Ends: EndsSession}
	if err := core.ClaimStarted("sessa", started); !errors.Is(err, ErrUnreadable) || started.Launch != "" || core.launching.has("sessa", "dev") {
		t.Errorf("a claim whose record went after home read it = %v, token %q, under way %v", err, started.Launch, core.launching.has("sessa", "dev"))
	}
	core.openFile = nil
	if err := core.ClaimStarted("sessa", started); err != nil {
		t.Fatal(err)
	}
	devices.setDev("run-1", true)
	gone(core)
	if err := core.Launched("sessa", "dev", "run-1"); !errors.Is(err, ErrUnreadable) {
		t.Errorf("a settle whose record went after home read it = %v, want ErrUnreadable", err)
	}
}

// SEC-3424 L-a: a launch again that an ended core could not settle is bound only to the run its token made: a person's run since
// clears the launch again, and the claim keeps its earlier run, which the person's run ends (holds); a device whose record is
// still the one this core started with waits, and a final pass clears it.
func TestALaunchAgainSettlesOnlyOnItsOwnRun(t *testing.T) {
	core, devices, failOpen := heldFromRun0(t)
	started := &Started{Name: "dev", Ends: EndsSession}
	if err := core.ClaimStarted("sessa", started); err != nil {
		t.Fatal(err)
	}
	devices.setDev("run-1", true)
	*failOpen = "sessa.json"
	if err := core.Launched("sessa", "dev", "run-1"); !errors.Is(err, ErrUnreadable) {
		t.Fatal(err)
	}
	*failOpen = ""
	restarted := restartedCore(core)
	t.Cleanup(func() { endedUnsettled.Store(false) })
	settle := restartedCore(core).in(core.base)    // the new core: none of the ended core's launches in its memory
	newest := NewestRun{ID: "run-0", Before: true} // the record this core started with: the launch may still write its own
	at := func(string) (NewestRun, bool) { return newest, true }
	if _, _, waiting, err := settle.SettleUnbound("", false, at); err != nil || !slices.Equal(waiting, []string{"dev"}) {
		t.Fatalf("a launch again whose run is not written yet: waiting %v, %v", waiting, err)
	}
	if claim := claimOf(core.Read("sessa")); claim == nil || claim.Again != started.Launch || claim.Run != "run-0" {
		t.Fatalf("the waiting launch again: %+v", claim)
	}
	newest = NewestRun{ID: "run-person"} // a person's up since, which carries no token of sessa's
	devices.setDev("run-person", true)
	if bound, dropped, _, err := settle.SettleUnbound("", false, at); err != nil || bound != 0 || dropped != 1 {
		t.Fatalf("a launch again whose device runs a person's run: %d bound, %d dropped, %v", bound, dropped, err)
	}
	if claim := claimOf(core.Read("sessa")); claim == nil || claim.Again != "" || claim.Run != "run-0" {
		t.Errorf("the launch again on a person's run: %+v, want run-0 kept and no launch again", claim)
	}
	if got := restarted.Owners("dev"); got != nil {
		t.Errorf("a person's run of dev: Owners = %v, want none", got)
	}
}

// SEC-3424 L-a: a launch again that settles leaves no launch again in the record: one that made run-1 is run-1's claim under its
// own token; one that made no run keeps run-0 (REVIEW-2008b L2). Neither is left for a later core's settle to bind.
func TestALaunchAgainThatSettlesLeavesNoLaunchAgain(t *testing.T) {
	for run, want := range map[string]string{"run-1": "run-1", "": "run-0"} {
		core, devices, _ := heldFromRun0(t)
		started := &Started{Name: "dev", Ends: EndsSession}
		if err := core.ClaimStarted("sessa", started); err != nil {
			t.Fatal(err)
		}
		devices.setDev(cmp.Or(run, "run-0"), run != "")
		if err := core.Launched("sessa", "dev", run); err != nil {
			t.Fatal(err)
		}
		claim := claimOf(core.Read("sessa"))
		if claim == nil || claim.Run != want || claim.Again != "" || (run != "" && claim.Launch != started.Launch) || core.launching.has("sessa", "dev") {
			t.Errorf("a launch again that made %q: claim %+v, token %q", run, claim, started.Launch)
		}
	}
}

// SEC-3424-delta F1: a session's launch again of a device it holds from run-0 holds the device's live new run while it is under way
// in this core, before Launched names it: dev stays sessa's, another session's claim is ErrOwned and drops nothing, and Launched
// then writes run-1. A launch again that ends with no run of its own no longer holds a live run that is not its.
func TestALaunchAgainUnderWayHoldsItsNewRun(t *testing.T) {
	for made, want := range map[string][]ID{"run-1": {"sessa"}, "": nil} {
		core, devices, _ := heldFromRun0(t)
		started := &Started{Name: "dev", Ends: EndsSession}
		if err := core.ClaimStarted("sessa", started); err != nil {
			t.Fatal(err)
		}
		devices.setDev("run-1", true)
		if got := core.Owners("dev"); !slices.Equal(got, []ID{"sessa"}) {
			t.Errorf("while the launch again boots run-1, Owners(dev) = %v, want sessa", got)
		}
		if !core.ForeignTo("sesst")("dev") {
			t.Error("dev is not foreign to sesst while sessa's launch again is under way")
		}
		if err := core.ClaimStarted("sesst", &Started{Name: "dev", Ends: EndsSession}); !errors.Is(err, ErrOwned) {
			t.Errorf("sesst's claim of dev during the launch again = %v, want ErrOwned", err)
		}
		if claim := claimOf(core.Read("sessa")); claim == nil || claim.Again != started.Launch {
			t.Fatalf("sessa's claim after sesst's: %+v", claim)
		}
		if err := core.Launched("sessa", "dev", made); err != nil {
			t.Fatal(err)
		}
		if got := core.Owners("dev"); !slices.Equal(got, want) {
			t.Errorf("after Launched(%q) on live run-1, Owners(dev) = %v, want %v", made, got, want)
		}
	}
}

// SEC-3424-delta F2: after a start pass that read and wrote every record, the watcher's pass of one device whose record the ended
// core's launch wrote late cannot write the claim: the device reads as unreadable, never free, and another session cannot claim
// it, until a pass of that device writes it.
func TestAWatcherPassThatCannotWriteKeepsTheDeviceUnreadable(t *testing.T) {
	t.Cleanup(func() {
		endedUnsettled.Store(false)
		settledOn("dev", true)
	})
	core, devices, _ := claimCore(t)
	started := &Started{Name: "dev", Ends: EndsSession}
	if err := core.ClaimStarted("sessa", started); err != nil {
		t.Fatal(err)
	}
	restarted := restartedCore(core)
	settle := restartedCore(core).in(core.base) // the new core: none of the ended core's launches in its memory
	none := func(string) (NewestRun, bool) { return NewestRun{}, false }
	if _, _, waiting, err := settle.SettleUnbound("", false, none); err != nil || !slices.Equal(waiting, []string{"dev"}) || endedUnsettled.Load() {
		t.Fatalf("the start pass: waiting %v, %v", waiting, err)
	}
	devices.setDev("run-1", true) // the ended core's launch writes its record now
	newest := func(string) (NewestRun, bool) { return NewestRun{ID: "run-1", Launch: started.Launch}, true }
	blocked := filepath.Join(core.base, ".sessa."+strconv.Itoa(os.Getpid())+".tmp")
	if err := os.Mkdir(blocked, 0o700); err != nil {
		t.Fatal(err)
	}
	if _, _, _, err := settle.SettleUnbound("dev", false, newest); err == nil {
		t.Fatal("the watcher's pass that cannot write answered nil")
	}
	if got := restarted.Owners("dev"); !slices.Equal(got, []ID{unreadableID}) {
		t.Errorf("after the watcher's failed write, Owners(dev) on live run-1 = %v, want the unread owner", got)
	}
	if err := restarted.ClaimStarted("sesst", &Started{Name: "dev", Ends: EndsSession}); !errors.Is(err, ErrUnreadable) {
		t.Errorf("sesst's claim of dev = %v, want ErrUnreadable", err)
	}
	if err := os.Remove(blocked); err != nil {
		t.Fatal(err)
	}
	if got := restarted.Owners("dev"); !slices.Equal(got, []ID{unreadableID}) {
		t.Errorf("writable again before the next pass, Owners(dev) = %v, want the unread owner", got)
	}
	if bound, _, _, err := settle.SettleUnbound("dev", false, newest); err != nil || bound != 1 {
		t.Fatalf("the watcher's next pass: %d bound, %v", bound, err)
	}
	if got := restarted.Owners("dev"); !slices.Equal(got, []ID{"sessa"}) {
		t.Errorf("after the pass that writes, Owners(dev) = %v, want sessa", got)
	}
}

// SEC-3424-delta F3 (S2): while a launch of dev by sessa is under way, only that launch's own token joins it (a fork's own up):
// another token, or none, is a second launch, refused.
func TestOnlyTheLaunchsOwnTokenJoinsIt(t *testing.T) {
	core, _, _ := claimCore(t)
	started := &Started{Name: "dev", Ends: EndsSession}
	if err := core.ClaimStarted("sessa", started); err != nil {
		t.Fatal(err)
	}
	for _, token := range []string{"", "0123456789abcdef0123456789abcdef"} {
		if err := core.ClaimStarted("sessa", &Started{Name: "dev", Ends: EndsSession, Launch: token}); !errors.Is(err, ErrLaunching) {
			t.Errorf("a claim with token %q while the launch is under way = %v, want ErrLaunching", token, err)
		}
	}
	joined := &Started{Name: "dev", Ends: EndsSession, Launch: started.Launch}
	if err := core.ClaimStarted("sessa", joined); err != nil || joined.Launch != started.Launch {
		t.Errorf("the launch's own token: %v, token %q", err, joined.Launch)
	}
}

// SEC-3424-delta F3 (S4): a person's write of dev's data while sessa's launch again of it is under way (its new run not written
// yet, run-0 ended) leaves the claim: the launch is under way.
func TestAReleaseDuringALaunchAgainKeepsTheClaim(t *testing.T) {
	core, _, _ := heldFromRun0(t)
	started := &Started{Name: "dev", Ends: EndsSession}
	if err := core.ClaimStarted("sessa", started); err != nil {
		t.Fatal(err)
	}
	if err := core.Release("dev"); err != nil {
		t.Fatal(err)
	}
	if claim := claimOf(core.Read("sessa")); claim == nil || claim.Again != started.Launch || claim.Run != "run-0" {
		t.Errorf("after a release during the launch again, the claim is %+v", claim)
	}
}

// SEC-3424-delta F3 (S9): a settle pass of every device that cannot list the scopes folder says so and leaves the ended core's
// claims unsettled, though the base folder reads.
func TestASettlePassThatCannotListTheScopesIsUnsettled(t *testing.T) {
	t.Cleanup(func() { endedUnsettled.Store(false) })
	core, _, _ := claimCore(t)
	settle := restartedCore(core).in(core.base) // the new core: none of the ended core's launches in its memory
	settle.readDir = func(dir string) ([]os.DirEntry, error) {
		if filepath.Base(dir) == "scopes" {
			return nil, &fs.PathError{Op: "open", Path: dir, Err: syscall.EMFILE}
		}
		return os.ReadDir(dir)
	}
	none := func(string) (NewestRun, bool) { return NewestRun{}, false }
	if _, _, _, err := settle.SettleUnbound("", false, none); !errors.Is(err, ErrUnreadable) || !endedUnsettled.Load() {
		t.Errorf("a pass that cannot list the scopes = %v, unsettled %v", err, endedUnsettled.Load())
	}
}

// SEC-3424-delta F3 (S6): a launch again whose device's record stays the one this core started with (the ended core's launch never
// wrote its own) is cleared by the final pass: the claim keeps run-0 and is not left as a launch again for a later pass.
func TestAFinalPassClearsALaunchAgainThatMadeNoRecord(t *testing.T) {
	core, _, _ := heldFromRun0(t)
	if err := core.ClaimStarted("sessa", &Started{Name: "dev", Ends: EndsSession}); err != nil {
		t.Fatal(err)
	}
	settle := restartedCore(core).in(core.base) // the new core: none of the ended core's launches in its memory
	asStarted := func(string) (NewestRun, bool) { return NewestRun{ID: "run-0", Before: true}, true }
	if _, dropped, waiting, err := settle.SettleUnbound("dev", true, asStarted); err != nil || dropped != 1 || len(waiting) != 0 {
		t.Fatalf("the final pass: %d dropped, waiting %v, %v", dropped, waiting, err)
	}
	if claim := claimOf(core.Read("sessa")); claim == nil || claim.Again != "" || claim.Run != "run-0" {
		t.Errorf("after the final pass the claim is %+v, want run-0 and no launch again", claim)
	}
}

// SEC-3424-delta F3 (S15): whichever open of sessa's record finds it gone (ENOENT) while sessa launches again a device it holds,
// the claim is refused or written, never a nil record read as a claim.
func TestALaunchAgainWhoseRecordGoesBetweenReadsIsRefused(t *testing.T) {
	probe, _, _ := heldFromRun0(t)
	opens := failNth(probe, 0)
	if err := probe.ClaimStarted("sessa", &Started{Name: "dev", Ends: EndsSession}); err != nil {
		t.Fatal(err)
	}
	for nth := 1; nth <= *opens; nth++ {
		t.Run(fmt.Sprintf("open %d of %d", nth, *opens), func(t *testing.T) {
			core, _, _ := heldFromRun0(t)
			seen := 0
			core.openFile = func(path string) (recordFile, error) {
				if filepath.Base(path) == "sessa.json" {
					if seen++; seen == nth {
						return nil, &fs.PathError{Op: "open", Path: path, Err: syscall.ENOENT}
					}
				}
				return openRecord(path)
			}
			started := &Started{Name: "dev", Ends: EndsSession}
			err := core.ClaimStarted("sessa", started)
			core.openFile = nil
			claim := claimOf(core.Read("sessa"))
			if err != nil {
				if !errors.Is(err, ErrUnreadable) || core.launching.has("sessa", "dev") || (claim != nil && claim.Again != "") {
					t.Errorf("a refused launch again: %v, claim %+v", err, claim)
				}
				return
			}
			// an answered token is written in sessa's record, as the launch again or as a new claim's launch, so the
			// launch it starts can join it
			if r := core.Read("sessa"); started.Launch != "" && (r == nil || !slices.ContainsFunc(r.Devices, func(d Started) bool {
				return d.Name == "dev" && (d.Again == started.Launch || d.Launch == started.Launch)
			})) {
				t.Errorf("a launch again answered token %q, record %+v", started.Launch, r)
			}
		})
	}
}

// SEC-3424-delta S3: while an ended core's claim is unsettled, the session that made it still holds the device for its own
// calls (Holding, AllStarted read holds, not ownersIn): a new core that has none of its launches does not drop it.
func TestAnUnsettledClaimIsStillItsSessionsOwn(t *testing.T) {
	t.Cleanup(func() { endedUnsettled.Store(false) })
	core, devices, _ := claimCore(t)
	if err := core.ClaimStarted("sessa", &Started{Name: "dev", Ends: EndsSession}); err != nil { // the ended core's launch
		t.Fatal(err)
	}
	devices.setDev("run-1", true)
	restarted := restartedCore(core)
	endedUnsettled.Store(true) // a start pass that could not settle it
	if role, ends := restarted.Holding("sessa", "dev"); role != "started" || ends != EndsSession {
		t.Errorf("sessa's unsettled claim: Holding = %q %q, want started session", role, ends)
	}
	if got := restarted.AllStarted()["sessa"]; !slices.ContainsFunc(got, func(d Started) bool { return d.Name == "dev" }) {
		t.Errorf("AllStarted lists %v for sessa, want its unsettled dev", got)
	}
}

// SEC-3424-delta2 F-A (the reviewer's P3), as F-D left it: while the start's pass leaves a device waiting for the ended core's
// launch again, the device is unreadable, to its own session's next launch too (refused, nothing under way), so the start's final
// pass never clears the token of a launch this core has under way. Once that pass settles the device, the session's launch again
// holds its new run until Launched names it, and no other session takes it meanwhile.
func TestAFinalPassDuringALaunchAgainUnderWayKeepsTheHold(t *testing.T) {
	t.Cleanup(func() { endedUnsettled.Store(false); settledOn("dev", true) })
	core, devices, _ := heldFromRun0(t)
	if err := core.ClaimStarted("sessa", &Started{Name: "dev", Ends: EndsSession}); err != nil { // the ended core's launch again
		t.Fatal(err)
	}
	restarted := restartedCore(core)
	asStarted := func(string) (NewestRun, bool) { return NewestRun{ID: "run-0", Before: true}, true }
	if _, _, waiting, err := restarted.SettleUnbound("", false, asStarted); err != nil || !slices.Equal(waiting, []string{"dev"}) {
		t.Fatalf("the start pass: waiting %v, %v", waiting, err)
	}
	if err := restarted.ClaimStarted("sessa", &Started{Name: "dev", Ends: EndsSession}); !errors.Is(err, ErrUnreadable) || restarted.launchingNow("sessa", "dev") {
		t.Fatalf("sessa's launch again of dev while it waits = %v (under way %v), want ErrUnreadable and nothing under way", err, restarted.launchingNow("sessa", "dev"))
	}
	if _, _, _, err := restarted.SettleUnbound("dev", true, asStarted); err != nil { // the window ends: no record of the ended launch
		t.Fatal(err)
	}
	if err := restarted.ClaimStarted("sessa", &Started{Name: "dev", Ends: EndsSession}); err != nil { // sessa ups dev again now
		t.Fatal(err)
	}
	devices.setDev("run-1", true) // the new launch's run, before its Launched
	if got := restarted.Owners("dev"); !slices.Equal(got, []ID{"sessa"}) {
		t.Errorf("run-1 live before Launched: Owners(dev) = %v, want [sessa]", got)
	}
	if err := restarted.ClaimStarted("sesst", &Started{Name: "dev", Ends: EndsSession}); !errors.Is(err, ErrOwned) {
		t.Errorf("another session's claim meanwhile = %v, want ErrOwned", err)
	}
	if err := restarted.Launched("sessa", "dev", "run-1"); err != nil {
		t.Fatal(err)
	}
	if claim := claimOf(restarted.Read("sessa")); claim == nil || claim.Run != "run-1" {
		t.Errorf("after Launched(run-1) sessa's claim is %+v, want run-1", claim)
	}
}

// SEC-3424-delta2 F-B (the reviewer's P2): a launch again whose Launched never comes holds a live run it may not have made for
// launchWindow at most; past it the device is no longer the session's, and the session may launch it again.
func TestALaunchAgainThatNeverAnswersLapses(t *testing.T) {
	core, devices, _ := heldFromRun0(t)
	if err := core.ClaimStarted("sessa", &Started{Name: "dev", Ends: EndsSession}); err != nil {
		t.Fatal(err)
	}
	devices.setDev("run-p", true) // a person's up of the name; sessa's launch never answers
	base := time.Now()
	core.now = func() time.Time { return base.Add(launchWindow / 2) }
	if got := core.Owners("dev"); !slices.Equal(got, []ID{"sessa"}) {
		t.Errorf("within the launch window: Owners(dev) = %v, want [sessa]", got)
	}
	core.now = func() time.Time { return base.Add(launchWindow + time.Second) }
	if got := core.Owners("dev"); slices.Contains(got, "sessa") {
		t.Errorf("past the launch window: Owners(dev) = %v, want no sessa", got)
	}
	devices.setDev("run-0", true) // the run sessa holds the device from, still live: its next launch is a launch again
	if err := core.ClaimStarted("sessa", &Started{Name: "dev", Ends: EndsSession}); err != nil {
		t.Errorf("past the launch window sessa's next launch = %v: a launch that never answered still blocks it", err)
	}
}

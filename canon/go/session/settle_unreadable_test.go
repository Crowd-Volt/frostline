package session

import (
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"syscall"
	"testing"
)

// SEC-3418 L1, SEC-3424 L-a: a core that starts and cannot read every record (EMFILE on a folder) when it settles the claims an
// ended core's launches left keeps them, whatever their devices run, until a pass reads them all: a device the ended core launched
// for sessa reads as unreadable, never no session's, so no session (another's claim, a release) takes it meanwhile. The pass that
// reads them all binds the claim by its launch token and ends the hold.
func TestAnEndedCoresClaimHoldsUntilAPassReadsEveryRecord(t *testing.T) {
	t.Cleanup(func() { endedUnsettled.Store(false) })
	core, devices, _ := claimCore(t)
	started := &Started{Name: "dev", Ends: EndsSession}
	if err := core.ClaimStarted("sessa", started); err != nil { // the ended core's launch, which wrote run-1 with its token
		t.Fatal(err)
	}
	devices["dev"] = struct {
		run  string
		live bool
	}{"run-1", true}
	restarted := restartedCore(core) // a core started since: it has none of the ended core's launches
	if got := restarted.Owners("dev"); got != nil {
		t.Fatalf("before any settle the new core reads dev as %v: the test's ended claim already holds", got)
	}
	newest := func(device string) (NewestRun, bool) {
		if device == "dev" {
			return NewestRun{ID: "run-1", Launch: started.Launch, Before: true}, true
		}
		return NewestRun{}, false
	}
	settle := restartedCore(core).in(core.base) // the new core's settle pass (AccountBook), with the base folder failing
	settle.readDir = func(dir string) ([]os.DirEntry, error) {
		if filepath.Base(dir) == "sessions" {
			return nil, &fs.PathError{Op: "open", Path: dir, Err: syscall.EMFILE}
		}
		return os.ReadDir(dir)
	}
	if _, _, _, err := settle.SettleUnbound("", false, newest); !errors.Is(err, ErrUnreadable) {
		t.Fatalf("a settle pass that cannot list the base = %v, want ErrUnreadable", err)
	}
	unread := []ID{unreadableID}
	if got := restarted.Owners("dev"); !slices.Equal(got, unread) {
		t.Errorf("while the ended core's claims are unsettled, Owners(dev) = %v, want the unread owner", got)
	}
	if err := restarted.Release("dev"); err != nil { // the unsettled claim stays
		t.Fatalf("Release: %v", err)
	}
	if err := restarted.ClaimStarted("sesst", &Started{Name: "dev", Ends: EndsSession}); !errors.Is(err, ErrUnreadable) {
		t.Errorf("another session's claim of dev while it is unsettled = %v, want ErrUnreadable", err)
	}
	if got := restarted.Owners("dev"); !slices.Equal(got, unread) {
		t.Errorf("after a release and another's claim, Owners(dev) = %v, want the unread owner", got)
	}

	settle.readDir = nil
	bound, _, _, err := settle.SettleUnbound("", false, newest)
	if err != nil || bound != 1 {
		t.Fatalf("the pass that reads every record: %d bound, %v", bound, err)
	}
	if endedUnsettled.Load() {
		t.Error("the hold of unsettled claims stays after a pass that read every record")
	}
	if got := restarted.Owners("dev"); !slices.Equal(got, []ID{"sessa"}) {
		t.Errorf("after the settle, Owners(dev) = %v, want sessa (bound to run-1)", got)
	}
	devices["dev"] = struct {
		run  string
		live bool
	}{"run-2", true} // a person's up: the settled claim no longer holds
	if got := restarted.Owners("dev"); got != nil {
		t.Errorf("on a person's run, Owners(dev) = %v", got)
	}
}

// A prune (a claim's and Release's) that cannot read a record keeps its claims and says so.
func TestAPruneThatCannotReadKeepsTheClaims(t *testing.T) {
	core, devices, failOpen := claimCore(t)
	if err := core.ClaimStarted("sessa", &Started{Name: "dev", Ends: EndsSession}); err != nil {
		t.Fatal(err)
	}
	if err := core.Launched("sessa", "dev", "run-1"); err != nil {
		t.Fatal(err)
	}
	devices["dev"] = struct {
		run  string
		live bool
	}{"run-1", false}
	*failOpen = "sessa.json"
	if err := core.Release("dev"); !errors.Is(err, ErrUnreadable) {
		t.Errorf("Release with sessa.json unreadable = %v, want ErrUnreadable", err)
	}
	*failOpen = ""
	if record := core.Read("sessa"); record == nil || len(record.Devices) != 1 {
		t.Errorf("the claim went with a release that could not read it: %+v", record)
	}
}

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

// runs is a core's reading of its device records for a test: device → its run and whether it is live.
type runs map[string]struct {
	run  string
	live bool
}

// claimCore is an account where sessa (base) and sesst (a token's scope) are connected, and the core's view over it, whose device
// runs are runs and whose record opens fail while failOpen names the file.
func claimCore(t *testing.T) (core *Store, devices runs, failOpen *string) {
	t.Helper()
	unsettledCleared(t)
	state := t.TempDir()
	open := func(scope string) *Store {
		t.Helper()
		store, err := Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state, ScopeEnv: scope}[key] })
		if err != nil {
			t.Fatal(err)
		}
		return store
	}
	if _, err := open("").Start("sessa", StartOptions{Kind: KindMCP, Keep: true}); err != nil {
		t.Fatal(err)
	}
	if _, err := open("tok-a").Start("sesst", StartOptions{Kind: KindMCP, Keep: true}); err != nil {
		t.Fatal(err)
	}
	devices, failOpen = runs{}, new(string)
	core = open("").WithCurrent(func(device string) (string, bool) { return devices[device].run, devices[device].live })
	core.openFile = func(path string) (recordFile, error) {
		if *failOpen != "" && filepath.Base(path) == *failOpen {
			return nil, &fs.PathError{Op: "open", Path: path, Err: syscall.EMFILE}
		}
		return openRecord(path)
	}
	return core, devices, failOpen
}

// restartedCore is the view of a core started since core's ended: the same records and device runs, none of its launches.
func restartedCore(core *Store) *Store {
	fresh := *core
	fresh.launching = nil
	return fresh.WithCurrent(core.current)
}

// SEC-3418 M1: a claim whose session's own record cannot be read (EMFILE on it, or on the scopes folder of a token's session) is
// ErrUnreadable, never a success that wrote nothing: the launch stops there, and no device starts that no record names.
func TestAClaimWhoseOwnRecordCannotBeReadIsRefused(t *testing.T) {
	core, _, failOpen := claimCore(t)
	*failOpen = "sessa.json"
	if err := core.ClaimStarted("sessa", &Started{Name: "dev", Ends: EndsSession}); !errors.Is(err, ErrUnreadable) {
		t.Errorf("ClaimStarted(sessa, dev) with sessa.json unreadable = %v, want ErrUnreadable", err)
	}
	*failOpen = ""
	if got := core.Owners("dev"); got != nil {
		t.Errorf("Owners(dev) after the refused claim = %v", got)
	}
	if err := core.ClaimStarted("sessa", &Started{Name: "dev", Ends: EndsSession}); err != nil {
		t.Fatalf("ClaimStarted(sessa, dev) once the record reads = %v", err)
	}
	if got := core.Owners("dev"); !slices.Equal(got, []ID{"sessa"}) {
		t.Errorf("Owners(dev) after the claim = %v", got)
	}

	core.readDir = func(dir string) ([]os.DirEntry, error) {
		if filepath.Base(dir) == "scopes" {
			return nil, &fs.PathError{Op: "open", Path: dir, Err: syscall.EMFILE}
		}
		return os.ReadDir(dir)
	}
	if err := core.ClaimStarted("sesst", &Started{Name: "dev-t", Ends: EndsSession}); !errors.Is(err, ErrUnreadable) {
		t.Errorf("ClaimStarted(sesst, dev-t) with the scopes folder unreadable = %v, want ErrUnreadable", err)
	}
}

// SEC-3418 M2: a settle that cannot write the claim (EMFILE on the session's record) answers ErrUnreadable and the claim keeps
// holding, bound in the core's memory to the run its launch made: the live device stays sessa's, not ownerless. It holds as a
// settled claim of that run would: a person's run of the device ends it (REVIEW-2017 K1), a person's write of the ended run's
// data releases it, and a later settle that can write records the run.
func TestASettleThatCannotWriteKeepsTheClaim(t *testing.T) {
	core, devices, failOpen := claimCore(t)
	if err := core.ClaimStarted("sessa", &Started{Name: "dev", Ends: EndsSession}); err != nil {
		t.Fatal(err)
	}
	devices["dev"] = struct {
		run  string
		live bool
	}{"run-1", true}
	*failOpen = "sessa.json"
	if err := core.Launched("sessa", "dev", "run-1"); !errors.Is(err, ErrUnreadable) {
		t.Errorf("Launched with sessa.json unreadable = %v, want ErrUnreadable", err)
	}
	*failOpen = ""
	if got := core.Owners("dev"); !slices.Equal(got, []ID{"sessa"}) {
		t.Fatalf("Owners(dev) live on run-1 after a settle that could not write = %v, want sessa", got)
	}
	if role, _ := core.Holding("sessa", "dev"); role != "started" {
		t.Errorf("Holding(sessa, dev) = %q", role)
	}
	if record := core.Read("sessa"); record == nil || len(record.Devices) != 1 || record.Devices[0].Run != "" {
		t.Fatalf("sessa's record after the failed settle: %+v", record)
	}

	devices["dev"] = struct {
		run  string
		live bool
	}{"run-2", true} // a person's up of dev
	if got := core.Owners("dev"); got != nil {
		t.Errorf("Owners(dev) on a person's run-2 = %v: the bound claim is run-1's alone", got)
	}
	devices["dev"] = struct {
		run  string
		live bool
	}{"run-1", false} // run-1 ended: a --keep session's claim of it holds while its record lasts
	if got := core.Owners("dev"); !slices.Equal(got, []ID{"sessa"}) {
		t.Errorf("Owners(dev) with run-1 ended = %v, want sessa (kept)", got)
	}

	if err := core.Launched("sessa", "dev", "run-1"); err != nil {
		t.Fatalf("a settle that can write = %v", err)
	}
	if record := core.Read("sessa"); record == nil || len(record.Devices) != 1 || record.Devices[0].Run != "run-1" {
		t.Fatalf("sessa's record after the settle: %+v", record)
	}
	if run := core.launching.bound("sessa", "dev"); run != "" {
		t.Errorf("the core still binds sessa's dev to %q after the record took it", run)
	}
}

// A person's write of the device's saved data (Release) ends a claim bound in memory whose run ended, as it ends a written one.
func TestReleaseEndsAClaimBoundInMemory(t *testing.T) {
	core, devices, failOpen := claimCore(t)
	if err := core.ClaimStarted("sessa", &Started{Name: "dev", Ends: EndsSession}); err != nil {
		t.Fatal(err)
	}
	devices["dev"] = struct {
		run  string
		live bool
	}{"run-1", true}
	*failOpen = "sessa.json"
	if err := core.Launched("sessa", "dev", "run-1"); !errors.Is(err, ErrUnreadable) {
		t.Fatalf("Launched = %v", err)
	}
	*failOpen = ""
	if err := core.Release("dev"); err != nil {
		t.Fatal(err)
	}
	if got := core.Owners("dev"); !slices.Equal(got, []ID{"sessa"}) {
		t.Errorf("Owners(dev) after a release while run-1 is live = %v: a live run's claim stays", got)
	}
	devices["dev"] = struct {
		run  string
		live bool
	}{"run-1", false}
	if err := core.Release("dev"); err != nil {
		t.Fatal(err)
	}
	if got := core.Owners("dev"); got != nil {
		t.Errorf("Owners(dev) after a release of the ended run-1 = %v", got)
	}
}

// A failed launch (no run) whose claim cannot be written is not bound: it lapses as before (launch window, not live).
func TestAFailedLaunchThatCannotSettleIsNotBound(t *testing.T) {
	core, devices, failOpen := claimCore(t)
	if err := core.ClaimStarted("sessa", &Started{Name: "dev", Ends: EndsSession}); err != nil {
		t.Fatal(err)
	}
	*failOpen = "sessa.json"
	if err := core.Launched("sessa", "dev", ""); !errors.Is(err, ErrUnreadable) {
		t.Fatalf("Launched = %v", err)
	}
	*failOpen = ""
	if core.launching.has("sessa", "dev") {
		t.Error("a failed launch's claim is still under way in the core")
	}
	devices["dev"] = struct {
		run  string
		live bool
	}{"run-9", true} // a person's up
	if got := core.Owners("dev"); got != nil {
		t.Errorf("Owners(dev) on a person's run after sessa's failed launch = %v", got)
	}
}

package session

import (
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

// A device's owners are the session its a-ID names and every session whose record names it; a plain device of the account
// that no record names has none (the Code Mode custody check reads this, service/custody.go).
func TestOwners(t *testing.T) {
	dir := t.TempDir()
	store, err := Open(func(key string) string {
		if key == "FROSTLINE_STATE" {
			return dir
		}
		return ""
	})
	if err != nil {
		t.Fatal(err)
	}
	if owners := store.Owners("a-b"); !slices.Equal(owners, []ID{"b"}) {
		t.Fatalf("a-b before any record: %v", owners)
	}
	for _, id := range []ID{"b", "c"} {
		if _, err := store.Start(id, StartOptions{Kind: KindMCP, Keep: true}); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := store.Update("c", func(r *Record) { r.Device = "named" }); err != nil {
		t.Fatal(err)
	}
	if _, err := store.Start("d", StartOptions{Kind: KindMCP, Keep: true, Named: "chosen"}); err != nil {
		t.Fatal(err)
	}
	for device, want := range map[string][]ID{"a-b": {"b"}, "a-c": {"c"}, "named": {"c"}, "chosen": {"d"}, "a-d": {"d"}, "plain": nil, "a-": nil} {
		if got := store.Owners(device); !slices.Equal(got, want) {
			t.Errorf("Owners(%q) = %v, want %v", device, got, want)
		}
	}
	// a later connection that names no device clears the earlier one's
	if _, err := store.Start("d", StartOptions{Kind: KindMCP, Keep: true}); err != nil {
		t.Fatal(err)
	}
	if got := store.Owners("chosen"); got != nil {
		t.Errorf("Owners(chosen) after a connection that names none = %v", got)
	}
}

// The core reads the records a harness writes whatever XDG_STATE_HOME the harness set, and the records of a serve token's scope:
// both live under the account's Frostline state, which the core's unit names by FROSTLINE_STATE (REVIEW-2006 G7).
func TestTheCoreSeesTheRecordsAHarnessWrites(t *testing.T) {
	home := t.TempDir()
	env := func(pairs ...string) func(string) string {
		return func(key string) string {
			for i := 0; i+1 < len(pairs); i += 2 {
				if pairs[i] == key {
					return pairs[i+1]
				}
			}
			return ""
		}
	}
	harness, err := Open(env("HOME", home, "XDG_STATE_HOME", t.TempDir()))
	if err != nil {
		t.Fatal(err)
	}
	token, err := Open(env("HOME", home, "XDG_STATE_HOME", t.TempDir(), ScopeEnv, "tok-0123456789ab"))
	if err != nil {
		t.Fatal(err)
	}
	for store, id := range map[*Store]ID{harness: "sessw", token: "sesst"} {
		if _, serr := store.Start(id, StartOptions{Kind: KindMCP, Keep: true}); serr != nil {
			t.Fatal(serr)
		}
		if _, uerr := store.Update(id, func(r *Record) { r.Device = "dev-" + string(id) }); uerr != nil {
			t.Fatal(uerr)
		}
	}
	core, err := Open(env("FROSTLINE_STATE", filepath.Join(home, ".local", "state", "frostline")))
	if err != nil {
		t.Fatal(err)
	}
	for device, want := range map[string][]ID{"dev-sessw": {"sessw"}, "dev-sesst": {"sesst"}} {
		if got := core.Owners(device); !slices.Equal(got, want) {
			t.Errorf("the core's Owners(%q) = %v, want %v", device, got, want)
		}
	}
	if token.Read("sessw") != nil || harness.Read("sesst") != nil {
		t.Error("a token's scope and the account's sessions read each other's records by id")
	}
	if _, err := Open(env("HOME", home, ScopeEnv, "../up")); err == nil {
		t.Error("a scope that is not a name was accepted")
	}
}

// A session id is the account's once: a serve token's scope cannot start the id a session of the account (or of another scope)
// already has, and the account cannot start a scope's id, so a-ID has one owner (the serve-token scope collision).
func TestASessionIDIsTheAccountsOnceAcrossScopes(t *testing.T) {
	state := t.TempDir()
	open := func(scope string) *Store {
		t.Helper()
		store, err := Open(func(key string) string {
			return map[string]string{"FROSTLINE_STATE": state, ScopeEnv: scope}[key]
		})
		if err != nil {
			t.Fatal(err)
		}
		return store
	}
	account, tokA, tokB := open(""), open("tok-a"), open("tok-b")
	if _, err := account.Start("x", StartOptions{Kind: KindMCP, Keep: true}); err != nil {
		t.Fatal(err)
	}
	if _, err := tokA.Start("x", StartOptions{Kind: KindMCP}); err == nil {
		t.Error("a token's scope started the account's session x")
	}
	if _, err := tokA.Start("y", StartOptions{Kind: KindMCP, Keep: true}); err != nil {
		t.Fatal(err)
	}
	for name, store := range map[string]*Store{"the account": account, "another token": tokB} {
		if _, err := store.Start("y", StartOptions{Kind: KindMCP}); err == nil {
			t.Errorf("%s started token a's session y", name)
		}
	}
	if _, err := tokA.Start("y", StartOptions{Kind: KindMCP, Keep: true}); err != nil {
		t.Errorf("token a could not start its own session y again: %v", err)
	}
	if _, err := account.Start("x", StartOptions{Kind: KindMCP, Keep: true}); err != nil {
		t.Errorf("the account could not start its own session x again: %v", err)
	}
	if got := account.Owners("a-y"); len(got) != 1 || got[0] != "y" {
		t.Errorf("Owners(a-y) = %v", got)
	}
}

// An a-ID device is its named session's alone: a record of another session that names it co-owns nothing (REVIEW-2006b H4).
func TestARecordThatNamesAnotherSessionsAIDOwnsNothing(t *testing.T) {
	state := t.TempDir()
	store, err := Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state}[key] })
	if err != nil {
		t.Fatal(err)
	}
	if _, err := store.Start("sessa", StartOptions{Kind: KindMCP, Keep: true, Named: "a-sessb"}); err == nil {
		t.Fatal("sessa started naming sessb's a-ID") // REVIEW-2008 J2: naming a device another session owns is refused at start
	}
	if _, err := store.Start("sessa", StartOptions{Kind: KindMCP, Keep: true}); err != nil {
		t.Fatal(err)
	}
	if _, err := store.Update("sessa", func(r *Record) { r.Device, r.Named = "a-sessb", "a-sessb" }); err != nil {
		t.Fatal(err)
	}
	if got := store.Owners("a-sessb"); !slices.Equal(got, []ID{"sessb"}) {
		t.Errorf("Owners(a-sessb) = %v, want [sessb]", got)
	}
	if !store.ForeignTo("sessa")("a-sessb") {
		t.Error("sessa's record made it an owner of a-sessb")
	}
}

// REVIEW-2008 J2 as root ruled on REVIEW-2008b L1: naming a device is shared within a scope and exclusive across scopes. Several
// anonymous sessions of one person that name one device at once (the founder's agent threads on --device rowan-2) all start and
// all own it; a session of another scope is refused while any of them names it, and may name it once none does.
func TestNamingADeviceIsSharedWithinAScopeAndRefusedAcrossScopes(t *testing.T) {
	state := t.TempDir()
	open := func(scope string) *Store {
		store, err := Open(func(key string) string {
			return map[string]string{"FROSTLINE_STATE": state, ScopeEnv: scope}[key]
		})
		if err != nil {
			t.Fatal(err)
		}
		return store
	}
	base, token := open(""), open("tok-a")
	started := make(chan *Record, 3)
	failed := make(chan error, 3)
	for range 3 {
		go func() {
			record, err := base.StartAnonymous(StartOptions{Kind: KindMCP, Named: "shared1", PID: os.Getpid()})
			if err != nil {
				failed <- err
				return
			}
			started <- record
		}()
	}
	ids := make([]ID, 0, 3)
	for range 3 {
		select {
		case err := <-failed:
			t.Fatalf("an anonymous session of the base could not name shared1 beside the others: %v", err)
		case record := <-started:
			ids = append(ids, record.ID)
		}
	}
	if got := base.Owners("shared1"); len(got) != 3 || !slices.Contains(got, ids[0]) || !slices.Contains(got, ids[1]) || !slices.Contains(got, ids[2]) {
		t.Errorf("Owners(shared1) = %v, want the three sessions %v", got, ids)
	}
	if _, err := token.Start("tokx", StartOptions{Kind: KindMCP, Named: "shared1"}); err == nil || !strings.Contains(err.Error(), "another agent session's") {
		t.Errorf("a scope's session named the base's shared1: %v", err)
	}
	if _, err := token.StartAnonymous(StartOptions{Kind: KindMCP, Named: "shared1"}); err == nil {
		t.Error("an anonymous session of a scope named the base's shared1")
	}
	if _, found, _ := base.binding("tokx"); found {
		t.Error("a refused start bound its id") // REVIEW-2008b L5
	}
	if _, err := token.Start("toky", StartOptions{Kind: KindMCP, Named: "tokdev"}); err != nil {
		t.Fatal(err)
	}
	if _, err := base.Start("sessy", StartOptions{Kind: KindMCP, Named: "tokdev"}); err == nil {
		t.Error("a base session named the scope's tokdev")
	}
	if _, err := token.Start("tokz", StartOptions{Kind: KindMCP, Named: "tokdev"}); err != nil {
		t.Errorf("a second session of the scope could not name its scope's tokdev: %v", err)
	}
	if _, err := base.Start("sessd", StartOptions{Kind: KindMCP, Named: DeviceOf(ids[0])}); err == nil {
		t.Error("a session of the same scope named another session's a-ID device")
	}
	for _, id := range ids {
		base.End(id)
	}
	if _, err := token.Start("tokx", StartOptions{Kind: KindMCP, Named: "shared1"}); err != nil {
		t.Errorf("no session names shared1 any more, but the scope's start was refused: %v", err)
	}
	if _, err := base.Start("named-ownedd", StartOptions{Kind: KindMCP, Keep: true, Named: "ownedd"}); err != nil {
		t.Errorf("a session whose id looks like a lock name could not name a device: %v", err) // it must not wait on its own lock
	}
	if locks, _ := filepath.Glob(filepath.Join(state, "sessions", ".named-shared1*")); len(locks) != 0 {
		t.Errorf("a lock file per device name: %v", locks)
	}
	if _, err := base.Start("sessx", StartOptions{Kind: KindMCP, Keep: true, Named: "bad/name"}); err == nil {
		t.Error("a device name with a slash was taken")
	}
}

// REVIEW-2008 J3: an id a scope used stays that scope's after its session ends, so nobody else inherits what it left; the scope
// itself starts it again, and an anonymous session binds nothing.
func TestAnEndedSessionsIDStaysItsScopes(t *testing.T) {
	state := t.TempDir()
	open := func(scope string) *Store {
		store, err := Open(func(key string) string {
			return map[string]string{"FROSTLINE_STATE": state, ScopeEnv: scope}[key]
		})
		if err != nil {
			t.Fatal(err)
		}
		return store
	}
	base, token, other := open(""), open("tok-a"), open("tok-b")
	if _, err := token.Start("reuse8", StartOptions{Kind: KindMCP}); err != nil {
		t.Fatal(err)
	}
	if !token.End("reuse8") {
		t.Fatal("the record was not removed")
	}
	for name, store := range map[string]*Store{"base": base, "tok-b": other} {
		if _, err := store.Start("reuse8", StartOptions{Kind: KindMCP}); err == nil || !strings.Contains(err.Error(), "another scope's session") {
			t.Errorf("%s started the ended reuse8: %v", name, err)
		}
	}
	if _, err := token.Start("reuse8", StartOptions{Kind: KindMCP}); err != nil {
		t.Errorf("tok-a could not start its own reuse8 again: %v", err)
	}
	if _, err := base.Start("mine1", StartOptions{Kind: KindMCP}); err != nil {
		t.Fatal(err)
	}
	base.End("mine1")
	if _, err := token.Start("mine1", StartOptions{Kind: KindMCP}); err == nil {
		t.Error("a scope started the base's ended mine1")
	}
	// REVIEW-2008b L5: an anonymous id is bound too, and a refused start binds nothing, so the scope that tried a live
	// anonymous id of another cannot start it once its session ends.
	anon, err := base.StartAnonymous(StartOptions{Kind: KindMCP})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := other.Start(anon.ID, StartOptions{Kind: KindMCP}); err == nil {
		t.Fatal("tok-b started the base's live anonymous session")
	}
	if bound, found, _ := base.binding(anon.ID); !found || bound != "" {
		t.Errorf("the anonymous id is bound to %q (found %t), want the base's", bound, found)
	}
	base.End(anon.ID)
	if _, err := other.Start(anon.ID, StartOptions{Kind: KindMCP}); err == nil || !strings.Contains(err.Error(), "another scope's session") {
		t.Errorf("tok-b started the base's ended anonymous id: %v", err)
	}
	other.Unbind(anon.ID)
	if _, found, _ := base.binding(anon.ID); !found {
		t.Error("another scope unbound the base's id")
	}
	base.Unbind(anon.ID)
	if _, found, _ := base.binding(anon.ID); found {
		t.Error("the base could not free its anonymous id")
	}
	if temps, _ := filepath.Glob(filepath.Join(state, "sessions", "ids", ".bind-*")); len(temps) != 0 {
		t.Errorf("binding temporaries left: %v", temps)
	}
}

// A session owns the devices its runs start (DESIGN-multidev 4a.1): Claim records the device in its record, wherever its scope
// keeps it; Owners and Holding count it; another session's claim of it is refused, and so is a claim of a device another session
// owns already.
func TestASessionOwnsTheDevicesItsRunsStart(t *testing.T) {
	state := t.TempDir()
	open := func(scope string) *Store {
		t.Helper()
		store, err := Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state, ScopeEnv: scope}[key] })
		if err != nil {
			t.Fatal(err)
		}
		return store
	}
	account, token := open(""), open("tok-a")
	for store, id := range map[*Store]ID{account: "sessa", token: "sesst"} {
		if _, err := store.Start(id, StartOptions{Kind: KindMCP, Keep: true}); err != nil {
			t.Fatal(err)
		}
	}
	core := open("").WithCurrent(func(string) (string, bool) { return "", false }) // the core's view: no launch has answered yet
	if err := core.Claim("sessa", "b", false); err != nil {
		t.Fatal(err)
	}
	if err := core.Claim("sessa", "b", false); !errors.Is(err, ErrLaunching) { // one launch of a device by a session at once
		t.Errorf("a second claim of its own device while its launch is under way: %v, want ErrLaunching", err)
	}
	if err := core.Claim("sesst", "c", false); err != nil {
		t.Fatal(err)
	}
	if got := core.Owners("b"); !slices.Equal(got, []ID{"sessa"}) {
		t.Errorf("Owners(b) = %v", got)
	}
	if got := core.Owners("c"); !slices.Equal(got, []ID{"sesst"}) {
		t.Errorf("Owners(c) = %v: the claim must land in the token scope's record", got)
	}
	if err := core.Claim("sessa", "withdata", true); err != nil {
		t.Fatal(err)
	}
	if record := account.Read("sessa"); record == nil || !slices.ContainsFunc(record.Devices, func(d Started) bool { return d.Name == "withdata" && d.Found }) {
		t.Errorf("a claim of a device that held data did not say so: %+v", record) // REVIEW-2008c N1
	}
	if record := token.Read("sesst"); record == nil || len(record.Devices) != 1 || record.Devices[0].Name != "c" || record.Devices[0].Ends != EndsSession {
		t.Errorf("token record %+v", record)
	}
	for _, refused := range [][2]string{{"sesst", "b"}, {"sessa", "c"}, {"sessa", "a-sesst"}} {
		if err := core.Claim(ID(refused[0]), refused[1], false); !errors.Is(err, ErrOwned) {
			t.Errorf("Claim(%s, %s) = %v, want ErrOwned", refused[0], refused[1], err)
		}
	}
	if role, ends := core.Holding("sessa", "b"); role != "started" || ends != EndsSession {
		t.Errorf("Holding(sessa, b) = %q %q", role, ends)
	}
	if role, _ := core.Holding("sessa", "a-sessa"); role != "session" {
		t.Errorf("Holding(sessa, a-sessa) = %q", role)
	}
	if role, _ := core.Holding("sessa", "c"); role != "" {
		t.Errorf("Holding(sessa, c) = %q", role)
	}
	if role, _ := core.Holding("sessa", ""); role != "" || core.Owners("") != nil {
		t.Errorf("a row of no device is held: %q %v", role, core.Owners(""))
	}
	if err := core.Claim("nobody", "d", false); err != nil || core.Owners("d") != nil {
		t.Errorf("a session with no record claimed d: %v %v", err, core.Owners("d"))
	}
}

// REVIEW-2017 K1, K2: a started device's claim holds while its launch is under way and then while the run it made is live; a
// device that ended or runs another run is free again, Claim drops the claims that no longer hold, and a failed launch drops its
// own claim. K3: at most MaxStarted claims, and no record past what Read reads. K4: one lock file for every claim.
func TestAStartedDevicesClaimHoldsWhileItsRunIsLive(t *testing.T) {
	state := t.TempDir()
	plain, err := Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state}[key] })
	if err != nil {
		t.Fatal(err)
	}
	runs := map[string]string{} // device -> its newest run
	ended := map[string]bool{}  // device -> its newest run ended
	now := time.Unix(1_800_000_000, 0)
	plain.now = func() time.Time { return now }
	core := plain.WithCurrent(func(device string) (string, bool) { run, found := runs[device]; return run, found && !ended[device] })
	for _, id := range []ID{"sessa", "sessb"} {
		if _, err = plain.Start(id, StartOptions{Kind: KindMCP, Keep: true, PID: os.Getpid()}); err != nil { // connected
			t.Fatal(err)
		}
	}
	if err = core.Claim("sessa", "kx", false); err != nil {
		t.Fatal(err)
	}
	if got := core.Owners("kx"); !slices.Equal(got, []ID{"sessa"}) {
		t.Fatalf("a launch under way is not its session's: %v", got)
	}
	if err = core.Launched("sessa", "kx", "agent-1-kx"); err != nil {
		t.Fatal(err)
	}
	runs["kx"] = "agent-1-kx"
	if role, _ := core.Holding("sessa", "kx"); role != "started" || !errors.Is(core.Claim("sessb", "kx", false), ErrOwned) {
		t.Fatalf("the live run is not sessa's: %q", role)
	}
	ended["kx"] = true // REVIEW-2008b L2: sessa downed kx; its saved data stays sessa's until sessa's session ends
	if got := core.Owners("kx"); !slices.Equal(got, []ID{"sessa"}) || !errors.Is(core.Claim("sessb", "kx", false), ErrOwned) || !core.ForeignTo("sessb")("kx") {
		t.Errorf("another session reaches kx's data after sessa downed it: owners %v", got)
	}
	if err = core.Claim("sessa", "kx", false); err != nil { // sessa starts kx again: a launch that fails keeps its earlier run's claim
		t.Fatal(err)
	}
	if err = core.Launched("sessa", "kx", ""); err != nil || !slices.Equal(core.Owners("kx"), []ID{"sessa"}) {
		t.Fatalf("a failed relaunch dropped sessa's claim of its data: %v %v", err, core.Owners("kx"))
	}
	if err = core.Claim("sessa", "kx", false); err != nil {
		t.Fatal(err)
	}
	runs["kx"], ended["kx"] = "agent-3-kx", false
	if err = core.Launched("sessa", "kx", "agent-3-kx"); err != nil || !slices.Equal(core.Owners("kx"), []ID{"sessa"}) {
		t.Fatalf("sessa's own relaunch lost its claim: %v %v", err, core.Owners("kx"))
	}
	// A --keep session's ended run's claim holds while its record lasts, connected or not: no other agent session reaches the
	// data of a device it started while it is away (known issue of alpha-4.38.26, closed for 0.1). A session that is not kept
	// and has no keeper's GoneAt holds it only while connected.
	gone := exec.CommandContext(t.Context(), "true")
	if err = gone.Run(); err != nil {
		t.Fatal(err)
	}
	ended["kx"] = true
	if _, err = plain.Update("sessa", func(r *Record) { r.PID = gone.Process.Pid }); err != nil {
		t.Fatal(err)
	}
	if got := core.Owners("kx"); !slices.Equal(got, []ID{"sessa"}) || !errors.Is(core.Claim("sessb", "kx", false), ErrOwned) || !core.ForeignTo("sessb")("kx") {
		t.Errorf("kept sessa left, and another agent session reaches its ended kx: owners %v", got)
	}
	if role, ends := core.Holding("sessa", "kx"); role != "started" || ends != EndsSession {
		t.Errorf("kept sessa, away, does not hold its ended kx: %q %q", role, ends)
	}
	if _, err = plain.Update("sessa", func(r *Record) { r.Keep = false }); err != nil {
		t.Fatal(err)
	}
	if got := core.Owners("kx"); !slices.Equal(got, []ID{"sessa"}) { // REVIEW-2180 F7: its keeper (a reboot ended it) marks it when revived
		t.Errorf("sessa, not kept, left with no keeper's mark, and another session reaches its ended kx: owners %v", got)
	}
	if _, err = plain.Update("sessa", func(r *Record) { r.PID = 0 }); err != nil {
		t.Fatal(err)
	}
	if got := core.Owners("kx"); got != nil {
		t.Errorf("sessa, a CLI session (no connection to watch), still holds its ended kx when not connected: %v", got)
	}
	if _, err = plain.Update("sessa", func(r *Record) { r.Keep, r.PID = true, os.Getpid() }); err != nil {
		t.Fatal(err)
	}
	if record := plain.Read("sessa"); record == nil || len(record.Devices) == 0 {
		t.Fatalf("sessa's claim went before a Claim pruned it: %+v", record)
	}
	ended["kx"] = false
	runs["kx"], ended["kx"] = "agent-2-kx", false // a person started kx again
	if got := core.Owners("kx"); got != nil {
		t.Errorf("a person's later run on kx is owned by %v", got)
	}
	runs["kx"] = "agent-3-kx"
	if got := plain.Owners("kx"); got != nil || plain.ForeignTo("sessb")("kx") {
		t.Errorf("the front, which cannot tell a device's runs, judged a started claim: %v", got) // REVIEW-2008b L4: the core does
	}
	delete(runs, "kx")
	if err = core.Claim("sessb", "kx", false); err != nil {
		t.Fatalf("sessb could not claim the free kx: %v", err)
	}
	if record := plain.Read("sessa"); record == nil || len(record.Devices) != 0 {
		t.Errorf("sessa's stale claim was not dropped: %+v", record)
	}
	if err = core.Launched("sessb", "kx", ""); err != nil {
		t.Fatal(err)
	}
	if record := plain.Read("sessb"); record == nil || len(record.Devices) != 0 {
		t.Errorf("a failed launch kept its claim: %+v", record)
	}
	if err = core.Claim("sessb", "slow", false); err != nil {
		t.Fatal(err)
	}
	now = now.Add(launchWindow + time.Second)
	if got := core.Owners("slow"); got != nil {
		t.Errorf("a launch that never answered still holds its device: %v", got)
	}
	now = now.Add(-launchWindow - time.Second)
	for i := range MaxStarted + 1 {
		err = core.Claim("sessa", fmt.Sprintf("cap%d", i), false)
		if i < MaxStarted && err != nil || i == MaxStarted && !errors.Is(err, ErrTooMany) {
			t.Fatalf("claim %d: %v", i, err)
		}
	}
	if _, err = plain.Update("sessa", func(r *Record) {
		for i := range 2000 {
			r.Devices = append(r.Devices, Started{Name: fmt.Sprintf("pad%d", i), Ends: EndsSession})
		}
	}); err == nil {
		t.Error("a record past the read limit was written")
	}
	if plain.Read("sessa") == nil {
		t.Error("the refused write left sessa's record unreadable")
	}
	if locks, _ := filepath.Glob(filepath.Join(state, "sessions", ".device-*")); len(locks) != 0 {
		t.Errorf("a lock file per device name: %d", len(locks))
	}
}

// REVIEW-2008b L3: every path takes the account's claims lock before a session's lock. A start that names a device and the same
// session's claim and settle of another device, at once and over and over, never wait on each other.
func TestStartsAndClaimsTakeTheLocksInOneOrder(t *testing.T) {
	state := t.TempDir()
	plain, err := Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state}[key] })
	if err != nil {
		t.Fatal(err)
	}
	core := plain.WithCurrent(func(string) (string, bool) { return "", false })
	if _, err = plain.Start("s1", StartOptions{Kind: KindMCP, Keep: true}); err != nil {
		t.Fatal(err)
	}
	var starts, claims atomic.Int64 // progress: a deadlock stops both; a slow box (-race, a busy pool) only slows them
	done := make(chan error, 2)
	go func() {
		for range 300 {
			if _, err := plain.Start("s1", StartOptions{Kind: KindMCP, Keep: true, Named: "named"}); err != nil {
				done <- err
				return
			}
			starts.Add(1)
		}
		done <- nil
	}()
	go func() {
		for range 300 {
			if err := core.Claim("s1", "devx", false); err != nil {
				done <- err
				return
			}
			if err := core.Launched("s1", "devx", ""); err != nil {
				done <- err
				return
			}
			claims.Add(1)
		}
		done <- nil
	}()
	last, still := starts.Load()+claims.Load(), time.Now()
	for finished := 0; finished < 2; {
		select {
		case err := <-done:
			if err != nil {
				t.Fatal(err)
			}
			finished++
		case <-time.After(100 * time.Millisecond):
			if now := starts.Load() + claims.Load(); now != last {
				last, still = now, time.Now()
			} else if time.Since(still) > 5*time.Second {
				t.Fatalf("a start and a claim of one session wait on each other (lock order): no progress for 5 s at %d starts, %d claims", starts.Load(), claims.Load())
			}
		}
	}
}

// REVIEW-2008b L4: the front cannot tell a device's runs, so it leaves started devices to the core; a session that names a device
// another session's run started gets no share of it from the core while that claim holds.
func TestNamingAStartedDeviceSharesNothingWithItsStarter(t *testing.T) {
	state := t.TempDir()
	plain, err := Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state}[key] })
	if err != nil {
		t.Fatal(err)
	}
	core := plain.WithCurrent(func(string) (string, bool) { return "agent-1-sx", true })
	if _, err = plain.Start("starter", StartOptions{Kind: KindMCP, Keep: true}); err != nil {
		t.Fatal(err)
	}
	if err = core.Claim("starter", "sx", false); err != nil {
		t.Fatal(err)
	}
	if err = core.Launched("starter", "sx", "agent-1-sx"); err != nil {
		t.Fatal(err)
	}
	if _, err = plain.Start("namer", StartOptions{Kind: KindMCP, Keep: true, Named: "sx"}); err != nil {
		t.Fatalf("the front refused a name it cannot judge: %v", err)
	}
	if got := core.Owners("sx"); !slices.Equal(got, []ID{"starter"}) || !core.ForeignTo("namer")("sx") {
		t.Errorf("the namer shares the started sx: owners %v", got)
	}
}

// REVIEW-2008d N5: a person's write of a device's saved data (state restore or clear from a shell) ends every session's ended
// claim of it, as a person's own run does (REVIEW-2017 K1); a live run's claim and a launch under way stay. The front, which
// cannot tell a device's runs, releases nothing.
func TestAPersonsWriteEndsAnAgentsEndedClaim(t *testing.T) {
	state := t.TempDir()
	plain, err := Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state}[key] })
	if err != nil {
		t.Fatal(err)
	}
	runs := map[string]string{}
	live := map[string]bool{}
	core := plain.WithCurrent(func(device string) (string, bool) { return runs[device], live[device] })
	if _, err = plain.Start("sessa", StartOptions{Kind: KindMCP, Keep: true, PID: os.Getpid()}); err != nil {
		t.Fatal(err)
	}
	for _, device := range []string{"rs7", "up7", "new7"} {
		if err = core.Claim("sessa", device, false); err != nil {
			t.Fatal(err)
		}
		if device != "new7" {
			runs[device] = "agent-1-" + device
			if err = core.Launched("sessa", device, runs[device]); err != nil {
				t.Fatal(err)
			}
		}
	}
	live["up7"] = true
	if err = plain.Release("rs7"); err != nil || !slices.Equal(core.Owners("rs7"), []ID{"sessa"}) {
		t.Fatalf("the front released a started claim: %v %v", err, core.Owners("rs7"))
	}
	for _, device := range []string{"rs7", "up7", "new7", "a-sessa", ""} {
		if err = core.Release(device); err != nil {
			t.Fatal(err)
		}
	}
	if got := core.Owners("rs7"); got != nil {
		t.Errorf("a person restored into rs7, yet its ended claim holds: %v", got)
	}
	record := plain.Read("sessa")
	if record == nil {
		t.Fatal("sessa's record went")
	}
	var kept []string
	for _, d := range record.Devices {
		kept = append(kept, d.Name)
	}
	if !slices.Equal(kept, []string{"up7", "new7"}) {
		t.Errorf("a live run's claim or a launch under way was released: %v", kept)
	}
}

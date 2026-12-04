package session

import (
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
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

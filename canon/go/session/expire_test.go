//go:build linux

package session

// A session whose connection went while no keeper watched is held as long as a kept one, and the daily pass (Expire) ends
// what is over its grace in every folder of the account, through the keeper's own teardown.

import (
	"os"
	"os/exec"
	"strings"
	"testing"
	"time"
)

// connected starts a used session (one that ran a tool: used) in store over a process of its own, which the returned func ends.
func connected(t *testing.T, store *Store, id ID, options StartOptions) func() {
	t.Helper()
	child := exec.CommandContext(t.Context(), "sleep", "60")
	if err := child.Start(); err != nil {
		t.Fatal(err)
	}
	stop := func() {
		_ = child.Process.Kill()
		_ = child.Wait()
	}
	t.Cleanup(stop)
	options.Kind, options.PID = KindMCP, child.Process.Pid
	if _, err := store.Start(id, options); err != nil {
		t.Fatal(err)
	}
	used(t, store, id)
	return stop
}

// used marks session id as one that ran a tool, without the keeper Use starts.
func used(t *testing.T, store *Store, id ID) {
	t.Helper()
	if _, err := store.Update(id, func(r *Record) { r.Unused = false }); err != nil {
		t.Fatal(err)
	}
}

func after(store *Store, d time.Duration) { store.now = func() time.Time { return time.Now().Add(d) } }

// held is session id's record, which must be there.
func held(t *testing.T, store *Store, id ID) Record {
	t.Helper()
	record := store.Read(id)
	if record == nil {
		t.Fatalf("no record of %s", id)
		return Record{}
	}
	return *record
}

// goneAt is when held's record says the connection went, which it must say.
func goneAt(t *testing.T, store *Store, id ID) float64 {
	t.Helper()
	if at := held(t, store, id).GoneAt; at != nil {
		return *at
	}
	t.Fatalf("%s has no mark", id)
	return 0
}

func expireAll(t *testing.T, store *Store, teardown Teardown) int {
	t.Helper()
	ended, err := store.Expire(t.Context(), teardown)
	if err != nil {
		t.Fatal(err)
	}
	return ended
}

func TestADepartureNoKeeperSawIsHeldAsLongAsAKeptSession(t *testing.T) {
	store := testStore(t)
	teardown, log := fakeTeardown(t)
	connected(t, store, "late", StartOptions{})()
	if ended := expireAll(t, store, teardown); ended != 0 {
		t.Fatalf("ended at first sight: %d", ended)
	}
	first := goneAt(t, store, "late")
	if record := held(t, store, "late"); !record.Unseen || record.Grace() != KeepHoldSeconds {
		t.Fatalf("not held: %+v", record)
	}
	after(store, (KeepHoldSeconds-60)*time.Second)
	if ended := expireAll(t, store, teardown); ended != 0 || goneAt(t, store, "late") != first {
		t.Fatalf("ended or recounted within the hold: %d %+v", ended, held(t, store, "late"))
	}
	if _, err := os.Stat(log); err == nil {
		t.Fatal("a device was touched within the hold")
	}
	after(store, (KeepHoldSeconds+60)*time.Second)
	if ended := expireAll(t, store, teardown); ended != 1 || store.Has("late") {
		t.Fatalf("not ended after the hold: %d", ended)
	}
	calls, err := os.ReadFile(log) // #nosec G304 -- the test's own log
	if err != nil || !strings.Contains(string(calls), "--device a-late down") || strings.Contains(string(calls), "snapshot") {
		t.Fatalf("calls %q %v", calls, err)
	}
}

func TestADepartureItsKeeperSawKeepsItsGraceAndAReconnectForgetsAnUnseenOne(t *testing.T) {
	store := testStore(t)
	teardown, _ := fakeTeardown(t)
	connected(t, store, "seen", StartOptions{})()
	gone := roundSeconds(time.Now())
	if _, err := store.Update("seen", func(r *Record) { r.GoneAt = &gone }); err != nil { // its keeper's mark, then its death
		t.Fatal(err)
	}
	after(store, (GraceDefaultSeconds+5)*time.Second)
	if ended := expireAll(t, store, teardown); ended != 1 || store.Has("seen") {
		t.Fatalf("a seen departure over its grace: %d", ended)
	}
	store.now = time.Now
	connected(t, store, "back", StartOptions{})()
	expireAll(t, store, teardown)
	if record := held(t, store, "back"); !record.Unseen {
		t.Fatalf("not marked: %+v", record)
	}
	connected(t, store, "back", StartOptions{})
	if record := held(t, store, "back"); record.Unseen || record.GoneAt != nil || record.Grace() != GraceDefaultSeconds {
		t.Fatalf("a reconnect kept the hold: %+v", record)
	}
}

func TestRevivingAKeeperMarksOnlyADepartureNoKeeperSaw(t *testing.T) {
	store := testStore(t)
	front, log := fakeTeardown(t)
	connected(t, store, "went", StartOptions{})()
	connected(t, store, "here", StartOptions{})
	if n := store.ReviveKeepers(t.Context(), front.Client, "own1"); n != 2 {
		t.Fatalf("started %d keepers", n)
	}
	// both keepers (the fake front) write beside the log: not past the test, whose folder is then removed
	for deadline := time.Now().Add(10 * time.Second); ; time.Sleep(10 * time.Millisecond) {
		wrote, err := os.ReadFile(log + ".scope") // #nosec G304 -- the test's own log
		if strings.Count(string(wrote), "\n") == 2 {
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("the keepers did not run: %q %v", wrote, err)
		}
	}
	if went, here := held(t, store, "went"), held(t, store, "here"); !went.Unseen || went.GoneAt == nil || here.Unseen || here.GoneAt != nil {
		t.Fatalf("went %+v here %+v", went, here)
	}
}

func TestExpireLeavesWhatIsWatchedConnectedOrNotItsToJudge(t *testing.T) {
	store := testStore(t)
	teardown, log := fakeTeardown(t)
	connected(t, store, "live", StartOptions{})
	connected(t, store, "locked", StartOptions{})()
	connected(t, store, "foreign", StartOptions{})()
	if _, err := store.Update("foreign", func(r *Record) { r.PIDNS = "pid:[1]" }); err != nil {
		t.Fatal(err)
	}
	if _, err := store.Start("cli", StartOptions{}); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(store.path("torn"), []byte("{"), 0o600); err != nil {
		t.Fatal(err)
	}
	lock, err := store.keeperLock("locked")
	if err != nil || lock == nil {
		t.Fatalf("lock: %v", err)
	}
	t.Cleanup(func() { _ = lock.Close() })
	for _, at := range []time.Duration{0, (KeepHoldSeconds + 60) * time.Second} {
		after(store, at)
		if ended := expireAll(t, store, teardown); ended != 0 {
			t.Fatalf("ended %d", ended)
		}
	}
	for _, id := range []ID{"live", "locked", "foreign", "cli"} {
		if record := held(t, store, id); record.GoneAt != nil {
			t.Fatalf("%s: %+v", id, record)
		}
	}
	if _, err := os.Stat(log); err == nil || !store.Has("torn") {
		t.Fatal("something was torn down")
	}
}

func TestExpireEndsAScopesSessionAsThatScope(t *testing.T) {
	store := testStore(t)
	state := store.Root()
	scoped := store.in(state + "/scopes/token-1")
	teardown, log := fakeTeardown(t)
	connected(t, scoped, "member", StartOptions{Keep: true})()
	expireAll(t, store, teardown)
	after(store, (KeepHoldSeconds+60)*time.Second)
	if ended := expireAll(t, store, teardown); ended != 1 || scoped.Has("member") {
		t.Fatalf("ended %d", ended)
	}
	scopes, err := os.ReadFile(log + ".scope") // #nosec G304 -- the test's own log
	if err != nil || !strings.Contains(string(scopes), "scope=token-1\n") {
		t.Fatalf("scope %q %v", scopes, err)
	}
}

// The daily pass holds a session's keeper lock for a moment: a reconnect that finds it taken still gets its keeper.
func TestAStartThatFoundTheKeeperLockTakenTriesOnceMore(t *testing.T) {
	store := testStore(t)
	front, log := fakeTeardown(t)
	connected(t, store, "back", StartOptions{})
	lock, err := store.keeperLock("back")
	if err != nil || lock == nil {
		t.Fatalf("lock: %v", err)
	}
	if err := store.StartKeepers(t.Context(), "back", front.Client); err != nil {
		_ = lock.Close()
		t.Fatal(err)
	}
	if err := lock.Close(); err != nil {
		t.Fatal(err)
	}
	// the keeper (the fake front) writes the scope file last: the test waits for it before its folder goes
	for deadline := time.Now().Add(10 * time.Second); ; time.Sleep(20 * time.Millisecond) {
		wrote, readErr := os.ReadFile(log + ".scope") // #nosec G304 -- the test's own log
		if strings.Contains(string(wrote), "\n") {
			return
		}
		if time.Now().After(deadline) {
			t.Fatalf("no keeper was started: %v", readErr)
		}
	}
}

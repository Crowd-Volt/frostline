//go:build linux

package run

import (
	"context"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/codemode/runjson"
)

// d.all(devices): one call on many devices at once (DESIGN-multidev 2a, 2c), ported from test_codemode_groups.py. The guest
// is node running the real prelude against a real Broker (guest_bridge_linux_test.go); the fake client answers by verb and
// records the device each call named, so a group's fan-out, its per-member failures and its run locks are checked end to end.

// groupsCall is one inner call a groupsDevices was asked for: the device it named and its verb.
type groupsCall struct{ device, verb string }

// groupsDevices is a fake frostline client for several devices: replies maps "device verb" or "verb" to a reply; every call is
// recorded as (device, verb), and delay is spent in each call so overlap can be measured, from the first call's start to the last
// one's end. The broker's custody checks of a member before its lock (REVIEW-2023 M1) are kept apart, answered by "device custody".
type groupsDevices struct {
	replies  map[string]runjson.Object
	calls    []groupsCall
	probes   []string
	delay    time.Duration
	inFlight int
	most     int
	first    time.Time
	last     time.Time
	mu       sync.Mutex
}

func (g *groupsDevices) Call(_ context.Context, argv []string, opts CallOptions) jsonValue {
	device := ""
	for i, word := range argv {
		if word == "--device" && i+1 < len(argv) {
			device = argv[i+1]
		}
	}
	verb, _ := verbOf(argv)
	if opts.MaxSeconds == custodyProbeS {
		g.mu.Lock()
		g.probes = append(g.probes, device)
		g.mu.Unlock()
		if reply, ok := g.replies[device+" custody"]; ok {
			return copyJSON(reply)
		}
		return runjson.Object{"ok": true, "cmd": "status"}
	}
	g.mu.Lock()
	if len(g.calls) == 0 {
		g.first = time.Now()
	}
	g.calls = append(g.calls, groupsCall{device, verb})
	g.inFlight++
	g.most = max(g.most, g.inFlight)
	g.mu.Unlock()
	defer func() {
		g.mu.Lock()
		g.inFlight--
		g.last = time.Now()
		g.mu.Unlock()
	}()
	time.Sleep(g.delay)
	if reply, ok := g.replies[device+" "+verb]; ok {
		return copyJSON(reply)
	}
	if reply, ok := g.replies[verb]; ok {
		return copyJSON(reply)
	}
	return runjson.Object{"ok": true, "cmd": verb}
}

func (g *groupsDevices) made() []groupsCall {
	g.mu.Lock()
	defer g.mu.Unlock()
	return slices.Clone(g.calls)
}

func (g *groupsDevices) countOf(device, verb string) int {
	n := 0
	for _, c := range g.made() {
		if c.device == device && c.verb == verb {
			n++
		}
	}
	return n
}

// groupsTree is TREE: one visible Go button.
func groupsTree() runjson.Object { return uiTree("Go") }

// groupsBroker is the run's broker: device d1 of session sessa, its state in a folder of its own.
func groupsBroker(t *testing.T, devices Caller) *Broker {
	t.Helper()
	return guestBroker(t, devices, &BrokerOptions{Session: "sessa"})
}

// groupsRun runs a script that must end well and returns its value and broker, torn down.
func groupsRun(t *testing.T, script string, devices *groupsDevices) (jsonValue, *Broker) {
	t.Helper()
	b := groupsBroker(t, devices)
	run := runGuest(t, script, devices, &guestOptions{broker: b})
	b.Teardown(context.Background())
	return run.value(t), b
}

// groupsAcquire is acquire_run_locks(name, 50, runID) of another run of session in the broker's state.
func groupsAcquire(b *Broker, name, runID, session string) (*Locks, *Busy) {
	return Acquire(context.Background(), &Admission{State: b.opts.State, Device: name, RunID: runID, Session: session, DevicesUp: func() int { return 50 }})
}

func groupsWant(t *testing.T, got, want jsonValue) {
	t.Helper()
	if !jsonEqual(t, got, want) {
		t.Fatalf("got %s, want %s", runjson.Encode(got), runjson.Encode(want))
	}
}

func TestGuestGroupsRunTheCallOnEveryMemberInItsOrder(t *testing.T) {
	devices := &groupsDevices{replies: map[string]runjson.Object{"look": groupsTree()}}
	out, b := groupsRun(t, `const g = d.all([d, d.on("b"), "c"]); const r = g.tap({x: 1, y: 2});
return {ok: r.ok, failed: r.failed, order: r.devices.map(x => x.device), each: r.devices.map(x => x.ok),
members: g.members.length, timed: typeof r.call_ms}`, devices)
	groupsWant(t, out, runjson.Object{"ok": true, "failed": []any{}, "order": []any{"d1", "b", "c"}, "each": []any{true, true, true},
		"members": 3, "timed": "number"})
	made := devices.made()
	slices.SortFunc(made, func(a, b groupsCall) int { return strings.Compare(a.device, b.device) })
	if !slices.Equal(made, []groupsCall{{"b", "tap"}, {"c", "tap"}, {"d1", "tap"}}) {
		t.Fatalf("calls %v", made)
	}
	if outcome := b.Outcome(); outcome.Calls != 4 || outcome.FirstFailed != nil { // the envelope and one call per member
		t.Fatalf("outcome %+v", outcome)
	}
}

func TestGuestGroupsMembersRunAtOnceAndAtMostGroupSlotsOfThem(t *testing.T) {
	devices := &groupsDevices{delay: 300 * time.Millisecond}
	out, _ := groupsRun(t, `return d.all(["a1", "a2", "a3", "a4", "a5", "a6", "a7", "a8"]).tap({x: 1, y: 2}).failed`, devices)
	wall := devices.last.Sub(devices.first) // the calls alone: node's own start takes seconds when the disk has not read it yet
	groupsWant(t, out, []any{})
	if devices.most != groupSlots {
		t.Fatalf("at most %d calls in flight, want %d", devices.most, groupSlots)
	}
	if wall >= time.Duration(8*0.3*0.6*float64(time.Second)) { // two waves, not eight calls in a row
		t.Fatalf("the group took %s", wall)
	}
}

func TestGuestGroupsOneMembersFailureIsItsSlotAndNeverThrows(t *testing.T) {
	miss := runjson.Object{"ok": false, "cmd": "tap", "error": "not-found", "message": "Go is not visible"}
	devices := &groupsDevices{replies: map[string]runjson.Object{"b tap": miss}}
	out, b := groupsRun(t, `const r = d.all([d, "b"]).tap({x: 1, y: 2}); return [r.ok, r.failed, r.devices[1].error, r.devices[0].ok]`, devices)
	groupsWant(t, out, []any{false, []any{"b"}, "not-found", true})
	if b.Outcome().FirstFailed != nil {
		t.Fatal("a member's failure ended the run")
	}
}

func groupsBroken() runjson.Object {
	return runjson.Object{"ok": false, "cmd": "tap", "error": "device-failed", "message": "the device stopped answering"}
}

func TestGuestGroupsAnUnverifiedMemberStopsAloneAndTheOthersGoOn(t *testing.T) {
	devices := &groupsDevices{replies: map[string]runjson.Object{"b tap": groupsBroken()}}
	out, b := groupsRun(t, `const g = d.all([d, "b"]); g.tap({x: 1, y: 2}); const r = g.tap({x: 3, y: 4});
let after = null; try { d.on("b").status() } catch (e) { after = e.code }
d.tap({x: 5, y: 6}); return [r.failed, r.devices[1].error, r.devices[1].stopped, after]`, devices)
	groupsWant(t, out, []any{[]any{"b"}, "run-stopped", true, "run-stopped"})
	if b.Outcome().FirstFailed != nil {
		t.Fatal("a member's unverified device ended the run")
	}
	if n := devices.countOf("b", "tap"); n != 1 { // nothing more was sent to the stopped member
		t.Fatalf("b was tapped %d times", n)
	}
	if n := devices.countOf("d1", "tap"); n != 3 {
		t.Fatalf("d1 was tapped %d times", n)
	}
}

func TestGuestGroupsTheRunsOwnDeviceKeepsTheRunsRuleInAGroup(t *testing.T) {
	devices := &groupsDevices{replies: map[string]runjson.Object{"d1 tap": groupsBroken()}}
	b := groupsBroker(t, devices)
	run := runGuest(t, `d.all([d, "b"]).tap({x: 1, y: 2}); d.on("b").status(); return 1`, devices, &guestOptions{broker: b})
	b.Teardown(context.Background())
	if run.status == 0 {
		t.Fatalf("the run went on after its own device broke:\n%s", run.out)
	}
	if first := run.firstFailure(); first == nil || first["error"] != "device-failed" {
		t.Fatalf("first failure %v", first)
	}
	if devices.countOf("b", "status") != 0 {
		t.Fatal("a call went out after the run's own device broke")
	}
}

func TestGuestGroupsACustodyRefusalAnswersInItsSlotWithoutTheOtherSession(t *testing.T) {
	refused := runjson.Object{"ok": false, "cmd": "status", "error": "permission", "refused_by": "custody",
		"message": "device b belongs to another agent session"}
	devices := &groupsDevices{replies: map[string]runjson.Object{"b status": refused}}
	out, _ := groupsRun(t, `const r = d.all([d, "b"]).status(); return [r.failed, r.devices[1]]`, devices)
	list, _ := out.([]any)
	slot, _ := list[1].(map[string]any)
	groupsWant(t, list[0], []any{"b"})
	if slot["error"] != "permission" || slot["refused_by"] != "custody" || slot["device"] != "b" {
		t.Fatalf("slot %v", slot)
	}
}

func TestGuestGroupsAMemberAnotherRunDrivesAnswersBusyWithoutThatRun(t *testing.T) {
	devices := &groupsDevices{}
	b := groupsBroker(t, devices)
	theirs, busy := groupsAcquire(b, "b", "r-theirs", "sessb")
	if theirs == nil {
		t.Fatalf("their run was refused: %+v", busy)
	}
	defer theirs.Release()
	run := runGuest(t, `const r = d.all([d, "b"]).status(); return r.devices[1]`, devices, &guestOptions{broker: b})
	b.Teardown(context.Background())
	out, _ := run.value(t).(map[string]any)
	if out["error"] != "busy" || out["message"] != "device b is busy: another run holds it" {
		t.Fatalf("slot %v", out)
	}
	for _, told := range []string{"r-theirs", "since", "elapsed_s", "running"} { // REVIEW-2023 M1: nothing about when another run runs
		if strings.Contains(string(runjson.Encode(out)), told) {
			t.Fatalf("the slot tells %q: %s", told, runjson.Encode(out))
		}
	}
	if devices.countOf("b", "status") != 0 {
		t.Fatal("a member another run drives was called")
	}
}

// REVIEW-2023 M1: a device of another session is refused before its run lock is touched, so it never holds up that session's
// runs; a member whose call the core refuses lets its lock go at once.
func TestGuestGroupsCustodyAnswersBeforeAMembersLockIsTaken(t *testing.T) {
	refused := runjson.Object{"ok": false, "error": "permission", "refused_by": "custody", "message": "device belongs to another agent session"}
	devices := &groupsDevices{replies: map[string]runjson.Object{"a-victim custody": refused, "b look": refused}}
	b := groupsBroker(t, devices)
	run := runGuest(t, `const r = d.all([d, "a-victim", "b"]).look(); return r.devices.map(x => [x.device, x.error || null])`, devices,
		&guestOptions{broker: b})
	groupsWant(t, run.value(t), []any{[]any{"d1", nil}, []any{"a-victim", "permission"}, []any{"b", "permission"}})
	if devices.countOf("a-victim", "look") != 0 {
		t.Fatal("a device of another session was called")
	}
	for _, name := range []string{"a-victim", "b"} { // the run is still open: neither lock is held
		locks, busy := groupsAcquire(b, name, "r-victim", "sessa")
		if locks == nil {
			t.Fatalf("%s stayed locked: %+v", name, busy)
		}
		locks.Release()
	}
	b.Teardown(context.Background())
}

// REVIEW-2023 M2: member calls in flight across all of the account's groups stay under groupSlots, so two groups never take
// every core call the person's own commands need.
func TestGuestGroupsEveryGroupOfTheAccountSharesItsMemberCallSlots(t *testing.T) {
	devices := &groupsDevices{delay: 50 * time.Millisecond}
	b := groupsBroker(t, devices)
	var taken []int
	defer func() {
		for _, fd := range taken {
			_ = unix.Close(fd)
		}
	}()
	for k := range groupSlots - 1 {
		fd := tryLock(filepath.Join(b.opts.State, "group-slot-"+strconv.Itoa(k)+".lock"))
		if fd < 0 {
			t.Fatalf("take group slot %d", k)
		}
		taken = append(taken, fd)
	}
	run := runGuest(t, `return d.all([d, "b", "c", "e"]).status().ok`, devices, &guestOptions{broker: b})
	b.Teardown(context.Background())
	groupsWant(t, run.value(t), true)
	if devices.most != 1 {
		t.Fatalf("%d member calls in flight with one slot free", devices.most)
	}
}

// REVIEW-2023 M3: teardown lets go of an idle member's lock, and of a busy one's only when its call ends.
func TestGuestGroupsAMembersLockOutlivesTheRunWhileItsCallIsInFlight(t *testing.T) {
	ctx := context.Background()
	b := guestBroker(t, &groupsDevices{}, &BrokerOptions{RunID: "r-m3"})
	if busy := b.lockMember(ctx, "b"); busy != nil {
		t.Fatalf("lock b: %v", busy)
	}
	if busy := b.lockMember(ctx, "c"); busy != nil {
		t.Fatalf("lock c: %v", busy)
	}
	b.mu.Lock()
	b.memberCalls["b"] = 1
	b.mu.Unlock()
	b.Teardown(ctx)
	if locks, _ := groupsAcquire(b, "b", "r-next", ""); locks != nil {
		locks.Release()
		t.Fatal("a member's lock went while its call was in flight")
	}
	free, busy := groupsAcquire(b, "c", "r-next", "")
	if free == nil {
		t.Fatalf("an idle member's lock outlived the run: %+v", busy)
	}
	free.Release()
	b.mu.Lock()
	b.memberCalls["b"] = 0
	b.mu.Unlock()
	b.unlockMember("b")
	free, busy = groupsAcquire(b, "b", "r-next", "")
	if free == nil {
		t.Fatalf("a member's lock outlived its call: %+v", busy)
	}
	free.Release()
}

// REVIEW-2023 M4: a budget stop ends the run, whichever device it came from, as the run's words say.
func TestGuestGroupsAMembersBudgetStopEndsTheRun(t *testing.T) {
	// Python patched MAX_CALL_REPLY_BYTES to 1 KiB; here the member's reply passes the real bound (maxReply for a non-look verb).
	devices := &groupsDevices{replies: map[string]runjson.Object{"b status": {"ok": true, "cmd": "status", "pad": strings.Repeat("x", maxReply)}}}
	b := groupsBroker(t, devices)
	run := runGuest(t, `d.all([d, "b"]).status(); return d.status().ok`, devices, &guestOptions{broker: b})
	b.Teardown(context.Background())
	if first := run.firstFailure(); first == nil || first["error"] != "budget" {
		t.Fatalf("first failure %v:\n%s", first, run.out)
	}
}

func TestGuestGroupsAGroupHoldsItsMembersRunLocksToTheEndOfTheRun(t *testing.T) {
	devices := &groupsDevices{}
	b := groupsBroker(t, devices)
	run := runGuest(t, `d.all([d, "b"]).status(); return 1`, devices, &guestOptions{broker: b})
	if run.status != 0 {
		t.Fatalf("exit %d:\n%s", run.status, run.out)
	}
	locks, busy := groupsAcquire(b, "b", "r-other", "")
	if locks != nil || busy == nil || busy.Ceiling != 0 { // busy on the device, not the account's ceiling
		t.Fatalf("a member's lock went before the run ended: %v %+v", locks, busy)
	}
	b.Teardown(context.Background())
	locks, busy = groupsAcquire(b, "b", "r-other", "")
	if locks == nil {
		t.Fatalf("a member's lock outlived the run: %+v", busy)
	}
	locks.Release()
}

// SEC-2018c S2: as for d.on(NAME), the pin answers first. A name outside it is `scope` whatever it names (another session's
// device, one another run drives, none at all): no custody probe, no run lock, no group slot.
func TestGuestGroupsAPinnedTokensGroupTouchesNothingOutsideItsPin(t *testing.T) {
	pin := runjson.Object{"scopes": []any{"drive", "read"}, "devices": []any{"d1"}, "name": "x", "id": "x", "hash": strings.Repeat("0", 64),
		"uid": os.Getuid()}
	custody := runjson.Object{"ok": false, "cmd": "status", "error": "permission"}
	devices := &groupsDevices{replies: map[string]runjson.Object{"other custody": custody}}
	b := guestBroker(t, devices, &BrokerOptions{RunID: "r-pin", Session: "sessa", Token: pin})
	theirs, busy := groupsAcquire(b, "held", "r-theirs", "sessb")
	if theirs == nil {
		t.Fatalf("their run was refused: %+v", busy)
	}
	defer theirs.Release()
	run := runGuest(t, `const r = d.all([d, "other", "held", "made-up"]).status();
const w = d.all(["other"]).wait({ms: 1});
return [r.devices.map(x => [x.device, x.ok, x.error]), w.devices[0].error]`, devices, &guestOptions{broker: b})
	held, err := filepath.Glob(filepath.Join(b.opts.State, "run-dev-*.lock"))
	if err != nil {
		t.Fatal(err)
	}
	b.Teardown(context.Background())
	groupsWant(t, run.value(t), []any{
		[]any{[]any{"d1", true, nil}, []any{"other", false, "scope"}, []any{"held", false, "scope"}, []any{"made-up", false, "scope"}},
		"scope",
	})
	devices.mu.Lock()
	probes := slices.Clone(devices.probes)
	devices.mu.Unlock()
	if len(probes) != 0 || !slices.Equal(devices.made(), []groupsCall{{"d1", "status"}}) {
		t.Fatalf("probes %v, calls %v", probes, devices.made())
	}
	if len(held) != 1 || filepath.Base(held[0]) != "run-dev-"+DeviceKey("held")+".lock" {
		t.Fatalf("run locks %v, want only the other run's", held)
	}
	if calls := b.Outcome().Calls; calls != 7 { // two groups and five members, as any run is charged
		t.Fatalf("calls %d", calls)
	}
}

func TestGuestGroupsARefusedShapeThrowsBeforeAnyMemberIsCalled(t *testing.T) {
	devices := &groupsDevices{}
	out, b := groupsRun(t, `const seen = [];
for (const f of [() => d.all([d, "b"]).tap({x: 1, y: 2}, {bogus: 1}), () => d.all("b"), () => d.all([d, d]),
                  () => d.all([d, "b"]).watch({}), () => d.all([d]).frame.nope(), () => d.all([d]).wait(() => 1)]) {
  try { f(); seen.push(null) } catch (e) { seen.push([e.name, e.code]) } }
return seen`, devices)
	usage := []any{"TypeError", "usage"}
	groupsWant(t, out, []any{usage, usage, usage, usage, usage, usage})
	if made := devices.made(); len(made) != 0 {
		t.Fatalf("calls %v", made)
	}
	if b.Outcome().FirstFailed != nil {
		t.Fatal("a refused shape ended the run")
	}
}

func TestGuestGroupsAllWithNoDevicesIsEveryDeviceOfThisSessionThatIsUp(t *testing.T) {
	listed := runjson.Object{"ok": true, "cmd": "device", "devices": []any{
		runjson.Object{"device": "d1", "state": "ready"},
		runjson.Object{"device": "b", "state": "ready"},
		runjson.Object{"device": "gone", "state": "ended"},
		// a down of a device boots a warm-pool refill under its name: no device of the session up, in any state
		runjson.Object{"device": "c", "state": "booting", "standby": true},
		runjson.Object{"device": "e", "state": "standby", "standby": true},
	}}
	devices := &groupsDevices{replies: map[string]runjson.Object{"device": listed}}
	out, _ := groupsRun(t, `return d.all().status().devices.map(x => x.device)`, devices)
	groupsWant(t, out, []any{"d1", "b"})
	var statuses []groupsCall
	for _, c := range devices.made() {
		if c.verb == "status" {
			statuses = append(statuses, c)
		}
	}
	slices.SortFunc(statuses, func(a, b groupsCall) int { return strings.Compare(a.device, b.device) })
	if !slices.Equal(statuses, []groupsCall{{"b", "status"}, {"d1", "status"}}) {
		t.Fatalf("status calls %v", statuses)
	}
}

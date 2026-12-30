package service

import (
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"slices"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/device"
	"frostline/domain/principal"
)

// fakeClock is the actors' time in tests: it moves only when the test advances it.
type fakeClock struct {
	now    time.Time
	timers []*fakeTimer
	mu     sync.Mutex
}

type fakeTimer struct {
	at   time.Time
	f    func()
	done bool
}

func newFakeClock() *fakeClock { return &fakeClock{now: time.Date(2026, 12, 1, 0, 0, 0, 0, time.UTC)} }

func (c *fakeClock) Now() time.Time {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.now
}

func (c *fakeClock) AfterFunc(d time.Duration, f func()) func() bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	t := &fakeTimer{at: c.now.Add(d), f: f}
	c.timers = append(c.timers, t)
	return func() bool {
		c.mu.Lock()
		defer c.mu.Unlock()
		was := !t.done
		t.done = true
		return was
	}
}

// Advance moves the clock and fires the timers that came due, in order, outside its lock.
func (c *fakeClock) Advance(d time.Duration) {
	c.mu.Lock()
	c.now = c.now.Add(d)
	var due []*fakeTimer
	for _, t := range c.timers {
		if !t.done && !t.at.After(c.now) {
			t.done = true
			due = append(due, t)
		}
	}
	c.mu.Unlock()
	slices.SortFunc(due, func(a, b *fakeTimer) int { return a.at.Compare(b.at) })
	for _, t := range due {
		t.f()
	}
}

// crash makes a device's loop panic: the supervisor's test.
type crash struct{}

func (crash) deliver(*actor) { panic("the loop fails") }

// inspection reads a device's state through its loop: consistent with every message sent before it.
type inspection struct{ reply chan device.View }

func (m inspection) deliver(a *actor) { m.reply <- a.state.View() }

// inspect is the device as its loop sees it now; a device with no actor is idle.
func (d *devices) inspect(id wire.DeviceID) device.View {
	d.mu.Lock()
	_, live := d.live[id]
	d.mu.Unlock()
	if !live {
		return device.New(d.limits).View()
	}
	a := d.acquire(id) // raced with a retirement: a fresh actor is as idle
	reply := make(chan device.View, 1)
	a.inbox <- inspection{reply: reply}
	d.release(a)
	return <-reply
}

func quiet() *slog.Logger { return slog.New(slog.NewTextHandler(io.Discard, nil)) }

func testDevices(t *testing.T) (*devices, *fakeClock) {
	t.Helper()
	clock := newFakeClock()
	return newDevices(clock, quiet()), clock
}

func dcall(class device.Class, uid uint32, screen bool) device.Call {
	return device.Call{ID: rand.Text(), Sender: device.Sender{UID: uid, Account: "u" + strconv.Itoa(int(uid))},
		Class: class, Screen: screen, Carries: screen}
}

func noCancel(error) {}

func mustAdmit(t *testing.T, d *devices, id wire.DeviceID, c device.Call) *turn {
	t.Helper()
	place, err := d.admit(t.Context(), id, c, noCancel)
	if err != nil {
		t.Fatalf("admit %s: %v", c.ID, err)
	}
	return place
}

// settled waits until device d1's loop has taken every event sent so far and its view satisfies ok.
func settled(t *testing.T, d *devices, ok func(device.View) bool) {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for {
		v := d.inspect("d1")
		if ok(v) {
			return
		}
		if time.Now().After(deadline) {
			t.Fatalf("the device never got there: %+v", v)
		}
		time.Sleep(time.Millisecond)
	}
}

func TestAFullDeviceAnswersBusyAndAnotherDeviceIsNotAffected(t *testing.T) {
	t.Parallel()
	d, _ := testDevices(t)
	held := make([]*turn, 0, QueueBound)
	for i := range QueueBound {
		held = append(held, mustAdmit(t, d, "d1", dcall(Shared, uint32(1000+i%3), false))) //nolint:gosec // small
	}
	_, err := d.admit(t.Context(), "d1", dcall(Shared, 2000, false), noCancel)
	if err == nil || err.Code != wire.CodeBusy || err.Effect != wire.EffectNone || string(err.Data) != `{"reason":"queue-full"}` {
		t.Fatalf("a full device admitted a call: %v", err)
	}
	mustAdmit(t, d, "d2", dcall(Shared, 2000, false)).finish()
	held[0].finish()
	held[0].finish() // idempotent
	mustAdmit(t, d, "d1", dcall(Shared, 2000, false)).finish()
	for _, h := range held[1:] {
		h.finish()
	}
}

func TestOneAccountHoldsAtMostItsShareOfADevice(t *testing.T) {
	t.Parallel()
	d, _ := testDevices(t)
	for range MaxPerUIDPerDevice {
		mustAdmit(t, d, "d1", dcall(Shared, 1001, false))
	}
	if _, err := d.admit(t.Context(), "d1", dcall(Shared, 1001, false), noCancel); err == nil {
		t.Fatal("one account filled more than its share")
	}
	mustAdmit(t, d, "d1", dcall(Shared, 1002, false))
}

func TestExclusiveCallsRunOneAtATimeAndAWaiterThatLeavesFreesItsPlace(t *testing.T) {
	t.Parallel()
	d, _ := testDevices(t)
	first := mustAdmit(t, d, "d1", dcall(Exclusive, 1000, true))
	ctx, cancel := context.WithTimeout(t.Context(), 30*time.Millisecond)
	defer cancel()
	_, err := d.admit(ctx, "d1", dcall(Exclusive, 1000, true), noCancel)
	if err == nil || err.Code != wire.CodeDeadline || err.Effect != wire.EffectNone || err.Message != "the call ended while it waited for its device; nothing was sent" {
		t.Fatalf("a second exclusive call ran beside the first: %v", err)
	}
	got := make(chan *turn, 1)
	go func() {
		place, _ := d.admit(t.Context(), "d1", dcall(Exclusive, 1000, true), noCancel)
		got <- place
	}()
	settled(t, d, func(v device.View) bool { return len(v.Waiting) == 1 })
	first.finish()
	select {
	case place := <-got:
		if place == nil {
			t.Fatal("no turn")
		}
		place.finish()
	case <-time.After(5 * time.Second):
		t.Fatal("the waiter never got its turn")
	}
	settled(t, d, func(v device.View) bool { return len(v.Running) == 0 && len(v.Waiting) == 0 })
}

// A screen verb waits for a settle still running on its device; a verb that never touches the screen does not; and every verb
// in the manifest is one or the other (REVIEW-1810 B1). The Python CLI's verbs wait on the hold file instead (TestAWatchHolds...).
func TestEveryDeviceVerbWaitsForTheSettleUnlessItNeverTouchesTheScreen(t *testing.T) {
	t.Parallel()
	d, _ := testDevices(t)
	tap := mustAdmit(t, d, "d1", dcall(Exclusive, 1000, true))
	tap.tailBegan(func() {})
	manifest, err := ManifestFromSchema(catalog(t))
	if err != nil {
		t.Fatal(err)
	}
	for name, verb := range manifest.verbs {
		want := settlesFirst(&verb)
		wait := 5 * time.Second // a call that does not wait for the settle starts at once: never let a slow box fail it
		if want {
			wait = 30 * time.Millisecond
		}
		ctx, cancel := context.WithTimeout(t.Context(), wait)
		place, aerr := d.admit(ctx, "d1", deviceCallOf(wire.CallID("v-"+name), &verb, "", false, false, principal.Principal{UID: 1000}, Shared, time.Time{}), noCancel)
		cancel()
		if screen := verb.Guard.Screen; screen == nil || *screen != want {
			t.Errorf("%s: guard.screen %v", name, screen)
		}
		// A lifecycle call waits for the running input itself; any other screen verb for that input's settle.
		reason := leftAnswer(device.ForSettle).Message
		if stopsSettle(name, "") {
			reason = leftAnswer(device.ForTurn).Message
		}
		ranOut := aerr != nil && aerr.Code == wire.CodeDeadline && aerr.Message == reason
		if (place == nil) != want || ranOut != want {
			t.Errorf("%s: waited for the settle = %v (%v); want %v", name, place == nil, aerr, want)
		}
		place.finish()
	}
	tap.tailEnded(nil)
	tap.finish()
}

// `look --now` is the one read that runs beside a settle: it starts at once while an input's settle watch runs, and leaves what
// the watch found for the device's next call. A plain look on the same device still waits.
func TestALookNowRunsBesideTheSettleAndCarriesNothing(t *testing.T) {
	t.Parallel()
	d, _ := testDevices(t)
	manifest, err := ManifestFromSchema(catalog(t))
	if err != nil {
		t.Fatal(err)
	}
	look, found := manifest.verbs["look"]
	if !found {
		t.Fatal("the manifest has no look")
	}
	decode := SchemaDecoder(catalog(t), "look")
	now, err := decode([]byte(`{"now": true, "out": "-"}`))
	if err != nil {
		t.Fatal(err)
	}
	plain, err := decode([]byte(`{"out": "-"}`))
	if err != nil {
		t.Fatal(err)
	}
	if !readsNow(now) || readsNow(plain) {
		t.Fatalf("readsNow: now %v, plain %v", readsNow(now), readsNow(plain))
	}
	tap := mustAdmit(t, d, "d1", dcall(Exclusive, 1000, true))
	tap.tailBegan(func() {})
	call := deviceCallOf("now-1", &look, now.Sub(), readsNow(now), false, principal.Principal{UID: 1000}, Shared, time.Time{})
	if call.Screen || call.Carries {
		t.Fatalf("look --now: Screen %v, Carries %v; want neither", call.Screen, call.Carries)
	}
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	place, aerr := d.admit(ctx, "d1", call, noCancel)
	cancel()
	if place == nil {
		t.Fatalf("look --now waited for the settle: %v", aerr)
	}
	place.finish()
	ctx, cancel = context.WithTimeout(t.Context(), 30*time.Millisecond)
	waited, aerr := d.admit(ctx, "d1", deviceCallOf("plain-1", &look, plain.Sub(), readsNow(plain), false, principal.Principal{UID: 1000},
		Shared, time.Time{}), noCancel)
	cancel()
	if waited != nil || aerr == nil || aerr.Message != leftAnswer(device.ForSettle).Message {
		t.Errorf("a plain look ran beside the settle: %v", aerr)
	}
	tap.tailEnded(nil)
	tap.finish()
}

func deviceCallFor(verb string) device.Call {
	v := &Verb{Name: verb, Impl: ImplGo}
	return deviceCallOf(wire.CallID(verb), v, "", false, false, principal.Principal{}, Exclusive, time.Time{})
}

// The service account makes every delegated call with its own uid: alice's input result is hers alone, and bob's next call on
// the same device, made by the same service uid for bob, does not take it (REVIEW-1810 B3). A result put back keeps its owner.
func TestADelegatedCallsTailResultGoesToTheAccountItWasMadeFor(t *testing.T) {
	t.Parallel()
	d, _ := testDevices(t)
	as := func(acct string) device.Sender {
		return senderOf(principal.Principal{UID: svcUID, Account: acct})
	}
	call := func(by device.Sender) device.Call {
		return device.Call{ID: rand.Text(), Sender: by, Class: Shared, Screen: true, Carries: true}
	}
	in := mustAdmit(t, d, "shared", device.Call{ID: "in", Sender: as("alice"), Class: Exclusive, Screen: true})
	in.tailBegan(func() {})
	in.tailEnded(&Tail{JSON: json.RawMessage(`{"cmd":"tap","id":"alice-req"}`)})
	in.finish()
	for _, other := range []device.Sender{as("bob"), {UID: svcUID, Account: "svc"}, {UID: 1000, Account: "alice"}} {
		place := mustAdmit(t, d, "shared", call(other))
		if place.Previous != nil {
			t.Fatalf("%+v took alice's previous_input", other)
		}
		place.finish()
	}
	mine := mustAdmit(t, d, "shared", call(as("alice")))
	if mine.Previous == nil {
		t.Fatal("alice's own result is gone after the others were refused")
	}
	mine.putBack(as("alice"), mine.Previous)
	mine.finish()
	if p := mustAdmit(t, d, "shared", call(as("bob"))); p.Previous != nil {
		t.Fatal("a result put back lost its owner")
	}
	if p := mustAdmit(t, d, "shared", call(as("alice"))); p.Previous == nil {
		t.Fatal("a result put back was lost")
	}
}

func TestAStoppingCallEndsTheWatchAndAResultExpires(t *testing.T) {
	t.Parallel()
	d, clock := testDevices(t)
	tap := mustAdmit(t, d, "d1", dcall(Exclusive, 1000, true))
	stopped := make(chan struct{})
	tap.tailBegan(func() { close(stopped) })
	down := deviceCallFor("down")
	go func() { mustAdmit(t, d, "d1", down).finish() }()
	select {
	case <-stopped:
	case <-time.After(5 * time.Second):
		t.Fatal("down did not end the watch")
	}
	tap.tailEnded(nil)
	tap.finish()
	settled(t, d, func(v device.View) bool { return len(v.Running) == 0 && v.Watcher == "" })
	again := mustAdmit(t, d, "d1", dcall(Exclusive, 1000, true))
	again.tailBegan(func() {})
	again.tailEnded(&Tail{})
	again.finish()
	settled(t, d, func(v device.View) bool { return v.Kept })
	clock.Advance(tailKeep)
	if n := actorsLeft(t, d); n != 0 {
		t.Fatalf("the expired result kept its device alive: %d actors", n)
	}
}

// actorsLeft waits for every actor to retire and says how many are left.
func actorsLeft(t *testing.T, d *devices) int {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for d.Len() != 0 && time.Now().Before(deadline) {
		time.Sleep(time.Millisecond)
	}
	return d.Len()
}

func TestAnOverdueCallWedgesItsDeviceUntilItEnds(t *testing.T) {
	t.Parallel()
	d, clock := testDevices(t)
	c := dcall(Exclusive, 1000, true)
	c.Deadline = clock.Now().Add(time.Minute)
	stuck := mustAdmit(t, d, "d1", c)
	// The caller hears Started before the loop arms the watchdog, and a timer armed after an Advance counts from the new time:
	// settled is a round trip through the loop, so the watchdog is armed once it returns.
	settled(t, d, func(v device.View) bool { return len(v.Running) == 1 })
	clock.Advance(time.Minute + WatchdogGrace - time.Millisecond)
	if v := d.inspect("d1"); v.Phase != "reachable" {
		t.Fatal("wedged before its time")
	}
	clock.Advance(time.Millisecond)
	settled(t, d, func(v device.View) bool { return v.Phase == "wedged" && v.WedgedBy == c.ID })
	_, err := d.admit(t.Context(), "d1", dcall(Shared, 1002, false), noCancel)
	if err == nil || err.Code != wire.CodeBusy || string(err.Data) != `{"reason":"wedged"}` {
		t.Fatalf("a wedged device admitted a call: %v", err)
	}
	stuck.finish()
	settled(t, d, func(v device.View) bool { return v.Phase == "reachable" })
	mustAdmit(t, d, "d1", dcall(Shared, 1002, false)).finish()
	// A call that ended before its watchdog fires wedges nothing.
	c2 := dcall(Exclusive, 1000, true)
	c2.Deadline = clock.Now().Add(time.Second)
	mustAdmit(t, d, "d1", c2).finish()
	clock.Advance(time.Hour)
	if n := actorsLeft(t, d); n != 0 {
		t.Fatal("a late watchdog brought the device back")
	}
}

func TestIdleDevicesAreRetired(t *testing.T) {
	t.Parallel()
	d, _ := testDevices(t)
	for i := range 2000 {
		mustAdmit(t, d, wire.DeviceID("dev-"+strconv.Itoa(i)), dcall(Shared, 1000, false)).finish()
	}
	if n := actorsLeft(t, d); n != 0 {
		t.Fatalf("%d actors held after 2k calls on distinct names", n)
	}
}

// A full inbox is a busy answer, not a hang.
func TestAFullInboxIsBusy(t *testing.T) {
	t.Parallel()
	d, _ := testDevices(t)
	stalled := &actor{reg: d, id: "d1", inbox: make(chan message, inboxSize), done: make(chan struct{})}
	d.live["d1"] = stalled // a loop that never reads
	for range inboxBound {
		go func() { _, _ = d.admit(t.Context(), "d1", dcall(Shared, 1000, false), noCancel) }()
	}
	deadline := time.Now().Add(5 * time.Second)
	for len(stalled.inbox) < inboxBound && time.Now().Before(deadline) {
		time.Sleep(time.Millisecond)
	}
	_, err := d.admit(t.Context(), "d1", dcall(Shared, 1000, false), noCancel)
	if err == nil || err.Code != wire.CodeBusy || string(err.Data) != `{"reason":"inbox-full"}` {
		t.Fatalf("%v", err)
	}
	for range inboxBound { // answer the stalled calls, so their callers end
		if m, ok := (<-stalled.inbox).(*admission); ok {
			m.verdict <- verdict{refused: device.QueueFull}
		}
	}
	close(stalled.done)
}

// A caller that gives up while its call waits is answered at once, whatever the loop was doing: its leave never overtakes its
// own admission (REVIEW-E0d-1 B1: on two channels it did, 20 of 40 times).
func TestACallerThatGivesUpIsAnsweredAtOnce(t *testing.T) {
	t.Parallel()
	d, _ := testDevices(t)
	holder := mustAdmit(t, d, "d1", dcall(Exclusive, 1000, true))
	for range 200 {
		ctx, cancel := context.WithCancel(t.Context())
		cancel()
		done := make(chan *Failure, 1)
		go func() { _, e := d.admit(ctx, "d1", dcall(Exclusive, 1001, true), noCancel); done <- e }()
		mustAdmit(t, d, "d1", dcall(Shared, 1002, false)).finish() // keep the loop busy beside it
		select {
		case e := <-done:
			if e == nil || e.Code != wire.CodeDeadline {
				t.Fatalf("%v", e)
			}
		case <-time.After(5 * time.Second):
			t.Fatal("a caller that gave up still waits")
		}
	}
	holder.finish()
	if n := actorsLeft(t, d); n != 0 {
		t.Fatalf("%d actors left", n)
	}
}

// The supervisor: a loop that panics answers what waited (nothing was sent), cancels what ran (so a started mutation ends
// OutcomeUnknown), and lets nothing start beside a call that still runs.
func TestACrashedLoopIsRebuiltAroundTheCallsStillRunning(t *testing.T) {
	t.Parallel()
	d, _ := testDevices(t)
	var cause atomic.Value
	ctx, cancel := context.WithCancelCause(t.Context())
	defer cancel(nil)
	mut, err := d.admit(ctx, "d1", device.Call{ID: "m1", Sender: device.Sender{UID: 1000}, Class: Exclusive, Screen: true},
		func(c error) { cause.Store(c); cancel(c) })
	if err != nil {
		t.Fatal(err)
	}
	var watchEnded atomic.Bool
	mut.tailBegan(func() { watchEnded.Store(true) })
	waited := make(chan *Failure, 1)
	go func() { _, e := d.admit(t.Context(), "d1", dcall(Exclusive, 1001, true), noCancel); waited <- e }()
	settled(t, d, func(v device.View) bool { return len(v.Waiting) == 1 })
	a := d.acquire("d1")
	a.inbox <- crash{}
	d.release(a)
	if e := <-waited; e == nil || e.Code != wire.CodeServiceRestarting || e.Effect != wire.EffectNone {
		t.Fatalf("the waiter heard %v", e)
	}
	after := d.inspect("d1") // the loop answers this only after its rebuild: the waiter was answered during it
	if got, _ := cause.Load().(error); !errors.Is(got, errDeviceRestarted) || !watchEnded.Load() {
		t.Fatalf("the running call was not cancelled (%v) or its watch not ended", got)
	}
	if !slices.Equal(after.Running, []string{"m1"}) || len(after.Waiting) != 0 || after.Watcher != "m1" || after.Holder != "m1" {
		t.Fatalf("the rebuilt device lost the running call: %+v", after)
	}
	s := &Server{}
	out := s.settle(ctx, Reply{Started: true}, true)
	if out.Err == nil || out.Err.Code != wire.CodeOutcomeUnknown {
		t.Fatalf("a started mutation ended %v", out.Err)
	}
	if out := s.settle(ctx, Reply{}, false); out.Err == nil || out.Err.Code != wire.CodeServiceRestarting {
		t.Fatalf("a read ended %v", out.Err)
	}
	short, stop := context.WithTimeout(t.Context(), 30*time.Millisecond)
	defer stop()
	if _, e := d.admit(short, "d1", dcall(Exclusive, 1001, true), noCancel); e == nil || e.Code != wire.CodeDeadline {
		t.Fatalf("an input started beside the call that still ran: %v", e)
	}
	mut.tailEnded(nil)
	mut.finish()
	mustAdmit(t, d, "d1", dcall(Exclusive, 1001, true)).finish()
}

// Many callers on two devices at once, under the race detector: an Exclusive call never runs beside another on its device,
// and every call gets its turn.
func TestConcurrentCallersNeverShareAnExclusiveTurn(t *testing.T) {
	t.Parallel()
	d, clock := testDevices(t)
	var inside [2]atomic.Int32
	var wg sync.WaitGroup
	for g := range 12 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for i := range 60 {
				dev := (g + i) % 2
				class := Shared
				if (g+i)%3 != 0 {
					class = Exclusive
				}
				c := dcall(class, uint32(1000+g), i%2 == 0) //nolint:gosec // small
				place, err := d.admit(context.Background(), wire.DeviceID("d"+strconv.Itoa(dev)), c, noCancel)
				if err != nil {
					if err.Code == wire.CodeBusy {
						continue
					}
					t.Error(err)
					return
				}
				if class == Exclusive {
					if inside[dev].Add(1) != 1 {
						t.Error("two exclusive calls on one device")
					}
					if i%4 == 1 {
						place.tailBegan(func() {})
						place.tailEnded(&Tail{Line: c.ID})
					}
					inside[dev].Add(-1)
				}
				place.finish()
			}
		}()
	}
	wg.Wait()
	clock.Advance(tailKeep)
	if n := actorsLeft(t, d); n != 0 {
		t.Fatalf("%d actors left", n)
	}
}

// An input that arrives while a launch runs waits for it instead of racing it.
func TestAnInputWaitsForTheLaunch(t *testing.T) {
	t.Parallel()
	d, _ := testDevices(t)
	up := deviceCallFor("up")
	up.Class = Shared
	launch := mustAdmit(t, d, "d1", up)
	got := make(chan *turn, 1)
	go func() { p, _ := d.admit(t.Context(), "d1", dcall(Exclusive, 1000, true), noCancel); got <- p }()
	settled(t, d, func(v device.View) bool { return len(v.Waiting) == 1 })
	select {
	case <-got:
		t.Fatal("the tap raced the launch")
	default:
	}
	launch.finish()
	if p := <-got; p == nil {
		t.Fatal("the tap never ran")
	} else {
		p.finish()
	}
}

// An `up --queue` stands aside while it waits in line, and a relaunch on the same device begins. The line lets the launch in while the
// relaunch is half way: it goes on only when the relaunch has ended, and an input that came meanwhile waits for it.
func TestALaunchThatStoodAsideWaitsForTheRelaunchThatRuns(t *testing.T) {
	t.Parallel()
	d, _ := testDevices(t)
	up, again := deviceCallFor("up"), deviceCallFor("relaunch")
	up.Class, again.Class = Shared, Shared // as the server has them
	launch := mustAdmit(t, d, "d1", up)
	back := launch.standAside()
	relaunch := mustAdmit(t, d, "d1", again)
	resumed := back()
	got := make(chan *turn, 1)
	go func() { p, _ := d.admit(t.Context(), "d1", dcall(Exclusive, 1000, true), noCancel); got <- p }()
	settled(t, d, func(v device.View) bool { return len(v.Waiting) == 1 })
	select {
	case <-resumed:
		t.Fatal("the launch went on beside the relaunch")
	case <-got:
		t.Fatal("the tap ran beside the relaunch")
	default:
	}
	relaunch.finish()
	<-resumed
	select {
	case <-got:
		t.Fatal("the tap raced the launch")
	default:
	}
	launch.finish()
	p := <-got
	if p == nil {
		t.Fatal("the tap never ran")
	}
	p.finish()
}

// device pause (an Alone call) runs beside no call that reaches the device: with a read on the device (look, wait, a flow) the
// pause is refused busy, and a call that reaches the device and arrives while the pause runs is refused busy too, so nothing
// runs beside a pause and then against a stopped app. A call that does not reach the device (status, device list on the
// account's lane) runs beside it.
func TestAnAloneCallRunsBesideNoCallThatReachesTheDevice(t *testing.T) {
	t.Parallel()
	d, _ := testDevices(t)
	reaching := func(class device.Class, uid uint32) device.Call {
		c := dcall(class, uid, true)
		c.Reaches = true
		return c
	}
	alone := func() device.Call {
		c := reaching(Exclusive, 1000)
		c.Alone, c.Stops = true, true
		return c
	}
	look := mustAdmit(t, d, "d1", reaching(Shared, 1000))
	_, err := d.admit(t.Context(), "d1", alone(), noCancel)
	if err == nil || err.Code != wire.CodeBusy || string(err.Data) != `{"reason":"occupied"}` || !strings.Contains(err.Message, "nothing was sent") {
		t.Fatalf("a pause beside a running read: %v", err)
	}
	look.finish()
	settled(t, d, func(v device.View) bool { return len(v.Running) == 0 && len(v.Waiting) == 0 })
	pause := mustAdmit(t, d, "d1", alone())
	for _, c := range []device.Call{reaching(Shared, 1000), reaching(Exclusive, 1001), alone()} {
		if _, err := d.admit(t.Context(), "d1", c, noCancel); err == nil || err.Code != wire.CodeBusy {
			t.Fatalf("a call that reaches the device beside a running pause: %v", err)
		}
	}
	mustAdmit(t, d, "d1", dcall(Shared, 1000, false)).finish() // status: it does not reach the device
	mustAdmit(t, d, "d2", reaching(Shared, 1000)).finish()     // another device is not affected
	pause.finish()
	settled(t, d, func(v device.View) bool { return len(v.Running) == 0 })
	mustAdmit(t, d, "d1", reaching(Shared, 1000)).finish()
}

// device pause as the catalog declares it, after a tap: it ends the tap's settle watch and runs once the tap's call ends, as down
// does; behind an input that may run past the pause's own deadline it is refused busy at once, not left holding the device's
// other calls off until it gives up.
func TestAPauseAfterATapEndsItsWatchAndAPauseBehindALongerInputIsRefused(t *testing.T) {
	t.Parallel()
	manifest, err := ManifestFromSchema(catalog(t))
	if err != nil {
		t.Fatal(err)
	}
	pause, ok := manifest.Lookup("device pause")
	tapVerb, tapOK := manifest.Lookup("tap")
	if !ok || !tapOK || tapVerb.Guard.DefaultDeadlineS == nil || pause.Guard.DefaultDeadlineS == nil {
		t.Fatal("no device pause or tap, with their deadlines, in the catalog")
	}
	d, _ := testDevices(t)
	now := time.Now()
	seconds := func(s *float64) time.Duration { return time.Duration(*s * float64(time.Second)) }
	pauseCall := func(id string) device.Call {
		return deviceCallOf(wire.CallID(id), &pause, "", false, false, principal.Principal{UID: 1000}, Exclusive, now.Add(seconds(pause.Guard.DefaultDeadlineS)))
	}
	input := func(deadline time.Time) device.Call {
		c := dcall(Exclusive, 1000, true)
		c.Deadline, c.Reaches = deadline, true
		return c
	}
	// the tap as the catalog sends it, with its own default deadline (past the pause's): its watch is live, so the pause ends it
	tap := mustAdmit(t, d, "d1", deviceCallOf("t1", &tapVerb, "", false, false, principal.Principal{UID: 1000}, Exclusive, now.Add(seconds(tapVerb.Guard.DefaultDeadlineS))))
	if !now.Add(seconds(tapVerb.Guard.DefaultDeadlineS)).After(now.Add(seconds(pause.Guard.DefaultDeadlineS))) {
		t.Fatal("the tap's default deadline is no longer past the pause's: this test no longer covers a watch that outlasts a pause")
	}
	stopped := make(chan struct{})
	tap.tailBegan(func() { close(stopped) })
	got := make(chan *turn, 1)
	go func() {
		place, aerr := d.admit(t.Context(), "d1", pauseCall("p1"), noCancel)
		if aerr != nil {
			t.Errorf("the pause after a tap: %v", aerr)
		}
		got <- place
	}()
	select {
	case <-stopped:
	case <-time.After(5 * time.Second):
		t.Fatal("the pause did not end the tap's watch")
	}
	tap.tailEnded(nil)
	tap.finish()
	select {
	case place := <-got:
		if place == nil {
			t.Fatal("no turn")
		}
		place.finish()
	case <-time.After(5 * time.Second):
		t.Fatal("the pause never ran after the tap")
	}
	settled(t, d, func(v device.View) bool { return len(v.Running) == 0 && len(v.Waiting) == 0 })
	long := mustAdmit(t, d, "d1", input(now.Add(time.Minute)))
	if _, aerr := d.admit(t.Context(), "d1", pauseCall("p2"), noCancel); aerr == nil || aerr.Code != wire.CodeBusy || string(aerr.Data) != `{"reason":"occupied"}` {
		t.Fatalf("a pause behind an input that outlasts it: %v", aerr)
	}
	long.finish()
}

// A tap by label judged by --expect-visible or --expect-gone ends its sender's running settle; every other tap waits for it.
func TestOnlyALabelTapWithTreeConditionsOvertakes(t *testing.T) {
	t.Parallel()
	manifest, err := ManifestFromSchema(catalog(t))
	if err != nil {
		t.Fatal(err)
	}
	tapVerb, found := manifest.verbs["tap"]
	if !found {
		t.Fatal("the manifest has no tap")
	}
	decode := SchemaDecoder(catalog(t), "tap")
	for body, want := range map[string]bool{
		`{"x": "Add ticket", "expect_visible": ["Tickets: 1"]}`: true,
		`{"x": "Add ticket", "expect_gone": ["Tickets: 0"]}`:    true,
		`{"x": "Add ticket"}`:                        false,
		`{"x": "Add ticket", "expect_change": true}`: false,
		`{"x": "Add ticket", "expect_visible": ["Tickets: 1"], "expect_change": true}`: false,
		`{"x": 120, "y": 300, "expect_visible": ["Tickets: 1"]}`:                       false,
		`{"x": "@e3~g4", "expect_visible": ["Tickets: 1"]}`:                            false,
		`{"text": "Add ticket", "expect_visible": ["Tickets: 1"]}`:                     false,
	} {
		args, err := decode([]byte(body))
		if err != nil {
			t.Fatalf("%s: %v", body, err)
		}
		if got := deviceCallOf("t", &tapVerb, args.Sub(), readsNow(args), overtakes(args), principal.Principal{UID: 1000},
			Exclusive, time.Time{}).Overtakes; got != want {
			t.Errorf("%s: overtakes %v, want %v", body, got, want)
		}
	}
}

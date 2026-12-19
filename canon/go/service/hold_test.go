package service_test

import (
	"context"
	"testing"
	"time"

	"frostline/service"
)

func note(text string) *service.Note { return &service.Note{Text: text, From: "person", Via: "host"} }

// giveBack is `device release` on the book: the hold ends, then the ask gets the note (no live line is in flight here).
func giveBack(h *service.Holds, device, owner, session string, n *service.Note) service.Released {
	r := h.Release(device, owner)
	if !r.Other && n != nil {
		r.Answered, r.Other = h.Answer(device, session, *n)
	}
	return r
}

func TestAHoldLapsesOnItsOwnAndAReleaseEndsIt(t *testing.T) {
	now := time.Unix(1_790_000_000, 0)
	h := &service.Holds{Now: func() time.Time { return now }}
	if _, held := h.Held("b"); held {
		t.Fatal("a device nobody held is held")
	}
	h.Hold("b", "L1", time.Minute)
	if _, held := h.Held("b"); !held {
		t.Fatal("a held device is not held")
	}
	now = now.Add(61 * time.Second)
	if _, held := h.Held("b"); held {
		t.Fatal("a hold outlived its time: a closed page would hold the agent forever")
	}
	if until := h.Hold("b", "L1", 24*time.Hour); until.Sub(now) != service.HoldMax {
		t.Fatalf("a hold of a day lasts %s, want at most %s", until.Sub(now), service.HoldMax)
	}
	if r := giveBack(h, "b", "L1", "", nil); !r.WasHeld || r.Answered || r.Other {
		t.Fatalf("release = %+v; want held, no ask answered", r)
	}
	if _, held := h.Held("b"); held {
		t.Fatal("a released device is still held")
	}
}

// SEC-3263 F3: a give-back that comes after the next person took the device (a slow release of an earlier lease) leaves their
// hold, and the agent's ask, alone; a shell's give-back (no owner) still ends any hold.
func TestALateGiveBackLeavesTheNextPersonsHold(t *testing.T) {
	h := &service.Holds{}
	h.AskFor(context.Background(), "b", "s1", "a code", 0)
	h.Hold("b", "L1", time.Minute)
	h.Hold("b", "L2", time.Minute) // the next person took the controls while L1's release was on its way
	if r := giveBack(h, "b", "L1", "s1", note("done")); !r.Other || r.WasHeld || r.Answered {
		t.Fatalf("L1's late release = %+v; want it to leave L2's hold", r)
	}
	if _, held := h.Held("b"); !held {
		t.Fatal("a late give-back ended the next person's hold: the agent's calls would run while they drive")
	}
	if h.Needs("b", "s1") == nil {
		t.Fatal("a late give-back answered the ask while another person drives")
	}
	if r := giveBack(h, "b", "L2", "s1", note("done")); !r.WasHeld || !r.Answered {
		t.Fatalf("the holder's own release = %+v", r)
	}
	h.Hold("b", "L3", time.Minute)
	if r := giveBack(h, "b", "", "s1", nil); !r.WasHeld || r.Other {
		t.Fatalf("a shell's release = %+v; want it to end the hold", r)
	}
}

func TestAnAskThatWaitsGetsTheNoteItsDeviceIsGivenBackWith(t *testing.T) {
	h := &service.Holds{}
	type answer struct {
		note     service.Note
		answered bool
	}
	got := make(chan answer, 1)
	go func() {
		n, answered := h.AskFor(context.Background(), "a-f00d", "s1", "a sign-in code", time.Minute)
		got <- answer{n, answered}
	}()
	waitFor(t, func() bool { return h.Needs("a-f00d", "s1") != nil })
	if needs := h.Needs("a-f00d", "s1"); needs == nil || needs.Why != "a sign-in code" || needs.Since.IsZero() {
		t.Fatalf("needs = %+v", needs)
	}
	h.Hold("a-f00d", "L1", time.Minute)
	if r := giveBack(h, "other", "L1", "s1", note("not this one")); r.Answered {
		t.Fatal("another device's release answered the ask")
	}
	if r := giveBack(h, "a-f00d", "L1", "s1", &service.Note{Text: "typed 4411", From: "person", Via: "grant"}); !r.Answered {
		t.Fatal("the release did not answer the open ask")
	}
	if a := <-got; a != (answer{service.Note{Text: "typed 4411", From: "person", Via: "grant"}, true}) {
		t.Fatalf("the ask got %+v", a)
	}
	if h.Needs("a-f00d", "s1") != nil {
		t.Fatal("an answered ask is still open")
	}
}

// SEC-3263 F6: an ask belongs to its device's session. A later session of the same name (a reused device name) neither shows
// nor answers it, a down withdraws it, and an ask nobody waits for lapses after AskWaitMax.
func TestAnAskIsItsSessionsAndLapses(t *testing.T) {
	now := time.Unix(1_790_000_000, 0)
	h := &service.Holds{Now: func() time.Time { return now }}
	h.AskFor(context.Background(), "named", "s1", "a code", 0)
	if h.Needs("named", "s2") != nil {
		t.Fatal("the name's next session shows the earlier agent's ask")
	}
	if r := giveBack(h, "named", "", "s2", note("done")); r.Answered {
		t.Fatal("a person on the name's next session answered the earlier agent's ask")
	}
	if h.Needs("named", "s1") == nil {
		t.Fatal("looking from another session ended the ask")
	}
	if !h.Withdraw("named") || h.Needs("named", "s1") != nil {
		t.Fatal("a down did not withdraw the ask")
	}
	h.AskFor(context.Background(), "named", "s3", "a captcha", 0)
	now = now.Add(service.AskWaitMax + time.Second)
	if h.Needs("named", "s3") != nil {
		t.Fatal("a no-wait ask outlived AskWaitMax")
	}
}

func TestAnAskEndsUnansweredWhenItsWaitOrItsCallerEnds(t *testing.T) {
	h := &service.Holds{}
	if n, answered := h.AskFor(context.Background(), "d", "", "why", 10*time.Millisecond); answered || n.Text != "" {
		t.Fatalf("a wait that ran out answered %+v", n)
	}
	if h.Needs("d", "") != nil {
		t.Fatal("an ask nobody waits for any more is still open")
	}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan bool, 1)
	go func() { _, answered := h.AskFor(ctx, "d", "", "why", time.Minute); done <- answered }()
	waitFor(t, func() bool { return h.Needs("d", "") != nil })
	cancel()
	if <-done {
		t.Fatal("a cancelled ask was answered")
	}
	// an ask that waits nothing stays open for a person, and a release without a note leaves it open
	h.AskFor(context.Background(), "d", "", "look at this", 0)
	giveBack(h, "d", "", "", nil)
	if h.Needs("d", "") == nil {
		t.Fatal("a release with no note ended the ask")
	}
	if r := giveBack(h, "d", "", "", note("done")); !r.Answered || h.Needs("d", "") != nil {
		t.Fatal("a note did not answer the open ask")
	}
}

func TestANewAskEndsTheOneItReplaces(t *testing.T) {
	h := &service.Holds{}
	first := make(chan bool, 1)
	go func() {
		_, answered := h.AskFor(context.Background(), "d", "", "first", time.Minute)
		first <- answered
	}()
	waitFor(t, func() bool { return h.Needs("d", "") != nil })
	h.AskFor(context.Background(), "d", "", "second", 0)
	select {
	case answered := <-first:
		if answered {
			t.Fatal("a replaced ask was answered")
		}
	case <-time.After(5 * time.Second):
		t.Fatal("a replaced ask kept waiting")
	}
	if needs := h.Needs("d", ""); needs == nil || needs.Why != "second" {
		t.Fatal("the new ask is not the open one")
	}
	if !h.Withdraw("d") || h.Needs("d", "") != nil || h.Withdraw("d") {
		t.Fatal("withdraw did not end the ask once")
	}
}

func waitFor(t *testing.T, ok func() bool) {
	t.Helper()
	end := time.Now().Add(5 * time.Second)
	for !ok() {
		if time.Now().After(end) {
			t.Fatal("timed out")
		}
		time.Sleep(time.Millisecond)
	}
}

// SEC-3290 F2: a live line goes only while its owner holds the device (a line with no owner: while nobody does); a lapsed hold
// is no one's. A take or give-back waits for the line being sent, never for a line the new holder sends.
func TestALiveLineGoesOnlyWhileItsOwnerHoldsAndATakeWaitsForIt(t *testing.T) {
	now := time.Unix(1_790_000_000, 0)
	h := &service.Holds{Now: func() time.Time { return now }}
	if _, ok := h.Drive("b", "L1"); ok {
		t.Fatal("a line of a lease went to a device nobody holds")
	}
	end, ok := h.Drive("b", "")
	if !ok {
		t.Fatal("a line with no owner did not go to a device nobody holds")
	}
	end()
	h.Hold("b", "L1", time.Minute)
	for _, owner := range []string{"", "L2"} {
		if _, went := h.Drive("b", owner); went {
			t.Fatalf("a line of %q went to a device L1 holds", owner)
		}
	}
	end, ok = h.Drive("b", "L1")
	if !ok {
		t.Fatal("the holder's line did not go")
	}
	h.Hold("b", "L2", time.Minute) // the next person takes the device while L1's line is being sent
	if _, went := h.Drive("b", "L1"); went {
		t.Fatal("L1's next line went after L2 took the device")
	}
	mine, _ := h.Drive("b", "L2")
	short, cancel := context.WithTimeout(context.Background(), 50*time.Millisecond)
	defer cancel()
	if h.Landed(short, "b", "L2") {
		t.Fatal("L2's take did not wait for L1's line being sent")
	}
	landed := make(chan bool, 1)
	go func() { landed <- h.Landed(context.Background(), "b", "L2") }()
	end()
	end() // twice is once
	if !<-landed {
		t.Fatal("L1's line ended and the take still waits")
	}
	if h.Landed(short, "b", "") {
		t.Fatal("a give-back did not wait for L2's line")
	}
	mine()
	now = now.Add(2 * time.Minute)
	if _, went := h.Drive("b", "L2"); went {
		t.Fatal("a line went under a hold that lapsed")
	}
}

// SEC-3350 T-gap 4: a hold renews only while it is live and its owner's: a lapsed one is not revived, not even by its owner.
func TestARenewNeverRevivesALapsedHold(t *testing.T) {
	now := time.Unix(1_790_000_000, 0)
	h := &service.Holds{Now: func() time.Time { return now }}
	h.Hold("b", "L1", time.Minute)
	if until, ok := h.Renew("b", "L1", time.Minute); !ok || !until.Equal(now.Add(time.Minute)) {
		t.Fatalf("the holder's renewal = %v, %v", until, ok)
	}
	if _, ok := h.Renew("b", "L2", time.Minute); ok {
		t.Fatal("another owner renewed L1's hold")
	}
	now = now.Add(61 * time.Second)
	if _, ok := h.Renew("b", "L1", time.Minute); ok {
		t.Fatal("a lapsed hold was revived")
	}
	if _, held := h.Held("b"); held {
		t.Fatal("a lapsed hold is held")
	}
}

func TestAHoldIfFreeNeverTakesAnotherPersonsHold(t *testing.T) {
	now := time.Unix(1_790_000_000, 0)
	h := &service.Holds{Now: func() time.Time { return now }}
	if until, other := h.HoldIfFree("b", "P1", time.Minute); other || until.Sub(now) != time.Minute {
		t.Fatalf("a free device: %v %v", until, other)
	}
	now = now.Add(30 * time.Second)
	if until, other := h.HoldIfFree("b", "P1", time.Minute); other || until.Sub(now) != time.Minute {
		t.Fatalf("its own hold is renewed: %v %v", until, other)
	}
	if _, other := h.HoldIfFree("b", "P2", time.Minute); !other {
		t.Fatal("a second panel took the first one's hold")
	}
	if end, ok := h.Drive("b", "P1"); !ok {
		t.Fatal("P1 lost its hold to a refused take")
	} else {
		end()
	}
	h.Hold("b", "L1", time.Minute) // the live canvas takes it on purpose: the newest person drives
	if _, other := h.HoldIfFree("b", "P1", time.Minute); !other {
		t.Fatal("a panel took the device back from the live canvas")
	}
	if _, ok := h.Drive("b", "L1"); !ok {
		t.Fatal("the live canvas does not drive after the panel's refused take")
	}
	now = now.Add(61 * time.Second)
	if until, other := h.HoldIfFree("b", "P2", 24*time.Hour); other || until.Sub(now) != service.HoldMax {
		t.Fatalf("a lapsed hold: %v %v", until, other)
	}
}

// SEC-3492 F1: a named give-back (a panel going idle, a lease's) never ends a shell's hold, which names no owner; the
// shell's own plain release still ends any hold.
func TestANamedGiveBackLeavesAShellsHold(t *testing.T) {
	h := &service.Holds{}
	h.Hold("b", "panel-1", time.Minute)
	h.Hold("b", "", time.Minute) // a person's `device hold` from a shell replaced the panel's
	if r := h.Release("b", "panel-1"); !r.Other || r.WasHeld {
		t.Fatalf("the panel's give-back = %+v; want it to leave the shell's hold", r)
	}
	if _, held := h.Held("b"); !held {
		t.Fatal("a named give-back ended a shell's hold: the agent's calls would run while that person thinks they drive")
	}
	if r := h.Release("b", ""); !r.WasHeld || r.Other {
		t.Fatalf("the shell's release = %+v; want it to end its hold", r)
	}
	h.Hold("b", "L1", time.Minute)
	if r := h.Release("b", ""); !r.WasHeld || r.Other {
		t.Fatalf("a shell's release of a named hold = %+v; want it to end the hold, as before", r)
	}
}

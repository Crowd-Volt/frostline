package service_test

import (
	"context"
	"testing"
	"time"

	"frostline/service"
)

func note(text string) *service.Note { return &service.Note{Text: text, From: "person", Via: "host"} }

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
	if r := h.Release("b", "L1", "", nil); !r.WasHeld || r.Answered || r.Other {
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
	if r := h.Release("b", "L1", "s1", note("done")); !r.Other || r.WasHeld || r.Answered {
		t.Fatalf("L1's late release = %+v; want it to leave L2's hold", r)
	}
	if _, held := h.Held("b"); !held {
		t.Fatal("a late give-back ended the next person's hold: the agent's calls would run while they drive")
	}
	if h.Needs("b", "s1") == nil {
		t.Fatal("a late give-back answered the ask while another person drives")
	}
	if r := h.Release("b", "L2", "s1", note("done")); !r.WasHeld || !r.Answered {
		t.Fatalf("the holder's own release = %+v", r)
	}
	h.Hold("b", "L3", time.Minute)
	if r := h.Release("b", "", "s1", nil); !r.WasHeld || r.Other {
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
	if r := h.Release("other", "L1", "s1", note("not this one")); r.Answered {
		t.Fatal("another device's release answered the ask")
	}
	if r := h.Release("a-f00d", "L1", "s1", &service.Note{Text: "typed 4411", From: "person", Via: "grant"}); !r.Answered {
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
	if r := h.Release("named", "", "s2", note("done")); r.Answered {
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
	h.Release("d", "", "", nil)
	if h.Needs("d", "") == nil {
		t.Fatal("a release with no note ended the ask")
	}
	if r := h.Release("d", "", "", note("done")); !r.Answered || h.Needs("d", "") != nil {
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

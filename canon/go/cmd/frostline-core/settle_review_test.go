package main

import (
	"context"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/service"
)

// A read that waits for a settle which never ends stops at its own deadline, prints one answer, and says what it was waiting
// for (REVIEW-1810 N3).
func TestAWaitingLookEndsAtItsOwnDeadlineAndSaysWhatItWaitedFor(t *testing.T) {
	b := newSettleBox(t, func(context.Context) *service.Tail { return nil }) // gate never closes: the watch outlives the look
	answered(t, b.sock, call("swipe", "d1", swipeArgs, nil))
	c := call("look", "d1", `{}`, nil)
	c.DeadlineMS = 400
	start := time.Now()
	r := answered(t, b.sock, c)
	if took := time.Since(start); took > 2*time.Second {
		t.Errorf("the look took %v for a 400 ms deadline", took)
	}
	if strings.Count(strings.TrimSpace(r.out), "\n") > 0 {
		t.Errorf("more than one answer: %q", r.out)
	}
	if r.exit == nil || r.exit.Code != 5 || strings.Contains(b.seen(), "look runs") {
		t.Errorf("exit %+v, order %s", r.exit, b.seen())
	}
	for _, want := range []string{`"error":"timeout"`, "waiting for the previous input's screen to settle", `"next":"frostline --device d1 wait --still"`, `"hint":"then repeat the call`} {
		if !strings.Contains(r.out, want) {
			t.Errorf("the answer lacks %q: %s", want, r.out)
		}
	}
	close(b.gate)
}

// A settle watch outlives its call's reply but not its call slot: a caller driving more devices than it may have calls open
// still gets every input answered while the watches run (REVIEW-1810 N5).
func TestAWatchDoesNotHoldItsCallersCallSlot(t *testing.T) {
	b := newSettleBox(t, func(context.Context) *service.Tail { return nil })
	defer close(b.gate)
	for i := range service.MaxPerUID + 2 {
		device := "d" + strconv.Itoa(i)
		r := answered(t, b.sock, call("swipe", device, swipeArgs, nil))
		if r.exit == nil || r.exit.Code != 0 {
			t.Fatalf("swipe %d on %s: %+v %q", i, device, r.exit, r.out)
		}
	}
}

package service

import (
	"context"
	"strconv"
	"testing"
	"time"

	"frostline/api/wire"
)

func TestQueueBoundGivesBusy(t *testing.T) {
	s := NewScheduler(2)
	a, e1 := s.Admit(t.Context(), "d1", 1000, Shared)
	b, e2 := s.Admit(t.Context(), "d1", 1000, Shared)
	if e1 != nil || e2 != nil {
		t.Fatal(e1, e2)
	}
	if _, e := s.Admit(t.Context(), "d1", 1000, Shared); e == nil || e.Code != wire.CodeBusy || e.Effect != wire.EffectNone {
		t.Fatalf("third call admitted: %v", e)
	}
	if _, e := s.Admit(t.Context(), "d2", 1000, Shared); e != nil {
		t.Fatal("another device was refused")
	}
	a.Release()
	a.Release() // idempotent
	if c, e := s.Admit(t.Context(), "d1", 1000, Shared); e != nil {
		t.Fatal(e)
	} else {
		c.Release()
	}
	b.Release()
}

func TestExclusiveCallsRunOneAtATimeAndAWaiterThatLeavesFreesItsPlace(t *testing.T) {
	s := NewScheduler(3)
	first, e := s.Admit(t.Context(), "d1", 1000, Exclusive)
	if e != nil {
		t.Fatal(e)
	}
	ctx, cancel := context.WithTimeout(t.Context(), 50*time.Millisecond)
	defer cancel()
	if _, e := s.Admit(ctx, "d1", 1000, Exclusive); e == nil || e.Code != wire.CodeDeadline || e.Effect != wire.EffectNone {
		t.Fatalf("a second exclusive call ran beside the first: %v", e)
	}
	got := make(chan *Ticket, 1)
	go func() {
		tk, _ := s.Admit(t.Context(), "d1", 1000, Exclusive)
		got <- tk
	}()
	time.Sleep(20 * time.Millisecond)
	first.Release()
	select {
	case tk := <-got:
		if tk == nil {
			t.Fatal("no ticket")
		}
		tk.Release()
	case <-time.After(2 * time.Second):
		t.Fatal("the waiter never got its turn")
	}
	// The abandoned waiter left the queue: three places are free again.
	for range 3 {
		if _, e := s.Admit(t.Context(), "d1", 1000, Shared); e != nil {
			t.Fatal(e)
		}
	}
}

func TestWedgedDeviceIsBusyUntilResetOrTheCallEnds(t *testing.T) {
	s := NewScheduler(16)
	s.Wedge("d1", "c1")
	if _, e := s.Admit(t.Context(), "d1", 1000, Shared); e == nil || e.Code != wire.CodeBusy || string(e.Wire().Data) != `{"reason":"wedged"}` {
		t.Fatalf("%v", e)
	}
	gen := s.Generation("d1")
	r, e := s.Admit(t.Context(), "d1", 1000, Reset) // down --force takes its own lane through the wedge
	if e != nil {
		t.Fatal(e)
	}
	r.Release()
	if s.Generation("d1") != gen+1 {
		t.Fatal("reset did not bump the generation")
	}
	if _, e := s.Admit(t.Context(), "d1", 1000, Shared); e != nil {
		t.Fatal("still wedged after reset")
	}
	s.Wedge("d2", "c2")
	s.Unwedge("d2", "other") // only the wedging call clears it
	if _, e := s.Admit(t.Context(), "d2", 1000, Shared); e == nil {
		t.Fatal("unwedged by another call")
	}
	s.Unwedge("d2", "c2")
	if _, e := s.Admit(t.Context(), "d2", 1000, Shared); e != nil {
		t.Fatal(e)
	}
}

func TestIdleEntriesAreEvictedAndGenerationsKept(t *testing.T) {
	s := NewScheduler(16)
	for i := range 10000 {
		tk, e := s.Admit(t.Context(), wire.DeviceID("dev-"+strconv.Itoa(i)), 1000, Shared)
		if e != nil {
			t.Fatal(e)
		}
		tk.Release()
	}
	if s.Len() != 0 {
		t.Fatalf("%d entries held after 10k calls on distinct names", s.Len())
	}
	r, e := s.Admit(t.Context(), "d9", 1000, Reset)
	if e != nil {
		t.Fatal(e)
	}
	r.Release()
	if s.Len() != 0 || s.Generation("d9") != 1 {
		t.Fatal("the bumped generation was lost with the entry")
	}
	for i := range MaxGenerations + 10 {
		tk, _ := s.Admit(t.Context(), wire.DeviceID("g-"+strconv.Itoa(i)), 1000, Reset)
		tk.Release()
	}
	if len(s.gens) > MaxGenerations {
		t.Fatalf("generation store %d", len(s.gens))
	}
}

func TestBoxWideCap(t *testing.T) {
	s := NewScheduler(16)
	var held []*Ticket
	for i := range MaxAdmitted {
		tk, e := s.Admit(t.Context(), wire.DeviceID("d"+strconv.Itoa(i%40)), uint32(i), Shared) //nolint:gosec // small
		if e != nil {
			t.Fatal(i, e)
		}
		held = append(held, tk)
	}
	if _, e := s.Admit(t.Context(), "other", 1000, Shared); e == nil || string(e.Wire().Data) != `{"reason":"box-full"}` {
		t.Fatalf("%v", e)
	}
	for _, tk := range held {
		tk.Release()
	}
	if s.Len() != 0 {
		t.Fatal(s.Len())
	}
}

func TestOneAccountHoldsAtMostItsShareOfADevice(t *testing.T) {
	s := NewScheduler(16)
	for range MaxPerUIDPerDevice {
		if _, e := s.Admit(t.Context(), "d1", 1001, Shared); e != nil {
			t.Fatal(e)
		}
	}
	if _, e := s.Admit(t.Context(), "d1", 1001, Shared); e == nil {
		t.Fatal("one account filled more than its share")
	}
	if _, e := s.Admit(t.Context(), "d1", 1002, Shared); e != nil {
		t.Fatal("another account was crowded out", e)
	}
}

// A watchdog that fires after its call ended wedges nothing and recreates nothing.
func TestALateWatchdogLeavesNoWedge(t *testing.T) {
	s := NewScheduler(16)
	tk, e := s.Admit(t.Context(), "d1", 1001, Shared)
	if e != nil {
		t.Fatal(e)
	}
	tk.Release()
	if tk.Wedge("late") {
		t.Fatal("a released ticket wedged its device")
	}
	if s.Len() != 0 {
		t.Fatal("the evicted entry came back")
	}
	if _, e := s.Admit(t.Context(), "d1", 1001, Shared); e != nil {
		t.Fatal("the device is wedged by a call that ended", e)
	}
}

// A wedge set by a call is cleared when that call ends, whatever the order of teardown.
func TestAWedgeEndsWithItsCall(t *testing.T) {
	s := NewScheduler(16)
	tk, _ := s.Admit(t.Context(), "d1", 1001, Shared)
	if !tk.Wedge("c1") {
		t.Fatal("a live ticket did not wedge")
	}
	if _, e := s.Admit(t.Context(), "d1", 1002, Shared); e == nil {
		t.Fatal("a wedged device admitted a call")
	}
	tk.Release()
	if s.Len() != 0 {
		t.Fatal("the wedge outlived its call")
	}
}

func TestResetIsBoundedPerDevice(t *testing.T) {
	s := NewScheduler(16)
	r, e := s.Admit(t.Context(), "d1", 1001, Reset)
	if e != nil {
		t.Fatal(e)
	}
	if _, e := s.Admit(t.Context(), "d1", 1002, Reset); e == nil {
		t.Fatal("two resets of one device at once")
	}
	r.Release()
	if r2, e := s.Admit(t.Context(), "d1", 1002, Reset); e != nil {
		t.Fatal(e)
	} else {
		r2.Release()
	}
}

// A store call (`_session`, `_owner`) has its own lane: a device lane that is full, wedged or the box's MaxAdmitted do not
// refuse it, it has its own per-account and box limits, and it never wedges anything.
func TestStoreCallsHaveALaneOfTheirOwn(t *testing.T) {
	s := NewScheduler(16)
	const lane = wire.DeviceID("-1001")
	for range MaxPerUIDPerDevice {
		if _, e := s.Admit(t.Context(), lane, 1001, Shared); e != nil {
			t.Fatal(e)
		}
	}
	if _, e := s.Admit(t.Context(), lane, 1001, Shared); e == nil {
		t.Fatal("the lane was not full")
	}
	s.Wedge(lane, "c1")
	held := make([]*Ticket, 0, MaxStorePerUID)
	for range MaxStorePerUID {
		tk, e := s.Admit(t.Context(), lane, 1001, Store)
		if e != nil {
			t.Fatalf("a store call was refused beside a full, wedged lane: %v", e)
		}
		if tk.Wedge("c2") {
			t.Fatal("a store call wedged a device")
		}
		held = append(held, tk)
	}
	if _, e := s.Admit(t.Context(), lane, 1001, Store); e == nil || e.Code != wire.CodeBusy || e.Effect != wire.EffectNone {
		t.Fatalf("one account held more than its share of the store lane: %v", e)
	}
	if tk, e := s.Admit(t.Context(), lane, 1002, Store); e != nil {
		t.Fatalf("another account was crowded out of the store lane: %v", e)
	} else {
		tk.Release()
	}
	held[0].Release()
	held[0].Release() // idempotent
	tk, e := s.Admit(t.Context(), lane, 1001, Store)
	if e != nil {
		t.Fatalf("a released store place was not freed: %v", e)
	}
	tk.Release()
	for _, h := range held[1:] {
		h.Release()
	}
	if s.stores != 0 || len(s.storeBy) != 0 {
		t.Fatalf("store places leaked: %d %v", s.stores, s.storeBy)
	}
}

func TestStoreCallsAreNotCountedInTheBoxLimit(t *testing.T) {
	s := NewScheduler(MaxAdmitted)
	for i := range MaxAdmitted {
		uid := uint32(2000 + i) //nolint:gosec // i < MaxAdmitted
		if _, e := s.Admit(t.Context(), wire.DeviceID("d"+strconv.Itoa(i)), uid, Shared); e != nil {
			t.Fatal(e)
		}
	}
	if _, e := s.Admit(t.Context(), "dx", 3000, Shared); e == nil {
		t.Fatal("the box was not full")
	}
	if tk, e := s.Admit(t.Context(), "dx", 3000, Store); e != nil {
		t.Fatalf("a full box refused a store call: %v", e)
	} else {
		tk.Release()
	}
}

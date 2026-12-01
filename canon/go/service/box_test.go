package service

import (
	"testing"

	"frostline/api/wire"
)

func TestBoxWideCap(t *testing.T) {
	t.Parallel()
	b := newBox()
	held := make([]func(), 0, MaxAdmitted)
	for i := range MaxAdmitted {
		leave, err := b.take(uint32(i), false) //nolint:gosec // small
		if err != nil {
			t.Fatal(i, err)
		}
		held = append(held, leave)
	}
	if _, err := b.take(1000, false); err == nil || err.Code != wire.CodeBusy || string(err.Data) != `{"reason":"box-full"}` {
		t.Fatalf("%v", err)
	}
	held[0]()
	held[0]() // idempotent
	leave, err := b.take(1000, false)
	if err != nil {
		t.Fatal(err)
	}
	leave()
	for _, h := range held[1:] {
		h()
	}
	if b.total != 0 {
		t.Fatal(b.total)
	}
}

// A store call (`_session`, `_owner`) has its own lane: the box's MaxAdmitted does not refuse it, and it has its own
// per-account and box limits. It never reaches a device, so a full or wedged device never refuses it either (cmd/frostline-core store_lane_test.go).
func TestStoreCallsHaveALaneOfTheirOwn(t *testing.T) {
	t.Parallel()
	b := newBox()
	for i := range MaxAdmitted {
		if _, err := b.take(uint32(2000+i), false); err != nil { //nolint:gosec // small
			t.Fatal(err)
		}
	}
	held := make([]func(), 0, MaxStorePerUID)
	for range MaxStorePerUID {
		leave, err := b.take(1001, true)
		if err != nil {
			t.Fatalf("a store call was refused beside a full box: %v", err)
		}
		held = append(held, leave)
	}
	if _, err := b.take(1001, true); err == nil || err.Code != wire.CodeBusy || err.Effect != wire.EffectNone {
		t.Fatalf("one account held more than its share of the store lane: %v", err)
	}
	if leave, err := b.take(1002, true); err != nil {
		t.Fatalf("another account was crowded out of the store lane: %v", err)
	} else {
		leave()
	}
	held[0]()
	held[0]() // idempotent
	leave, err := b.take(1001, true)
	if err != nil {
		t.Fatalf("a released store place was not freed: %v", err)
	}
	leave()
	for _, h := range held[1:] {
		h()
	}
	if b.stores != 0 || len(b.storeBy) != 0 {
		t.Fatalf("store places leaked: %d %v", b.stores, b.storeBy)
	}
}

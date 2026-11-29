package holdbook

import "testing"

func TestAHandleEndsOnlyItsOwnHold(t *testing.T) {
	var b Book[int]
	first := b.Add(7, 1)
	if !b.Busy(7) || b.Busy(8) {
		t.Fatal("busy is per caller")
	}
	if _, live := b.Drop(first); !live || b.Busy(7) {
		t.Fatal("the hold did not end")
	}
	second := b.Add(7, 2)
	if second == first {
		t.Fatalf("two holds share the handle %d", first)
	}
	// The first add's late end, and its late change, reach nothing of the second's.
	if _, live := b.Drop(first); live || b.Put(first, 9) {
		t.Fatal("a stale handle reached the later hold")
	}
	if v, live := b.Get(second); !live || v != 2 || b.Of(7) != 2 {
		t.Fatalf("the later hold is %d %v", v, live)
	}
	if v, live := b.Drop(second); !live || v != 2 || b.Len() != 0 {
		t.Fatal("the later hold did not end by its own handle")
	}
}

func TestAHandleNeverNamesAnotherCallersHold(t *testing.T) {
	var b Book[string]
	mine, theirs := b.Add(1, "mine"), b.Add(2, "theirs")
	if UID(mine) != 1 || UID(theirs) != 2 {
		t.Fatal("a handle names its caller")
	}
	b.Drop(mine)
	if v, live := b.Get(theirs); !live || v != "theirs" {
		t.Fatal("ending one caller's hold touched another's")
	}
	if _, live := b.Get(0); live {
		t.Fatal("handle 0 names a hold")
	}
}

func TestTheSequenceDoesNotWrapOntoALiveHandle(t *testing.T) {
	var b Book[int]
	b.seq = 1<<32 - 2
	first := b.Add(3, 1)
	b.Drop(first)
	second := b.Add(3, 2)
	if first == second || second&0xffffffff == 0 {
		t.Fatalf("handles %d and %d", first, second)
	}
}

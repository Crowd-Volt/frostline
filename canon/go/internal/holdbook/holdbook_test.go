package holdbook

import "testing"

func sum(a, b int) int { return a + b }

func TestAHandleEndsOnlyItsOwnHold(t *testing.T) {
	var b Book[int]
	first := b.Add(7, 1)
	if b.Count(7) != 1 || b.Count(8) != 0 {
		t.Fatal("holds are counted per caller")
	}
	if _, live := b.Drop(first); !live || b.Count(7) != 0 {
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
	if v, live := b.Get(second); !live || v != 2 || b.Sum(7, sum) != 2 {
		t.Fatalf("the later hold is %d %v", v, live)
	}
	if v, live := b.Drop(second); !live || v != 2 || b.Len() != 0 {
		t.Fatal("the later hold did not end by its own handle")
	}
}

func TestACallerHoldsSeveralAtOnceAndEachHandleIsItsOwn(t *testing.T) {
	var b Book[int]
	a, c, d := b.Add(7, 1), b.Add(7, 10), b.Add(7, 100)
	if b.Count(7) != 3 || b.Len() != 3 || b.Sum(7, sum) != 111 {
		t.Fatalf("three holds: count %d, sum %d", b.Count(7), b.Sum(7, sum))
	}
	if !b.Put(c, 20) || b.Sum(7, sum) != 121 {
		t.Fatal("a change did not reach its own hold only")
	}
	b.Drop(a)
	if v, live := b.Get(c); !live || v != 20 || b.Sum(7, sum) != 120 {
		t.Fatal("ending one hold touched another's")
	}
	b.Drop(c)
	b.Drop(d)
	if b.Len() != 0 || b.Sum(7, sum) != 0 || len(b.holds) != 0 {
		t.Fatalf("holds left: %d, %v", b.Len(), b.holds)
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
	// A wrap that lands on a hold still live skips it.
	var c Book[int]
	live := c.Add(4, 1)
	c.seq = 1<<32 - 2
	c.Add(4, 2)
	c.seq = 0
	next := c.Add(4, 3)
	if next == live || c.Count(4) != 3 {
		t.Fatalf("a wrapped sequence reused the live handle %d", live)
	}
}

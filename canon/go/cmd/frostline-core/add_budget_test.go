package main

import (
	"context"
	"errors"
	"sync"
	"testing"
)

// take is a reserve a test expects to succeed: its handle.
func take(t *testing.T) func(uint64, error) uint64 {
	return func(hold uint64, err error) uint64 {
		t.Helper()
		must(t, err)
		return hold
	}
}

// The review of #1783 (B2): `add` holds an archive file at the size it expands to, by widening its hold (the budget holds twice
// the size it is asked for). Against the real budget: the wider hold is judged by the caller's share and the disk floor like
// the first, a refused widening leaves the hold as it was, and the add's own release gives all of it back.
func TestAnAddedArchiveIsHeldAtItsExpandedSizeInTheRealBudget(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	free := archiveUsage{bytes: archiveBoxBytes * 2, inodes: archiveBoxInodes * 2} // the real limits: 20 GiB a caller
	budget := &archiveBudget{probe: func(string) (archiveUsage, uint64, error) { return free, 4096, nil }}
	widen := func(hold uint64, file, unpacked int64) error {
		return budget.resize(t.Context(), state, "alice", hold, max(file, (file+unpacked+1)/2))
	}
	hold := take(t)(budget.reserve(t.Context(), state, "alice", 1000, 4096, -1))
	narrow := budget.held
	must(t, widen(hold, 4096, 8<<20))
	wide := budget.held
	if wide.bytes < narrow.bytes+8<<20-8192 {
		t.Fatalf("an expansion of 8 MiB is held as %+v, was %+v", wide, narrow)
	}
	if err := widen(hold, 4096, archiveUIDBytes); !errors.Is(err, errArchiveInput) { // past what one reservation may be (4 GiB asked, 8 GiB held)
		t.Fatalf("an expansion past what one hold may be was not refused: %v", err)
	}
	if budget.held != wide {
		t.Fatalf("a refused widening changed the hold from %+v to %+v", wide, budget.held)
	}
	free.bytes = archiveDiskFloor + 1<<20
	if err := widen(hold, 4096, 64<<20); !errors.Is(err, errArchiveSpace) {
		t.Fatalf("an expansion across the disk floor was not refused: %v", err)
	}
	if budget.held != wide {
		t.Fatalf("a refusal at the disk floor changed the hold from %+v to %+v", wide, budget.held)
	}
	budget.release(hold)
	if budget.held != (archiveUsage{}) || budget.book.Len() != 0 {
		t.Fatalf("a release left %+v, %d holds", budget.held, budget.book.Len())
	}
}

// The second review of #1783 (B3): widening a hold used to release the caller's hold and take a new one, and the budget ended
// a hold by its caller's uid alone, so one add's own release freed another's. A handle ends only its own hold. Since the budget
// grants a caller as many holds as it has calls (a test and an add run side by side), the same must hold for all of them at once:
// each handle's late calls reach nothing of any other hold, and the book is exactly the sum of what the live holds need.
func TestTwoCallsOfOneCallerNeverEndEachOthersHold(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	free := archiveUsage{bytes: 1 << 50, inodes: 1 << 40}
	b := &archiveBudget{probe: func(string) (archiveUsage, uint64, error) { return free, 4096, nil }}
	const uid = 1000
	ctx := t.Context()
	// live is what each live hold needs, by the formula: the book must hold exactly that, whatever else ran.
	live := map[uint64]archiveUsage{}
	check := func(when string) {
		t.Helper()
		var want archiveUsage
		for h, need := range live {
			if got, ok := b.book.Get(h); !ok || got != need {
				t.Fatalf("%s: hold %d is %+v (live %v), needs %+v", when, h, got, ok, need)
			}
			want = want.plus(need)
		}
		if b.held != want || b.book.Sum(uid, archiveUsage.plus) != want || b.book.Count(uid) != len(live) {
			t.Fatalf("%s: the budget holds %+v (%d holds) for live holds that need %+v (%d)", when, b.held, b.book.Count(uid), want, len(live))
		}
	}
	a := take(t)(b.reserve(ctx, state, "alice", uid, 4096, -1))
	live[a] = archiveReserve(4096, 4096)
	second := take(t)(b.reserve(ctx, state, "alice", uid, 8192, -1)) // a second call of the caller is admitted while the first holds
	live[second] = archiveReserve(8192, 4096)
	push := take(t)(b.reservePush(ctx, state, "alice", uid, 1, 1, false)) // so is a push
	live[push] = archiveUsage{bytes: 3 + 10*4096, inodes: 10}
	check("three calls")
	must(t, b.resize(ctx, state, "alice", a, 3<<30))
	live[a] = archiveReserve(3<<30, 4096)
	check("A widened")
	b.release(a) // A ends: only A's room is given back
	delete(live, a)
	check("A ended")
	// A's late calls: a second release, and a late widening, reach nothing of the others' holds and make no hold of their own.
	b.release(a)
	if err := b.resize(ctx, state, "alice", a, 3<<30); !errors.Is(err, errArchiveInput) {
		t.Fatalf("a hold that ended was widened: %v", err)
	}
	check("A's late calls")
	b.release(second)
	delete(live, second)
	check("B ended")
	b.release(push)
	if b.held != (archiveUsage{}) || b.book.Len() != 0 {
		t.Fatalf("holds left: %+v %d", b.held, b.book.Len())
	}
}

// One call widens its hold again and again while the same caller's other calls start and end: no widening is ever refused or lost
// for it (the review's run: 10 gaps in 2,000 widenings), and what the others do never changes its hold.
func TestAHoldIsNeverFreeBetweenItsWidenings(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	free := archiveUsage{bytes: 1 << 50, inodes: 1 << 40}
	b := &archiveBudget{probe: func(string) (archiveUsage, uint64, error) { return free, 4096, nil }}
	const uid = 1000
	hold := take(t)(b.reserve(t.Context(), state, "alice", uid, 4096, -1))
	stop := make(chan struct{})
	var started sync.WaitGroup
	admitted := make(chan int, 4)
	for range 4 {
		started.Add(1)
		go func() {
			n := 0
			started.Done()
			for {
				select {
				case <-stop:
					admitted <- n
					return
				default:
				}
				if h, err := b.reserve(context.Background(), state, "alice", uid, 4096, -1); err == nil {
					n++
					b.release(h)
				}
			}
		}()
	}
	started.Wait()
	lost := 0
	for i := range 2000 {
		if b.resize(t.Context(), state, "alice", hold, int64(4096+i)) != nil {
			lost++
		}
	}
	close(stop)
	total := 0
	for range 4 {
		total += <-admitted
	}
	if total == 0 || lost != 0 {
		t.Fatalf("2000 widenings: %d other calls admitted beside the first (want some), %d widenings of the first refused", total, lost)
	}
	if got, _ := b.book.Get(hold); got != archiveReserve(4096+1999, 4096) {
		t.Fatalf("the widened hold is %+v", got)
	}
	b.release(hold)
	if b.held != (archiveUsage{}) || b.book.Len() != 0 {
		t.Fatalf("holds left: %+v %d", b.held, b.book.Len())
	}
}

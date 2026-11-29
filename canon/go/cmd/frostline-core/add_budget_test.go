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
	hold := take(t)(budget.reserve(t.Context(), state, "alice", 1000, 4096))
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
// a hold by its caller's uid alone. A second add of the same caller could take the hold in the gap, and then the first add's
// own release freed the second's, so any number of adds unpacked against one hold. A handle ends only its own hold.
func TestTwoAddsOfOneCallerNeverEndEachOthersHold(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	free := archiveUsage{bytes: 1 << 50, inodes: 1 << 40}
	b := &archiveBudget{probe: func(string) (archiveUsage, uint64, error) { return free, 4096, nil }}
	const uid = 1000
	ctx := t.Context()
	// live is what the live holds were asked for, by the formula: the book must hold exactly that, whatever else ran.
	live := map[uint64]int64{}
	check := func(when string) {
		t.Helper()
		var want archiveUsage
		for _, size := range live {
			want = want.plus(archiveReserve(uint64(size), 4096)) //nolint:gosec // test sizes
		}
		if b.held != want {
			t.Fatalf("%s: the budget holds %+v for live holds that need %+v", when, b.held, want)
		}
	}
	a := take(t)(b.reserve(ctx, state, "alice", uid, 4096))
	live[a] = 4096
	if _, err := b.reserve(ctx, state, "alice", uid, 4096); err == nil {
		t.Fatal("a second add of a caller was admitted while the first held")
	}
	if _, err := b.reservePush(ctx, state, "alice", uid, 1, 1, 0, false); err == nil {
		t.Fatal("a push of a caller was admitted while an add held")
	}
	must(t, b.resize(ctx, state, "alice", a, 3<<30))
	live[a] = 3 << 30
	check("A widened")
	b.release(a) // A ends: B may now take the room
	delete(live, a)
	check("A ended")
	next := take(t)(b.reserve(ctx, state, "alice", uid, 4096))
	live[next] = 4096
	if next == a {
		t.Fatalf("two holds share the handle %d", a)
	}
	// A's late calls: a second release, and a late widening, reach nothing of the later hold and make no hold of their own.
	b.release(a)
	if err := b.resize(ctx, state, "alice", a, 3<<30); !errors.Is(err, errArchiveInput) {
		t.Fatalf("a hold that ended was widened: %v", err)
	}
	check("A's late calls")
	if _, err := b.reserve(ctx, state, "alice", uid, 4096); err == nil {
		t.Fatal("a third add was admitted: an earlier add's late release freed the later one's hold")
	}
	must(t, b.resize(ctx, state, "alice", next, 3<<30))
	live[next] = 3 << 30
	check("B widened")
	b.release(next)
	delete(live, next)
	check("B ended")
	push := take(t)(b.reservePush(ctx, state, "alice", uid, 1, 1, 0, false)) // a push's hold is not an add's to free or widen
	b.release(next)
	if err := b.resize(ctx, state, "alice", next, 1<<20); err == nil {
		t.Fatal("an add widened the hold of a push")
	}
	if !b.book.Busy(uid) {
		t.Fatal("an add's late release freed a push's hold")
	}
	b.release(push)
	if b.held != (archiveUsage{}) || b.book.Len() != 0 {
		t.Fatalf("holds left: %+v %d", b.held, b.book.Len())
	}
}

// One add widens its hold again and again while the same caller starts more adds: no second add is ever admitted in a gap, and
// no widening is ever refused for it (the review's run: 10 gaps in 2,000 widenings).
func TestAHoldIsNeverFreeBetweenItsWidenings(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	free := archiveUsage{bytes: 1 << 50, inodes: 1 << 40}
	b := &archiveBudget{probe: func(string) (archiveUsage, uint64, error) { return free, 4096, nil }}
	const uid = 1000
	hold := take(t)(b.reserve(t.Context(), state, "alice", uid, 4096))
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
				if h, err := b.reserve(context.Background(), state, "alice", uid, 4096); err == nil {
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
	if total != 0 || lost != 0 {
		t.Fatalf("2000 widenings: %d second adds admitted while the first was live, %d widenings of the first refused", total, lost)
	}
	b.release(hold)
	if b.held != (archiveUsage{}) {
		t.Fatalf("holds left: %+v", b.held)
	}
}

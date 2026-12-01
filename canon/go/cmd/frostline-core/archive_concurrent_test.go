package main

import (
	"context"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"

	"frostline/adapters/pyruntime"
	"frostline/adapters/workspace/workspacetest"
	"frostline/api/wire"
)

// roomyBudget is a budget whose volume has room to spare and whose caller share is small (testUIDBytes, 20 MiB), so a test fills
// a share with a few hundred small holds. The box holds four shares.
func roomyBudget() *archiveBudget {
	return &archiveBudget{uidLimit: testUIDBytes, probe: func(string) (archiveUsage, uint64, error) {
		return archiveUsage{bytes: archiveBoxBytes * 2, inodes: archiveBoxInodes * 2}, 4096, nil
	}}
}

// holdsPerShare is how many holds of each bytes fill a share of roomyBudget.
func holdsPerShare(each uint64) int { return int(testUIDBytes / each) } //nolint:gosec // a few hundred

// A caller's calls reserve their own room side by side. Many goroutines of one caller reserve at once: the budget admits exactly
// as many as fit in the caller's share, whatever the order, never holds more than the share, and refuses the rest with the share's
// refusal. Every hold has its own handle, and ending them all gives everything back.
func TestConcurrentReservationsOfOneCallerFillItsShareExactly(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	b := roomyBudget()
	each := archiveReserve(512, 4096)
	want := holdsPerShare(each.bytes) // inodes: 48 each, far under the share's 200000
	const calls = 400
	var mu sync.Mutex
	handles := map[uint64]bool{}
	var refused atomic.Int32
	var start, done sync.WaitGroup
	start.Add(1)
	for range calls {
		done.Add(1)
		go func() {
			defer done.Done()
			start.Wait()
			h, err := b.reserve(context.Background(), state, "alice", 1000, 512, -1)
			if err != nil {
				if !errors.Is(err, errArchiveSpace) {
					t.Errorf("refused for another reason: %v", err)
				}
				refused.Add(1)
				return
			}
			mu.Lock()
			defer mu.Unlock()
			if handles[h] {
				t.Errorf("two holds share the handle %d", h)
			}
			handles[h] = true
		}()
	}
	start.Done()
	done.Wait()
	if len(handles) != want || int(refused.Load()) != calls-want {
		t.Fatalf("admitted %d, refused %d of %d; the share holds exactly %d", len(handles), refused.Load(), calls, want)
	}
	if b.book.Count(1000) != want || b.held.bytes/each.bytes != uint64(len(handles)) || b.held.bytes > testUIDBytes {
		t.Fatalf("the book holds %d for %+v, share %d", b.book.Count(1000), b.held, uint64(testUIDBytes))
	}
	for h := range handles {
		b.release(h)
	}
	if b.held != (archiveUsage{}) || b.book.Len() != 0 {
		t.Fatalf("holds left: %+v %d", b.held, b.book.Len())
	}
}

// What a refusal says: when the caller's other calls take the room, it names how many and how much, and tells the caller to wait
// for them. A call that is the biggest part of the room is told to send less instead.
func TestARefusalNamesTheCallersOtherCallsInProgress(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	b := roomyBudget()
	ctx := t.Context()
	fill := holdsPerShare(archiveReserve(512, 4096).bytes) - 1
	for range fill {
		take(t)(b.reserve(ctx, state, "alice", 1000, 512, -1))
	}
	_, err := b.reserve(ctx, state, "alice", 1000, 4096, -1)
	if !errors.Is(err, errArchiveSpace) {
		t.Fatalf("a call past the share: %v", err)
	}
	for _, want := range []string{"your account would hold more than its", "your " + strconv.Itoa(fill) + " other calls in progress", "this call",
		"wait for your calls in progress to end"} {
		if !strings.Contains(err.Error(), want) {
			t.Errorf("the refusal does not say %q: %v", want, err)
		}
	}
	// One other call: singular, and the refused call's own room is named apart.
	b2 := &archiveBudget{uidLimit: 1 << 30, probe: b.probe}
	take(t)(b2.reserve(ctx, state, "alice", 1000, 200<<20, -1))
	_, err = b2.reserve(ctx, state, "alice", 1000, 200<<20, -1)
	if !errors.Is(err, errArchiveSpace) || !strings.Contains(err.Error(), "your other call in progress") || !strings.Contains(err.Error(), "this call") {
		t.Fatalf("one other call is not named: %v", err)
	}
}

// A member cannot take another's room: one caller filling its whole share leaves every other caller's share whole, a handle of
// hers never ends or widens his hold, and only the box's own limit (four shares) stops a fifth caller.
func TestOneMemberFillingItsShareLeavesAnothersWhole(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	b := roomyBudget()
	ctx := t.Context()
	perShare := holdsPerShare(archiveReserve(512, 4096).bytes)
	alice, bob := make([]uint64, 0, perShare), make([]uint64, 0, perShare)
	for range perShare {
		alice = append(alice, take(t)(b.reserve(ctx, state, "alice", 1000, 512, -1)))
	}
	if _, err := b.reserve(ctx, state, "alice", 1000, 512, -1); !errors.Is(err, errArchiveSpace) {
		t.Fatalf("alice's share did not fill: %v", err)
	}
	// Alice's room is not Bob's: his calls are admitted up to his own share, and he is told nothing of hers.
	for range perShare {
		bob = append(bob, take(t)(b.reserve(ctx, state, "bob", 1001, 512, -1)))
	}
	if _, err := b.reserve(ctx, state, "bob", 1001, 512, -1); !errors.Is(err, errArchiveSpace) || strings.Contains(err.Error(), "alice") {
		t.Fatalf("bob's refusal: %v", err)
	}
	// Alice ends a hold, twice, and widens it late: it reaches nothing of Bob's, and her own share is hers again.
	b.release(alice[0])
	b.release(alice[0])
	if err := b.resize(ctx, state, "alice", alice[0], 1<<20); !errors.Is(err, errArchiveInput) {
		t.Fatalf("an ended hold was widened: %v", err)
	}
	if b.book.Count(1001) != perShare || b.book.Count(1000) != perShare-1 {
		t.Fatalf("bob holds %d, alice %d: alice's late calls reached across", b.book.Count(1001), b.book.Count(1000))
	}
	for _, h := range bob {
		if _, live := b.book.Get(h); !live {
			t.Fatal("alice's handle ended a hold of bob's")
		}
	}
	take(t)(b.reserve(ctx, state, "alice", 1000, 512, -1))
	// The box: two more members fill their shares; the fourth share is the box's last, a fifth member's first call is refused.
	for i, uid := range []uint32{1002, 1003} {
		for range perShare {
			take(t)(b.reserve(ctx, state, "m"+strconv.Itoa(i), uid, 512, -1))
		}
	}
	if _, err := b.reserve(ctx, state, "eve", 1004, 512, -1); !errors.Is(err, errArchiveSpace) || !strings.Contains(err.Error(), "everything installed and staged on this box would pass") {
		t.Fatalf("a fifth member on a full box: %v", err)
	}
}

// Calls that count their entries before they write (a test's archives) hold what their own folders take until then, so many of
// one account start at once on the real limits however big their products are; each is widened to its counted entries, a widening
// is judged against the others' holds, and the account is refused only when the sum would pass its share.
func TestConcurrentCountedCallsOfOneAccountAreNotRefusedForTheWorstCase(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	free := archiveUsage{bytes: archiveBoxBytes * 2, inodes: archiveBoxInodes * 2}
	b := &archiveBudget{probe: func(string) (archiveUsage, uint64, error) { return free, 4096, nil }}
	const size, calls = 1 << 30, 8 // 1 GiB of products: the worst case is 50,016 inodes each, 400,128 for eight
	handles := make([]uint64, calls)
	var wg sync.WaitGroup
	var refused atomic.Int32
	for i := range calls {
		wg.Add(1)
		go func() {
			defer wg.Done()
			h, err := b.reserve(context.Background(), state, "alice", 1000, size, 10)
			if err != nil {
				refused.Add(1)
				t.Errorf("call %d refused at its start: %v", i, err)
				return
			}
			handles[i] = h
		}()
	}
	wg.Wait()
	if refused.Load() != 0 || b.book.Count(1000) != calls {
		t.Fatalf("%d refused, %d holds", refused.Load(), b.book.Count(1000))
	}
	// Each counts its archive: 30,000 entries of 1 GiB hold 2 GiB and 30,000 inodes. Six of them are 180,000 inodes and fit; the
	// seventh would be 210,000, past the account's 200,000, and is refused with the others' holds named and left as it was.
	var widened int
	for _, h := range handles {
		if err := b.fit(t.Context(), state, "alice", h, size, 30000); err != nil {
			if !errors.Is(err, errArchiveSpace) || !strings.Contains(err.Error(), "your 7 other calls in progress") {
				t.Fatalf("a widening refused for the wrong reason: %v", err)
			}
			continue
		}
		widened++
	}
	if widened != 6 {
		t.Fatalf("%d widenings admitted, want 6 of 200,000 inodes", widened)
	}
	var inodes uint64
	for _, h := range handles {
		got, _ := b.book.Get(h)
		inodes += got.inodes
	}
	if inodes != b.held.inodes || inodes > archiveUIDInodes {
		t.Fatalf("the holds are %d inodes, the budget %d, the share %d", inodes, b.held.inodes, archiveUIDInodes)
	}
	for _, h := range handles {
		b.release(h)
	}
	if b.held != (archiveUsage{}) || b.book.Len() != 0 {
		t.Fatalf("holds left: %+v %d", b.held, b.book.Len())
	}
}

// A call's room is returned however the call ends: it finishes, it fails, it is killed, or its handler panics. Nothing but the
// call's own handle gives it back, and a call that cannot clean up its staged folder keeps its room (the folder is still on disk).
func TestACallsRoomIsReturnedHoweverItEnds(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	b := roomyBudget()
	ctx := t.Context()
	// Three calls of one caller; the middle one panics, and its deferred release still runs.
	first := take(t)(b.reserve(ctx, state, "alice", 1000, 512, -1))
	func() {
		defer func() { _ = recover() }()
		hold := take(t)(b.reserve(ctx, state, "alice", 1000, 512, -1))
		defer b.release(hold)
		panic("the handler failed")
	}()
	third := take(t)(b.reserve(ctx, state, "alice", 1000, 512, -1))
	if b.book.Count(1000) != 2 || b.held != archiveReserve(512, 4096).plus(archiveReserve(512, 4096)) {
		t.Fatalf("the panic left %+v for %d holds", b.held, b.book.Count(1000))
	}
	b.release(first)
	b.release(third)
	if b.held != (archiveUsage{}) || b.book.Len() != 0 {
		t.Fatalf("holds left: %+v %d", b.held, b.book.Len())
	}
}

// A core that stops with calls in progress loses its ledger with the process; the next core starts with none and sweeps what the
// calls had staged, so none of the dead calls' room is held against the caller afterwards.
func TestACoreRestartGivesBackWhatTheStoppedCoreHeld(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	old := roomyBudget()
	ctx := t.Context()
	for range 3 {
		take(t)(old.reserve(ctx, state, "alice", 1000, 512, -1))
	}
	for _, dir := range []string{
		filepath.Join(state, "core-io", "archive-1"), filepath.Join(state, "core-io", "test-2"),
		filepath.Join(state, "device-io", "test-3", "same-0"),
	} {
		must(t, os.MkdirAll(dir, 0o700))
		must(t, os.WriteFile(filepath.Join(dir, "staged"), make([]byte, 4096), 0o600))
	}
	// The core is replaced: a new budget has no holds, and the sweep at start removes the staged folders.
	fresh := roomyBudget()
	must(t, sweepPrivateIO(state, nil))
	for _, dir := range []string{filepath.Join(state, "core-io", "archive-1"), filepath.Join(state, "core-io", "test-2"), filepath.Join(state, "device-io", "test-3")} {
		if _, err := os.Lstat(dir); !errors.Is(err, os.ErrNotExist) {
			t.Fatalf("the sweep left %s: %v", dir, err)
		}
	}
	each := archiveReserve(512, 4096).bytes
	for range holdsPerShare(each) {
		take(t)(fresh.reserve(ctx, state, "alice", 1000, 512, -1))
	}
	if fresh.book.Count(1000) != holdsPerShare(each) {
		t.Fatalf("the restarted core admits %d of alice's calls", fresh.book.Count(1000))
	}
}

// Through the bridge: a killed installer ends the `add`, and its room goes back with it, beside another call of the caller that
// holds its own.
func TestAKilledAddGivesBackOnlyItsOwnRoom(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	script := filepath.Join(state, "frostline")
	must(t, writeExec(script, []byte("#!/bin/sh\nkill -KILL $$\n"), 0o600))
	must(t, os.Chmod(script, 0o700)) //nolint:gosec // private test executable
	b := legacyBridge{procRoot: workspacetest.HostProc(t), r: &pyruntime.Runner{State: state, Wrapper: script}}
	b.archives.probe = roomyBudget().probe
	ctx := t.Context()
	other := take(t)(b.archives.reserve(ctx, state, "alice", 1000, 4096, -1)) // a test of the caller, still running
	path := filepath.Join(state, "input.tar")
	must(t, os.WriteFile(path, make([]byte, 512), 0o600))
	source, err := os.Open(path) //nolint:gosec // test input
	must(t, err)
	defer func() { _ = source.Close() }()
	c := archiveTestCall(t, source, io.Discard, io.Discard)
	c.Principal.UID, c.Principal.Account = 1000, "alice"
	c.InputKind = wire.FDInDir
	if out := b.Run(ctx, c); !out.Started || out.Code != 137 {
		t.Fatalf("the installer did not die: %+v", out)
	}
	if got, ok := b.archives.book.Get(other); !ok || got != archiveReserve(4096, 4096) || b.archives.book.Count(1000) != 1 || b.archives.held != got {
		t.Fatalf("the killed add left %+v (%d holds); the other call's hold is %+v %v", b.archives.held, b.archives.book.Count(1000), got, ok)
	}
	b.archives.release(other)
}

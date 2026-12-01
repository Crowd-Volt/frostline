package lockwait_test

import (
	"context"
	"errors"
	"fmt"
	"os"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/internal/lockwait"
)

func open(t *testing.T, path string) *os.File {
	t.Helper()
	file, err := os.OpenFile(path, os.O_RDWR|os.O_CREATE, 0o600) // #nosec G304 -- a test's own temporary file
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = file.Close() })
	return file
}

func TestLockIsWokenWhenTheHolderLetsGo(t *testing.T) {
	path := t.TempDir() + "/lock"
	holder, waiter := open(t, path), open(t, path)
	if err := unix.Flock(int(holder.Fd()), unix.LOCK_EX); err != nil {
		t.Fatal(err)
	}
	won := make(chan error, 1)
	go func() { won <- lockwait.Lock(t.Context(), int(waiter.Fd()), unix.LOCK_EX) }()
	select {
	case err := <-won:
		t.Fatalf("won while the holder holds: %v", err)
	case <-time.After(50 * time.Millisecond):
	}
	_ = holder.Close()
	select {
	case err := <-won:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("not woken by the release")
	}
}

func TestLockEndsWithItsContextAndGivesTheLockBackWhenItsFileCloses(t *testing.T) {
	path := t.TempDir() + "/lock"
	holder, waiter := open(t, path), open(t, path)
	if err := unix.Flock(int(holder.Fd()), unix.LOCK_EX); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(t.Context(), 30*time.Millisecond)
	defer cancel()
	if err := lockwait.Lock(ctx, int(waiter.Fd()), unix.LOCK_EX); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("err %v", err)
	}
	_ = waiter.Close() // the abandoned wait still sits in the kernel
	_ = holder.Close()
	third := open(t, path)
	deadline := time.Now().Add(5 * time.Second)
	for unix.Flock(int(third.Fd()), unix.LOCK_EX|unix.LOCK_NB) != nil {
		if time.Now().After(deadline) {
			t.Fatal("the abandoned wait kept the lock")
		}
		time.Sleep(time.Millisecond)
	}
}

// A lock that is held for ever cannot collect threads: the waits that give up stay in the kernel, and past the limit a new wait is
// refused at once.
func TestWaitsStuckOnOneLockAreBounded(t *testing.T) {
	t.Cleanup(func() { drained(t) })
	path := t.TempDir() + "/lock"
	holder := open(t, path)
	if err := unix.Flock(int(holder.Fd()), unix.LOCK_EX); err != nil {
		t.Fatal(err)
	}
	var files []*os.File
	busy := 0
	for range 3 * 4 {
		f := open(t, path)
		files = append(files, f)
		ctx, cancel := context.WithTimeout(t.Context(), 5*time.Millisecond)
		err := lockwait.Lock(ctx, int(f.Fd()), unix.LOCK_EX)
		cancel()
		if errors.Is(err, lockwait.ErrBusy) {
			busy++
		}
	}
	if busy == 0 || busy > 3*4-1 {
		t.Fatalf("%d of %d waits were refused as busy", busy, 3*4)
	}
	_ = holder.Close() // the stuck waits are granted and let go again
	for _, f := range files {
		_ = f.Close()
	}
	deadline := time.Now().Add(5 * time.Second)
	for {
		fresh := open(t, path)
		err := lockwait.Lock(t.Context(), int(fresh.Fd()), unix.LOCK_EX)
		if err == nil {
			return
		}
		if !errors.Is(err, lockwait.ErrBusy) || time.Now().After(deadline) {
			t.Fatalf("after the holder left: %v", err)
		}
		time.Sleep(10 * time.Millisecond)
	}
}

// A member who piles up stuck waits on their own files uses up their own budget, and never the lock of a file nobody holds.
func TestAFreeLockIsNeverRefusedWhateverIsStuck(t *testing.T) {
	dir := t.TempDir()
	held := make([]*os.File, 0, 6)
	var waiters []*os.File // a granted wait keeps the lock on its file description, which the test's file shares: closing them ends the chain
	for i := range 6 {
		holder := open(t, fmt.Sprintf("%s/held%d", dir, i))
		if err := unix.Flock(int(holder.Fd()), unix.LOCK_EX); err != nil {
			t.Fatal(err)
		}
		held = append(held, holder)
		for range 4 {
			f := open(t, holder.Name())
			waiters = append(waiters, f)
			ctx, cancel := context.WithTimeout(t.Context(), 3*time.Millisecond)
			_ = lockwait.Lock(ctx, int(f.Fd()), unix.LOCK_EX)
			cancel()
		}
	}
	// the owner's budget is spent: a held lock is refused at once ...
	f := open(t, held[5].Name())
	if err := lockwait.Lock(t.Context(), int(f.Fd()), unix.LOCK_EX); !errors.Is(err, lockwait.ErrBusy) {
		t.Fatalf("a stuck lock with the budget spent: %v", err)
	}
	// ... and a free one is taken at once
	free := open(t, dir+"/free")
	if err := lockwait.Lock(t.Context(), int(free.Fd()), unix.LOCK_EX); err != nil {
		t.Fatalf("a free lock: %v", err)
	}
	for _, h := range held {
		_ = h.Close()
	}
	for _, w := range waiters {
		_ = w.Close()
	}
	drained(t)
}

// drained waits until every given-up wait has been granted and let go: the budget is a process-wide table, and a test that spent
// it must hand it back before the next one (shuffled) starts.
func drained(t *testing.T) {
	t.Helper()
	deadline := time.Now().Add(10 * time.Second)
	for lockwait.Stuck() != 0 {
		if time.Now().After(deadline) {
			t.Fatalf("%d stuck waits never ended", lockwait.Stuck())
		}
		time.Sleep(5 * time.Millisecond)
	}
}

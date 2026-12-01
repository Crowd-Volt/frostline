// Package lockwait waits for an flock without polling it.
//
// A try-lock in a loop (LOCK_NB, sleep, again) looks at the holder every few milliseconds; a blocking flock is woken by the
// kernel the moment the holder lets go. The difficulty is that a blocking flock cannot be cancelled: it holds one operating-system
// thread until the holder lets go, even when its caller has given up. So the wait runs on a duplicate of the descriptor in its own
// goroutine, an abandoned wait gives the lock back as soon as it wins it, and the number of such waits is bounded (ErrBusy) so a
// lock someone can hold for ever cannot use up the process's threads.
package lockwait

import (
	"context"
	"errors"
	"fmt"
	"os"
	"sync"
	"sync/atomic"
	"time"

	"golang.org/x/sys/unix"
)

// Lock takes the flock how (unix.LOCK_SH or unix.LOCK_EX, without LOCK_NB) on fd and returns when it is held, or when ctx ends
// (then ctx's error). After an error the caller must close the file it passed: a wait that was abandoned is still in the kernel
// and gives the lock back when that file's last descriptor closes.
func Lock(ctx context.Context, fd, how int) error {
	dup, err := unix.FcntlInt(uintptr(fd), unix.F_DUPFD_CLOEXEC, 0)
	if err != nil {
		return fmt.Errorf("take the lock: %w", err)
	}
	return wait(ctx, dup, how)
}

// File is Lock on an open file, without disturbing the file's blocking mode.
func File(ctx context.Context, file *os.File, how int) error {
	raw, err := file.SyscallConn()
	if err != nil {
		return fmt.Errorf("take the lock: %w", err)
	}
	dup := -1
	var dupErr error
	if err := raw.Control(func(fd uintptr) { dup, dupErr = unix.FcntlInt(fd, unix.F_DUPFD_CLOEXEC, 0) }); err != nil {
		return fmt.Errorf("take the lock: %w", err)
	}
	if dupErr != nil {
		return fmt.Errorf("take the lock: %w", dupErr)
	}
	return wait(ctx, dup, how)
}

// ErrTimeout is what Within returns when the holder did not let go in time.
var ErrTimeout = errors.New("lockwait: the holder did not let go in time")

// Within is File bounded by a duration: ErrTimeout when it passes, ctx's error when ctx ends first.
func Within(ctx context.Context, file *os.File, how int, within time.Duration) error {
	bounded, cancel := context.WithTimeout(ctx, within)
	defer cancel()
	err := File(bounded, file, how)
	switch {
	case err == nil:
		return nil
	case ctx.Err() != nil:
		return err
	case errors.Is(err, context.DeadlineExceeded):
		return ErrTimeout
	}
	return err
}

// Limits on the blocking flocks that were given up on. A blocked flock holds one operating-system thread until its holder lets go,
// and a wait whose caller gave up is still in the kernel, so a lock that someone else can hold for ever (a member's own file) must
// not be able to collect threads: past these limits a new wait for that lock is refused at once, as busy. (A wait whose caller is
// still waiting is bounded by that caller, and is not counted.)
const (
	maxAbandonedPerFile  = 4
	maxAbandonedPerOwner = 16
)

// ErrBusy means too many waits for this lock (or too many in all) were given up on and are still stuck: the holder has not let go
// for a long time.
var ErrBusy = errors.New("lockwait: the lock is held and waits for it are already stuck")

var abandoned = struct { //nolint:gochecknoglobals // one table for the process: the limit is on its threads
	perFile  map[[2]uint64]int
	perOwner map[uint32]int
	sync.Mutex
}{perFile: map[[2]uint64]int{}, perOwner: map[uint32]int{}}

// lockFile is a file a wait is for: which one, and whose it is (a member's budget is the member's own).
type lockFile struct {
	key   [2]uint64
	owner uint32
}

// fileOf names the file a descriptor is open on, and its owner.
func fileOf(fd int) (lockFile, error) {
	var st unix.Stat_t
	if err := unix.Fstat(fd, &st); err != nil {
		return lockFile{}, fmt.Errorf("take the lock: %w", err)
	}
	return lockFile{key: [2]uint64{uint64(st.Dev), st.Ino}, owner: st.Uid}, nil //nolint:gosec // device and inode numbers
}

// refused says whether too many given-up waits are stuck on this file, or on files of its owner.
func refused(f lockFile) bool {
	abandoned.Lock()
	defer abandoned.Unlock()
	return abandoned.perOwner[f.owner] >= maxAbandonedPerOwner || abandoned.perFile[f.key] >= maxAbandonedPerFile
}

func abandon(f lockFile, by int) {
	abandoned.Lock()
	defer abandoned.Unlock()
	if abandoned.perOwner[f.owner] += by; abandoned.perOwner[f.owner] <= 0 {
		delete(abandoned.perOwner, f.owner)
	}
	if abandoned.perFile[f.key] += by; abandoned.perFile[f.key] <= 0 {
		delete(abandoned.perFile, f.key)
	}
}

// wait takes the flock on dup, which it owns and closes.
func wait(ctx context.Context, dup, how int) error {
	if err := ctx.Err(); err != nil {
		_ = unix.Close(dup)
		return fmt.Errorf("take the lock: %w", err)
	}
	// A lock nobody holds is taken here and now: no goroutine, no thread, and never refused as busy.
	if err := unix.Flock(dup, how|unix.LOCK_NB); err == nil {
		_ = unix.Close(dup)
		return nil
	} else if !errors.Is(err, unix.EWOULDBLOCK) {
		_ = unix.Close(dup)
		return fmt.Errorf("take the lock: %w", err)
	}
	key, err := fileOf(dup)
	if err == nil && refused(key) {
		err = ErrBusy
	}
	if err != nil {
		_ = unix.Close(dup)
		return err
	}
	var state atomic.Int32 // 0 the caller waits, 1 the caller gave up, 2 the flock has returned
	won := make(chan error, 1)
	go func() { // runs on its own descriptor: the caller closing its file cannot hand this flock to a reused number
		err := unix.Flock(dup, how)
		_ = unix.Close(dup) // the lock belongs to the open file, not to this number: closing the duplicate keeps it
		if state.Swap(2) == 1 {
			abandon(key, -1) // a wait that was given up on has ended
		}
		won <- err
	}()
	select {
	case err := <-won:
		if err != nil {
			return fmt.Errorf("take the lock: %w", err)
		}
		return nil
	case <-ctx.Done():
		abandon(key, 1) // counted before the state says so, so the flock's end can never take it off first
		if !state.CompareAndSwap(0, 1) {
			abandon(key, -1) // the flock returned just now: nothing is stuck
		}
		return fmt.Errorf("take the lock: %w", ctx.Err())
	}
}

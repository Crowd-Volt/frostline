package hostfacts

import (
	"context"
	"log/slog"
	"os"
	"sync"
	"sync/atomic"
	"time"

	"frostline/domain/lifecycle"
	"frostline/ports"
)

// A free warm-pool standby waits frozen (STEAL-5 item 5, after x86sim #704's frozen pool members: the idea only, no code taken).
// Once it has been ready for standbyMinAge and then idle for standbyIdleWindow, its launch unit is held in systemd's freezer as `device pause` holds a
// device (Pauser.freezeOutsideFrames: never inside a frame, whose render watchdog would kill the device while it waits). A waiting
// standby then costs no CPU, which the box's measured load (admission's cores and PSI) sees. Every path that needs its processes
// again goes through a session merge that makes the record not free (a claim, an expiry, a stop, a new record), and the merge thaws
// it before it answers (Release); a claim's merge thaws it before it writes, and is refused when the thaw fails.
const (
	standbyIdleWindow = 10 * time.Second
	// standbyMinAge passes before the first idle window: a standby's runner hashes its resource view 20 s after the mount,
	// once (view_cache.py _background_check, about 1.2 CPU-s). Frozen before that, the check runs at the thaw, beside
	// the claim's launch (MEASURED: first frame +0.5 s); frozen after it, a thaw costs about 11 ms of CPU.
	standbyMinAge    = 30 * time.Second
	standbyIdleCores = 0.05 // a window that used less CPU than this share of one CPU is idle
)

var _ ports.StandbyFreezer = (*StandbyFreezer)(nil)

// StandbyFreezer implements ports.StandbyFreezer: one watch per free standby, run in the core.
type StandbyFreezer struct {
	pauser *Pauser
	// still reads the record at key again and says whether it is still a free standby on unit.
	still func(ctx context.Context, key, unit string) bool
	// cpu reads a unit's CPU time so far, or -1 (unitCPU; tests give their own)
	cpu     func(dir string) time.Duration
	watches map[string]*standbyWatch
	window  time.Duration
	minAge  time.Duration
	mu      sync.Mutex
}

type standbyWatch struct {
	cancel context.CancelFunc
	done   chan struct{}
	unit   string
	tried  atomic.Bool // the watch asked systemd to freeze the unit
}

// NewStandbyFreezer is the freezer of the core's own account: it freezes and thaws through pauser's unit folders, and still
// rereads a record (the session store's).
func NewStandbyFreezer(pauser *Pauser, still func(ctx context.Context, key, unit string) bool) *StandbyFreezer {
	return &StandbyFreezer{pauser: pauser, still: still, cpu: unitCPU, window: standbyIdleWindow, minAge: standbyMinAge,
		watches: map[string]*standbyWatch{}}
}

// Watch implements ports.StandbyFreezer: the standby at key on unit is watched until it has been idle for a window, then frozen.
// A second Watch of the same standby is a no-op.
func (f *StandbyFreezer) Watch(key, unit string) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if w := f.watches[key]; w != nil {
		if w.unit == unit {
			return
		}
		w.cancel() // another unit at the same key: the old watch ends by itself, Release thaws what it left
	}
	ctx, cancel := context.WithCancel(context.Background()) //nolint:gosec // the watch outlives the merge that started it; Release ends it
	w := &standbyWatch{unit: unit, cancel: cancel, done: make(chan struct{})}
	f.watches[key] = w
	go f.watch(ctx, key, w)
}

// Release implements ports.StandbyFreezer: the watch of key ends (a freeze in progress finishes first), and unit runs again when
// systemd froze it; an error when it could not be thawed, or systemd does not report it running after the thaw. A fork's hold is
// the fork's to end. The thaw is not cut off by a cancel of ctx: a claimer gone after its write would leave it frozen.
// A standby this freezer has no watch of was watched by someone else: an earlier core (its record went free before this core
// started) or this key's watch before it moved to another unit. Either may have sent a freeze systemd has not applied yet, so
// its thaw is always sent; a thaw of a running unit changes nothing.
func (f *StandbyFreezer) Release(ctx context.Context, key, unit string) error {
	f.mu.Lock()
	w := f.watches[key]
	if w != nil && w.unit == unit {
		delete(f.watches, key)
	}
	f.mu.Unlock()
	tried := true // not ours to know: another watcher may have tried
	if w != nil && w.unit == unit {
		w.cancel()
		<-w.done
		tried = w.tried.Load()
	}
	return f.thaw(context.WithoutCancel(ctx), unit, tried)
}

func (f *StandbyFreezer) watch(ctx context.Context, key string, w *standbyWatch) {
	defer close(w.done)
	name := w.unit + ".service"
	dir := f.pauser.Fork.appSlice(name)
	if sleepCtx(ctx, f.minAge) != nil {
		return
	}
	since, used := time.Now(), f.cpu(dir)
	for {
		if sleepCtx(ctx, f.window) != nil {
			return
		}
		now, cpu := time.Now(), f.cpu(dir)
		if cpu < 0 {
			if _, err := os.Stat(dir); err != nil {
				return // the unit ended
			}
		}
		idle := used >= 0 && cpu >= 0 && (cpu-used).Seconds()/now.Sub(since).Seconds() < standbyIdleCores
		since, used = now, cpu
		if !idle {
			continue
		}
		if !f.still(ctx, key, w.unit) {
			return
		}
		w.tried.Store(true)
		f.freeze(ctx, key, w.unit, dir, name)
		return
	}
}

func (f *StandbyFreezer) freeze(ctx context.Context, key, unit, dir, name string) {
	started := time.Now()
	unlock := lockUnit(dir) // a fork hold's or a pause's check-then-freeze is never between this one's
	err := f.pauser.freezeOutsideFrames(ctx, dir, name)
	unlock()
	if err != nil {
		slog.Info("standby freeze refused", "device", key, "unit", unit, "why", err.Error())
		_ = f.thaw(context.WithoutCancel(ctx), unit, true) // a cancelled or refused freeze leaves it running (thaw logs a failure)
		return
	}
	slog.Info("standby frozen", "device", key, "unit", unit, "ms", time.Since(started).Milliseconds())
	if ctx.Err() != nil || !f.still(ctx, key, unit) { // a claim or a stop came during the freeze (its Release waits for this)
		_ = f.thaw(context.WithoutCancel(ctx), unit, true)
	}
}

// thaw runs unit again when it is held frozen (no-op otherwise, and for a unit that is gone): never a fork's hold. After a
// freeze was asked for (tried), the thaw is always sent: a freeze systemd had been sent can land after the cgroup read (SEC-3471
// F1), and one whose call ran out of pauseWait can land while systemd still reports running or cannot answer (SEC-3471-delta
// D2); systemd orders the thaw after it, and a thaw of a running unit changes nothing. A thaw is confirmed by systemd reporting
// the unit running, or, when systemd cannot say, by the kernel showing it thawed both ways.
func (f *StandbyFreezer) thaw(ctx context.Context, unit string, tried bool) error {
	name := unit + ".service"
	dir := f.pauser.Fork.appSlice(name)
	defer lockUnit(dir)()
	held, err := readFreeze(dir)
	if err != nil {
		if _, serr := os.Stat(dir); serr != nil {
			return nil // the unit ended
		}
		return f.thawFailed(unit, err)
	}
	if heldByFork(dir) {
		return nil
	}
	if held == "0" && !tried {
		return nil
	}
	if err := f.pauser.run(ctx, "thaw", name); err != nil {
		return f.thawFailed(unit, err)
	}
	state := f.pauser.Fork.systemdState(ctx, name)
	if state == systemdRunning {
		return nil
	}
	if now, err := readFreeze(dir); state == systemdUnknown && err == nil && now == "0" && !cgroupFrozen(dir) {
		return nil
	}
	return f.thawFailed(unit, &ports.ErrPause{Why: "systemd did not report the standby's unit running after its thaw (FreezerState " + state + ")"})
}

func (f *StandbyFreezer) thawFailed(unit string, err error) error {
	slog.Warn("standby thaw failed", "unit", unit, "why", err.Error())
	return err
}

// unitCPU is the unit's CPU time so far (cpuUsed: cpu.stat usage_usec), or -1 when it cannot be read.
func unitCPU(dir string) time.Duration {
	usec, err := cpuUsed(dir)
	if err != nil {
		return -1
	}
	return time.Duration(usec) * time.Microsecond
}

// FreeStandbyAt is a StandbyFreezer's `still` over the core's session store: it rereads the record at key and says whether
// it is still the free warm-pool standby on unit (lifecycle.FreeStandby).
func FreeStandbyAt(store interface {
	Session(ctx context.Context, key string) ([]byte, int64, bool, error)
}) func(context.Context, string, string) bool {
	return func(ctx context.Context, key, unit string) bool {
		doc, _, found, err := store.Session(ctx, key)
		if err != nil || !found {
			return false
		}
		got, free := lifecycle.FreeStandby(doc)
		return free && got == unit
	}
}

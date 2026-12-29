package ports

import (
	"context"
	"errors"
	"time"

	"frostline/domain/model"
)

// ForkSource is the running device a fork copies (`fork`): its live app home, held still for the copy, and its clock.
type ForkSource interface {
	// Hold freezes every process of the device's launch unit and answers the live home to copy. The hold ends at Release, or by
	// itself after maxHold: a hold that ended by itself reports intact false, and the copy made under it is torn.
	Hold(ctx context.Context, device model.DeviceID, maxHold time.Duration) (Held, error)
	// Clock is the device's clock as the host reads it: whether a freeze or a frame-step take holds it, and how it maps onto the
	// host's monotonic time (the zero DeviceClock when that is unknown).
	Clock(ctx context.Context, device model.DeviceID) (held bool, clock DeviceClock, err error)
	// Labels are the labels a device shows now, for the landing check (the parent's before the copy, each fork's after its up).
	Labels(ctx context.Context, device model.DeviceID) ([]string, error)
	// Mono is the host's CLOCK_MONOTONIC, the clock DeviceClock maps from.
	Mono() model.MonotonicNS
	// RunEnd is closed when the script run named run (a Code Mode run of the agent session session, "" for none) has ended. An
	// error says no such run is running: its run lock is not held, or its record names another session.
	RunEnd(ctx context.Context, run, session string) (<-chan struct{}, error)
	// FlushPrefs has the device's cfprefsd write the preferences it holds now (cfprefsd otherwise writes on a 10 s tick), and returns
	// once it has, within a few seconds. ErrPrefsNotWritten is its answer that it had nothing to write; any other error is a
	// device that could not be asked. Best effort, not proof: a process of the device can make the answer itself (REVIEW-2034).
	FlushPrefs(ctx context.Context, device model.DeviceID) error
	// Recover thaws every device a hold of an earlier core left frozen (that core ended during the hold), and says how many. A core
	// calls it as it starts.
	Recover(ctx context.Context) (int, error)
}

// Held is one hold of a running device.
type Held interface {
	// Home is the device's live app home, read through the device's own mount namespace while the hold lasts.
	Home() string
	// Release thaws the device. It is safe to call more than once and from a deferred call; the first call answers.
	Release() (held time.Duration, intact bool, err error)
}

// ErrPrefsNotWritten means the device's preferences flusher answered that it wrote nothing: it never saw cfprefsd's synchronizer,
// or it had no memory. On the pinned runtime cfprefsd makes its synchronizer at the first changed preference, so this is the usual
// answer of a device where none has changed since it started (MEASURED: the first seconds of a boot, a relaunch that changed
// nothing); a runtime that made it before the flusher could see it would answer the same, which is why it is not success.
var ErrPrefsNotWritten = errors.New("nothing written: no synchronizer seen (usual when no preference has changed since cfprefsd started)")

// ErrForkSource is a device that cannot be held for a fork: not running, or its launch unit or live home cannot be found.
type ErrForkSource struct {
	Why string
	// Gone says that the device's launch unit does not exist any more: no process of it is left.
	Gone bool
}

func (e *ErrForkSource) Error() string { return e.Why }

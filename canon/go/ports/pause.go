package ports

import (
	"context"

	"frostline/domain/model"
)

// DevicePauser pauses and resumes a device: every process of its launch unit stops where it is and starts again where it stopped
// (systemd's freezer). Memory stays charged and the session's bound keeps running.
type DevicePauser interface {
	// Pause freezes the device's unit; already says it was paused before the call. It never leaves the unit frozen while one of
	// its processes holds a timer that would kill it (DisplayHost's render watchdog, armed for each frame): such a freeze is
	// undone and made again after the frame, and a device that is mid-frame at every try is left running and refused.
	Pause(ctx context.Context, device model.DeviceID) (already bool, err error)
	// Resume thaws the device's unit, once a fork that is copying the device has let go of it; already says it was not paused.
	Resume(ctx context.Context, device model.DeviceID) (already bool, err error)
	// Paused says whether the device's unit is paused now. A device with no running unit is not paused.
	Paused(ctx context.Context, device model.DeviceID) (bool, error)
}

// ErrPause is why a device cannot be paused or resumed now, in words for the caller. Acted says the freeze or thaw was sent
// before it failed: the device may be paused, or half-way. Gone says that the device's launch unit does not exist any more: nothing of it
// can stand still.
type ErrPause struct {
	Why   string
	Acted bool
	Gone  bool
}

func (e *ErrPause) Error() string { return e.Why }

// StandbyFreezer holds a free warm-pool standby still while it waits (hostfacts.StandbyFreezer). The session store's merge
// drives it: Watch once a record is a free standby (lifecycle.FreeStandby), Release once it is not (claimed, expiring, asked to
// stop, replaced). Release returns only when the standby's unit runs again, so what the merge's writer does next (a claim's
// request, an expiry's marker) reaches running processes; an error when it could not be thawed (a claim is then refused).
type StandbyFreezer interface {
	Watch(key, unit string)
	Release(ctx context.Context, key, unit string) error
}

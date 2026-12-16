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
	// Resume thaws the device's unit; already says it was not paused.
	Resume(ctx context.Context, device model.DeviceID) (already bool, err error)
	// Paused says whether the device's unit is paused now. A device with no running unit is not paused.
	Paused(ctx context.Context, device model.DeviceID) (bool, error)
}

// ErrPause is why a device cannot be paused or resumed now, in words for the caller. Acted says the freeze or thaw was sent
// before it failed: the device may be paused, or half-way.
type ErrPause struct {
	Why   string
	Acted bool
}

func (e *ErrPause) Error() string { return e.Why }

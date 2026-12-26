package hostfacts

import (
	"context"
	"fmt"

	"frostline/adapters/pyruntime"
	"frostline/domain/model"
	"frostline/ports"
)

// OpenClock opens the clock control of a device. It reads the session record and hands the runtime adapter the launch's control
// folder; it does not ask the device's observer, which cannot answer while a freeze holds the clock. The device's frames folder
// is the guest's: whether it holds display.step is read here, through the guest adapter.
func OpenClock(state string, uid uint32, owners StateBook) ports.ClockOpener {
	return func(ctx context.Context, device model.DeviceID, w ports.Waiter) (ports.ClockControl, error) {
		session, err := ReadControlSession(ctx, state, uid, device, owners)
		if err != nil {
			return nil, ClassifyRead(err)
		}
		displayStep := func(ctx context.Context) (bool, error) {
			dir, err := OpenFrames(ctx, state, uid, &session)
			if err != nil {
				return false, fmt.Errorf("pin the frames folder: %w", err)
			}
			defer func() { _ = dir.Close() }()
			ok, err := dir.Exists(ctx, "display.step")
			if err != nil {
				return false, fmt.Errorf("look for display.step: %w", err)
			}
			return ok, nil
		}
		return pyruntime.NewClock(pyruntime.NewFolder(session.Control(uid), displayStep), w, string(device)), nil
	}
}

// HeldClock says a frame-step take or a freeze holds the session's device clock now, and which (see ports.ClockReads).
func HeldClock(session *ControlSession, uid uint32) (ports.Hold, bool) {
	return pyruntime.ClockReads{}.Held(session.Control(uid))
}

// DeviceClock is how the session's device clock maps onto the host's now (see ports.ClockReads).
func DeviceClock(session *ControlSession, uid uint32) ports.DeviceClock {
	return pyruntime.ClockReads{}.Map(session.Control(uid))
}

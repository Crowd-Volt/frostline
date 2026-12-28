package hostfacts

import (
	"context"

	"frostline/domain/model"
)

// heldPage is there while the display of a device stands: DisplayHost looks after its own clock, writes the page when it could not start
// it again, and takes it away when it goes (host_scene.m, clock-guard).
const heldPage = "display-held"

// DisplayHeld says that a device's display draws nothing at all, though its app may go on and answer. The frames folder is guest-writable:
// a forged page does no more than make `status` name a device stalled. A folder that cannot be read says nothing.
func DisplayHeld(state string, uid uint32, owners StateBook) func(context.Context, string) bool {
	return func(ctx context.Context, device string) bool {
		session, err := ReadControlSession(ctx, state, uid, model.DeviceID(device), owners)
		if err != nil {
			return false
		}
		return displayHeld(ctx, state, uid, &session)
	}
}

func displayHeld(ctx context.Context, state string, uid uint32, session *ControlSession) bool {
	dir, err := OpenFrames(ctx, state, uid, session)
	if err != nil {
		return false
	}
	defer func() { _ = dir.Close() }()
	held, err := dir.Exists(ctx, heldPage)
	return err == nil && held
}

package hostfacts

import (
	"context"
	"time"

	"frostline/adapters/pyruntime"
	"frostline/domain/model"
)

// wakeWait is the most a relaunch waits for the control folder's lock to leave its word: the word saves less than that.
const wakeWait = 50 * time.Millisecond

// WakeRunner brings back a device's parked runner before a relaunch asks it for something (see pyruntime.WakeRunner). It is a head
// start and no more: a device without a record, or a word that could not be left, costs the relaunch what waking the runner takes.
func WakeRunner(state string, uid uint32, owners StateBook) func(ctx context.Context, device string) {
	return func(ctx context.Context, device string) {
		session, err := ReadControlSession(ctx, state, uid, model.DeviceID(device), owners)
		if err != nil {
			return
		}
		ctx, cancel := context.WithTimeout(ctx, wakeWait)
		defer cancel()
		_, _ = pyruntime.WakeRunner(ctx, session.Control(uid))
	}
}

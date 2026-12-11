package hostfacts

import (
	"context"
	"errors"
)

// RetargetInput rewrites the context counter the device's input plans are addressed with (STATE/context-SESSION.n, the
// resident's and the Python tap's): the launch reads it once, and after a return to the foreground the app draws in a new
// CAContext. It is written under the device's input lock, which the plan writers hold while they read it.
func (o observer) RetargetInput(ctx context.Context, contextID uint32) error {
	if contextID == 0 {
		return errors.New("no window context")
	}
	session := &o.session.session
	lock, err := LockRefInput(ctx, session, o.session.device)
	if err != nil {
		return err
	}
	defer func() { _ = lock.Close() }()
	dir, err := openDeviceState(session.Endpoint.Root, session.Endpoint.UID, o.session.device)
	if err != nil {
		return err
	}
	defer func() { _ = dir.Close() }()
	return writeCounter(dir, "context-"+string(session.ID)+".n", int64(contextID))
}

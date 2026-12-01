package lifecycleverbs

import (
	"context"
	"errors"
	"fmt"

	"frostline/api/wire"
	"frostline/service"
	"frostline/service/authz"
)

// gate is snapshot's late gate (service.ReadHanded: the stage hands the read gate to the handler). It is applied before the step is
// asked; the step's own checks are not the core's.
//
// The thread snapshot (no action) reads the session: authz.ReadDenial for the device and the owner of its session's run
// (frostline_core.require_read). The actions change or list saved data: the rule for a change of the named device
// (frostline_users.device_check: another's device is refused, an admin with --force excepted), and from a Code Mode run the read
// gate too, so a foreign run on the caller's own device is refused. A call that needs the read gate and names no device reads the
// caller's default device, and the step runs on the device that was judged.
//
// nil lets the call through; a refusal is an *authz.Denial; any other error is a record that could not be read.
func (h *Snapshot) gate(ctx context.Context, c *service.Request, action string, force bool) error {
	caller := c.Authz()
	if !caller.Team {
		return nil
	}
	if action != "" {
		request := &authz.Request{Verb: "snapshot", Sub: action, Device: string(c.Device), Force: force, RunOwnerOnly: c.RunOwnerOnly}
		if denied, ok := authz.Decide(caller, request, h.Facts).(authz.Denied); ok {
			return denied.Denial
		}
		if !c.RunOwnerOnly {
			return nil
		}
	}
	if caller.Account == "" { // root and the service read every device, but not from a Code Mode run (see authz.ReadDenial)
		return gateError(authz.ReadDenial(caller, authz.StatusSubject{}, c.RunOwnerOnly, h.Facts))
	}
	device := string(c.Device)
	if device == "" {
		device = authz.DefaultDevice(caller.Account, h.Facts)
	}
	if c.Reads == nil {
		return errors.New("no read gate")
	}
	access := c.Reads.Check(ctx, c, device)
	if access.Err != nil {
		return fmt.Errorf("read session: %w", access.Err)
	}
	if access.Denial != nil {
		return access.Denial
	}
	c.Device = wire.DeviceID(device)
	return nil
}

// gateError is a verdict as an error: no denial is no error, never an error that holds a nil denial.
func gateError(d *authz.Denial) error {
	if d == nil {
		return nil
	}
	return d
}

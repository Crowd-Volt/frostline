package main

import (
	"context"
	"errors"
	"fmt"
	"os"

	"frostline/adapters/hostfacts"
	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/service"
	"frostline/service/authz"
)

// readGated runs a late-gated device read (look, screenshot) behind the read gate Python applies before it looks at the
// session (frostline_core.live_session: frostline_users.code_read_denial), which authz.ReadDenial reproduces. The
// service's own authorization defers these verbs to the handler because the answer depends on the session's run owner,
// which only the host's records say.
//
// A caller outside a team box reads every device, and so do root and the service account, except from a Code Mode run.
// A member or admin account on a team box reads its own devices, its own default device when nothing owns it yet, and
// the runs it owns. A call that names no device reads the caller's default device, so the wrapper resolves it before
// the verb runs.
func readGated(d statusDeps, verb string, next service.Handler) service.Handler {
	return func(ctx context.Context, c *service.Request) (service.Reply, error) {
		caller := authz.Caller{Team: c.Team}
		if c.Principal.Role == principal.RoleAdmin || c.Principal.Role == principal.RoleMember {
			caller.Account = c.Principal.Account
		}
		if !caller.Team {
			return next(ctx, c)
		}
		if caller.Account == "" {
			// Root and the service read every device, but not from a Code Mode run (see authz.ReadDenial).
			if denial := authz.ReadDenial(caller, authz.StatusSubject{}, c.RunOwnerOnly, d.facts); denial != nil {
				return readDenied(c, verb, denial), nil
			}
			return next(ctx, c)
		}
		device := string(c.Device)
		if device == "" {
			device = authz.DefaultDevice(caller.Account, d.facts)
		}
		sess, err := d.session(ctx, device, caller.Account)
		subject := authz.StatusSubject{Device: device}
		switch {
		case err == nil:
			subject.HasSession, subject.RunOwner = true, sess.Owner
		case errors.Is(err, hostfacts.ErrStatusOwner):
			subject.HasSession = true // another member's run, or one with no owner record: the gate refuses it
		case errors.Is(err, os.ErrNotExist):
		default:
			return renderObservationFailure(c, observeError(wire.CodeDeviceFailure,
				"the device's session record could not be read; nothing was done", 20)), nil
		}
		if denial := authz.ReadDenial(caller, subject, c.RunOwnerOnly, d.facts); denial != nil {
			return readDenied(c, verb, denial), nil
		}
		c.Device = wire.DeviceID(device)
		return next(ctx, c)
	}
}

// readDenied answers as frostline_core's Fail('permission', ...) does, on the error stream as the server's own refusals are.
func readDenied(c *service.Request, verb string, d *authz.Denial) service.Reply {
	data := fmt.Sprintf(`{"ok": false, "cmd": %q, "error": %q, "message": %q}`, verb, d.Class(), d.Message)
	text := "frostline: " + d.Message + "\n"
	if c.Output == wire.OutputJSON {
		text = data + "\n"
	}
	if c.Stderr != nil {
		_, _ = fmt.Fprint(c.Stderr, text)
	}
	return service.Reply{Code: d.ExitCode(), Err: &wire.Error{Code: service.DeniedCode(d), Message: d.Message, Effect: wire.EffectNone, Data: []byte(data)}}
}

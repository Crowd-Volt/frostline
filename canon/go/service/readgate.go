package service

import (
	"context"
	"errors"
	"fmt"
	"os"

	"frostline/api/wire"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/service/authz"
)

// ReadPolicy is how a verb's calls meet the late read gate (frostline_core.require_read: frostline_users.code_read_denial). It is
// declared on the Native, never branched on by name: a verb whose Gate is LateRead must declare one (NewNatives refuses it
// otherwise), and the pipeline's read stage applies it before the handler.
type ReadPolicy uint8

// The read policies. The zero value is not one.
const (
	// ReadUndeclared is a verb that has not declared its read policy.
	ReadUndeclared ReadPolicy = iota
	// ReadRefused is a device read the stage refuses before the handler: look, screenshot, ui-tree, the waits that watch the screen, find,
	// expect, audio, motion, frame and record. The stage reads the caller's device (the caller's default device when the call names
	// none) and the owner of its session's run, refuses what authz.ReadDenial refuses, and hands the handler the device it resolved.
	ReadRefused
	// ReadStatus is status: the stage reads the same record and applies status's own gate (authz.StatusRead), which also has an
	// unclaimed-device answer. It never refuses: the handler words the refusal, with status's own envelope, from Request.Read.
	ReadStatus
	// ReadHanded is a read whose handler asks the same gate (ReadGate.Check) and words the refusal itself: wait polls the record while
	// the session changes, and only the thread snapshot of snapshot's forms is a read of the session (its actions are judged as changes).
	ReadHanded
	// ReadOwn is a read the device's session record does not judge: it lists rows it judges one by one (ps, devices, apps), reads the
	// run folder of a run it resolves (logs, report, autopsy, doctor) or no device at all (version).
	ReadOwn
)

func (p ReadPolicy) String() string {
	switch p {
	case ReadRefused:
		return "refused"
	case ReadStatus:
		return "status"
	case ReadHanded:
		return "handed"
	case ReadOwn:
		return "own"
	case ReadUndeclared:
	}
	return "undeclared"
}

// ReadHost is what the read gate needs of the host: the session of a device ("solo" is the solo one) as an account sees it ("" for
// the service), with the owner of its run. An absent session wraps os.ErrNotExist; another member's run is ports.ErrStatusOwner.
type ReadHost interface {
	Session(ctx context.Context, device, account string) (ports.StatusSession, error)
}

// ReadAccess is what the gate found for one call: the device it judged, the session it read there, and its verdict.
type ReadAccess struct {
	// Err is why the session record could not be read: the gate fails closed on it, and the verb says so in its own words.
	Err error
	// Denial is why authz.ReadDenial refuses the read (nil: allowed). Under ReadStatus it is the refusal of Answer.
	Denial *authz.Denial
	// Subject is what the host's records say about the device.
	Subject authz.StatusSubject
	// Session is the record that was read, when Found.
	Session ports.StatusSession
	// Answer is status's answer (ReadStatus only).
	Answer authz.StatusAnswer
	// Found says a session record was read (the caller's own, or one a service call may see).
	Found bool
}

// ReadGate applies the read gate: one derivation of the device a read means, the record that judges it and the verdict.
type ReadGate struct {
	Host  ReadHost
	Facts authz.Facts
}

var (
	errReadUnreadable = errors.New("the device's session record could not be read")
	errReadNoHost     = errors.New("no read gate host")
)

// Check is the gate for one look at one device: the session the caller may see there and the verdict of authz.ReadDenial. device is
// the device the read means ("solo" for the single session). A caller who is not a member or admin on a team box reads the record as
// the service does.
func (g *ReadGate) Check(ctx context.Context, c *Request, device string) ReadAccess {
	access := g.read(ctx, c, device)
	if access.Err == nil {
		access.Denial = authz.ReadDenial(c.Authz(), access.Subject, c.RunOwnerOnly, g.Facts)
	}
	return access
}

// read is the session of device as the caller sees it, and what it says about who owns the device.
func (g *ReadGate) read(ctx context.Context, c *Request, device string) ReadAccess {
	caller := c.Authz()
	account := ""
	if caller.Team && caller.Account != "" {
		account = caller.Account
	}
	access := ReadAccess{Subject: authz.StatusSubject{Device: device}}
	if g == nil || g.Host == nil {
		access.Err = errReadNoHost
		return access
	}
	sess, err := g.Host.Session(ctx, device, account)
	switch {
	case err == nil:
		access.Found, access.Session = true, sess
		access.Subject.HasSession, access.Subject.RunOwner = true, sess.Owner
	case errors.Is(err, ports.ErrStatusOwner):
		access.Subject.HasSession = true // another member's run, or one with no owner record: the gate refuses it
	case errors.Is(err, os.ErrNotExist):
	default:
		access.Err = fmt.Errorf("%w: %w", errReadUnreadable, err)
	}
	return access
}

// unreadable is the failure for a record the gate could not read: nothing was done.
func unreadable() *Failure {
	return FailCode(wire.CodeDeviceFailure, "the device's session record could not be read; nothing was done")
}

// Admit applies a verb's read policy to one call before its handler. It sets c.Read for the verbs that read it, and for ReadRefused
// it also sets the device a call that named none means, and answers the refusal of a call the gate denies.
func (g *ReadGate) Admit(ctx context.Context, policy ReadPolicy, c *Request) *Reply {
	switch policy {
	case ReadRefused:
		return g.refuse(ctx, c)
	case ReadStatus:
		c.Read = g.status(ctx, c)
	case ReadHanded, ReadOwn, ReadUndeclared:
	}
	return nil
}

// refuse is the stage of a ReadRefused verb (the late read gate of look and screenshot: frostline_users.code_read_denial).
//
// A caller outside a team box reads every device, and so do root and the service account, except from a Code Mode run. A member or admin
// account on a team box reads its own devices, its own default device when nothing owns it yet, and the runs it owns. A call that names no
// device reads the caller's default device, so the stage resolves it before the verb runs.
func (g *ReadGate) refuse(ctx context.Context, c *Request) *Reply {
	caller := c.Authz()
	switch {
	case !caller.Team:
		return nil
	case caller.Account == "":
		// Root and the service read every device, but not from a Code Mode run (see authz.ReadDenial).
		if denial := authz.ReadDenial(caller, authz.StatusSubject{}, c.RunOwnerOnly, g.Facts); denial != nil {
			return denied(c, denial)
		}
		return nil
	}
	device := string(c.Device)
	if device == "" {
		device = authz.DefaultDevice(caller.Account, g.Facts)
	}
	access := g.Check(ctx, c, device)
	if access.Err != nil {
		reply := unreadable().Reply(c, status.ASCIIMarks)
		return &reply
	}
	if access.Denial != nil {
		return denied(c, access.Denial)
	}
	c.Device = wire.DeviceID(device)
	return nil
}

// status is the stage of a ReadStatus verb: the device it reads (the caller's default device on a team box when it names none, else the
// solo session), the record the caller may see there and status's answer.
func (g *ReadGate) status(ctx context.Context, c *Request) *ReadAccess {
	caller := c.Authz()
	gated := caller.Team && caller.Account != ""
	device := string(c.Device)
	if device == "" {
		device = "solo"
		if gated {
			device = authz.DefaultDevice(caller.Account, g.Facts)
		}
	}
	access := g.read(ctx, c, device)
	if access.Err == nil {
		access.Answer, access.Denial = authz.StatusRead(caller, access.Subject, c.RunOwnerOnly, g.Facts)
	}
	return &access
}

// ReadRefusal is the answer to a read the gate refuses, printed as every failure of a screen read is.
func ReadRefusal(c *Request, d *authz.Denial) Reply {
	return DenialFailure(d).Reply(c, status.ASCIIMarks)
}

func denied(c *Request, d *authz.Denial) *Reply {
	reply := ReadRefusal(c, d)
	return &reply
}

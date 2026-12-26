package service

import (
	"context"
	"errors"
	"fmt"
	"os"

	"frostline/ports"
)

// ReadHost is what the read gate needs of the host: the session of a device ("solo" is the solo one). An absent session wraps
// os.ErrNotExist.
type ReadHost interface {
	Session(ctx context.Context, device string) (ports.StatusSession, error)
}

// ReadAccess is what the gate found for one call: the device it judged and the session it read there.
type ReadAccess struct {
	// Err is why the session record could not be read: the gate fails closed on it, and the verb says so in its own words.
	Err error
	// Device is the device the read means ("solo" for the single session).
	Device string
	// Session is the record that was read, when Found.
	Session ports.StatusSession
	// Found says a session record was read.
	Found bool
}

// ReadGate reads the session of the device a call means: the stage of a verb that declares Native.ReadsSession, and the poll of a
// handler that watches the record change (wait).
type ReadGate struct {
	Host ReadHost
}

var (
	errReadUnreadable = errors.New("the device's session record could not be read")
	errReadNoHost     = errors.New("no read gate host")
)

// Read is the session of device ("solo" for the single session) as the host records it.
func (g *ReadGate) Read(ctx context.Context, device string) ReadAccess {
	access := ReadAccess{Device: device}
	if g == nil || g.Host == nil {
		access.Err = errReadNoHost
		return access
	}
	sess, err := g.Host.Session(ctx, device)
	switch {
	case err == nil:
		access.Found, access.Session = true, sess
	case errors.Is(err, os.ErrNotExist):
	default:
		access.Err = fmt.Errorf("%w: %w", errReadUnreadable, err)
	}
	return access
}

// Admit is the stage of a verb that declares Native.ReadsSession: it sets c.Read to the session of the device the call names, else
// the solo session.
func (g *ReadGate) Admit(ctx context.Context, c *Request) {
	device := string(c.Device)
	if device == "" {
		device = ports.SoloDevice
	}
	access := g.Read(ctx, device)
	if access.Found && !c.ReachesRun(access.Session.ID) { // a private device's last session, whose word has ended (custody.go)
		access.Found, access.Session = false, ports.StatusSession{}
	}
	c.Read = &access
}

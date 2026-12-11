package hostfacts

import (
	"context"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"frostline/domain/model"
	"frostline/ports"
)

// Pause and resume are systemd's freezer on the device's launch unit (`systemctl --user freeze|thaw UNIT`), not a direct
// cgroup.freeze write as a fork hold makes: systemd records FreezerState, which outlives the core, so a pause needs no note and no
// recovery, and a fork hold treats a unit systemd froze as not its own (ForkSource.Hold refuses it, Recover leaves it). The unit
// is the one the session record names (ForkSource.unitDir), never one a request gives.

// systemdFrozen and the changing states are systemd's FreezerState values besides systemdRunning.
const (
	systemdFrozen   = "frozen"
	systemdFreezing = "freezing"
	systemdThawing  = "thawing"
)

// pauseWait bounds one systemctl freeze or thaw: systemd waits for the kernel to report the cgroup's state before it answers.
const pauseWait = 10 * time.Second

// Pauser implements ports.DevicePauser over the device's launch unit.
type Pauser struct {
	Fork *ForkSource
	// systemctl runs `systemctl --user VERB UNIT` (a test's); nil runs systemctl.
	systemctl func(ctx context.Context, verb, unit string) error
	// session is the device's session record (a test's); nil reads it as ReadControlSession does.
	session func(ctx context.Context, device model.DeviceID) (ControlSession, error)
}

var _ ports.DevicePauser = (*Pauser)(nil)

// NewPauser is the pauser of the core's own state and account.
func NewPauser(state string, uid uint32, owners StateBook) *Pauser {
	return &Pauser{Fork: NewForkSource(state, uid, owners)}
}

// unit is the cgroup folder and the name (UNIT.service) of the device's launch unit.
func (p *Pauser) unit(ctx context.Context, device model.DeviceID) (dir, name string, err error) {
	read := p.session
	if read == nil {
		read = func(ctx context.Context, device model.DeviceID) (ControlSession, error) {
			return ReadControlSession(ctx, p.Fork.State, p.Fork.UID, device, p.Fork.Owners)
		}
	}
	session, err := read(ctx, device)
	if err != nil {
		return "", "", ClassifyRead(err)
	}
	dir, err = p.Fork.unitDir(&session)
	if err != nil {
		var why *ports.ErrForkSource
		if errors.As(err, &why) {
			return "", "", &ports.ErrPause{Why: why.Why}
		}
		return "", "", err
	}
	return dir, filepath.Base(dir), nil
}

// Pause implements ports.DevicePauser. The kernel's cgroup.freeze says whether the unit is stopped, and systemd's record follows it:
// a unit stopped by a freeze that is not a live fork hold of this core (a pause, or a fork's thaw that gave up) is already paused,
// and one systemd records frozen while the kernel runs it (a raw thaw under a pause) is thawed in systemd's record and frozen again.
func (p *Pauser) Pause(ctx context.Context, device model.DeviceID) (bool, error) {
	dir, name, err := p.unit(ctx, device)
	if err != nil {
		return false, err
	}
	defer lockUnit(dir)() // a fork hold's check-then-freeze is never between this one's
	switch held, readErr := readFreeze(dir); {
	case readErr != nil:
		return false, &ports.ErrPause{Why: "the device's unit cannot be read (" + readErr.Error() + "): it cannot be paused"}
	case held != "0" && heldByFork(dir):
		return false, &ports.ErrPause{Why: "a fork is copying the device's home (it holds the device still for a moment): try again in a few seconds"}
	case held != "0":
		return true, nil
	}
	switch state := p.Fork.systemdState(ctx, name); state {
	case systemdFrozen: // the kernel runs it: systemd's record is thawed first, so its freeze is a freeze
		if err := p.run(ctx, "thaw", name); err != nil {
			return false, err
		}
	case systemdRunning, systemdUnknown:
	case systemdFreezing, systemdThawing:
		return false, &ports.ErrPause{Why: "systemd is " + state + " the device's unit now: try again in a few seconds"}
	default:
		return false, &ports.ErrPause{Why: "systemd holds the device's unit " + state + ": it cannot be paused now"}
	}
	if err := p.run(ctx, "freeze", name); err != nil {
		return false, err
	}
	if state := p.Fork.systemdState(ctx, name); state != systemdFrozen && (state != systemdUnknown || !cgroupFrozen(dir)) {
		return false, &ports.ErrPause{Why: "systemd did not report the device's unit frozen (FreezerState " + state + ")", Acted: true}
	}
	return false, nil
}

// Resume implements ports.DevicePauser: systemd's freeze is thawed through systemd, and a freeze of the kernel's that is neither
// systemd's nor a live fork hold's (a fork's thaw that gave up) is thawed directly. A live fork hold is the fork's to end.
func (p *Pauser) Resume(ctx context.Context, device model.DeviceID) (bool, error) {
	dir, name, err := p.unit(ctx, device)
	if err != nil {
		return false, err
	}
	defer lockUnit(dir)()
	acted := false
	switch state := p.Fork.systemdState(ctx, name); state {
	case systemdRunning:
	case systemdFrozen, systemdFreezing, systemdUnknown:
		if err := p.run(ctx, "thaw", name); err != nil {
			return false, err
		}
		if after := p.Fork.systemdState(ctx, name); after != systemdRunning {
			return false, &ports.ErrPause{Why: "systemd did not report the device's unit running again (FreezerState " + after + ")", Acted: true}
		}
		acted = true
	default:
		return false, &ports.ErrPause{Why: "systemd is " + state + " the device's unit now: try again in a few seconds"}
	}
	if held, readErr := readFreeze(dir); readErr == nil && held != "0" && !heldByFork(dir) {
		if err := freezeUnit(dir, false); err != nil {
			return false, &ports.ErrPause{Why: "the device's unit could not be thawed: " + err.Error(), Acted: true}
		}
		acted = true
	}
	return !acted, nil
}

// Paused implements ports.DevicePauser: the kernel holds the unit still (cgroup.freeze set, frozen or freezing) and no fork of
// this core holds it; a device with no running unit is not paused. It is a file read: no systemctl call.
func (p *Pauser) Paused(ctx context.Context, device model.DeviceID) (bool, error) {
	dir, _, err := p.unit(ctx, device)
	if err != nil {
		var refused *ports.ErrPause
		var read *ports.ReadError
		if errors.As(err, &refused) || errors.As(err, &read) && read.Kind == ports.ReadNoSession {
			return false, nil // no session or no running unit: nothing to be paused
		}
		return false, err
	}
	held, err := readFreeze(dir)
	if err != nil {
		return false, err
	}
	return held != "0" && !heldByFork(dir), nil
}

// readFreeze is the unit's cgroup.freeze, trimmed: "0" running, "1" held still (by systemd's freezer or a fork's hold).
func readFreeze(dir string) (string, error) {
	held, err := os.ReadFile(filepath.Join(dir, "cgroup.freeze")) //nolint:gosec // the unit's own cgroup file
	return strings.TrimSpace(string(held)), err
}

// cgroupFrozen says the kernel reports the unit frozen (cgroup.events), for when systemd cannot be asked.
func cgroupFrozen(dir string) bool {
	events, err := os.ReadFile(filepath.Join(dir, "cgroup.events")) //nolint:gosec // the unit's own cgroup file
	return err == nil && strings.Contains(string(events), "frozen 1")
}

func (p *Pauser) run(ctx context.Context, verb, unit string) error {
	ctx, cancel := context.WithTimeout(ctx, pauseWait)
	defer cancel()
	if p.systemctl != nil {
		return p.systemctl(ctx, verb, unit)
	}
	out, err := exec.CommandContext(ctx, "systemctl", "--user", verb, unit).CombinedOutput() // #nosec G204 -- fixed program, the unit is one argument
	if err != nil {                                                                          // systemd may have acted before it failed or ran out of time: the unit may be frozen or freezing
		return &ports.ErrPause{Why: "systemctl --user " + verb + " " + unit + " failed: " + strings.TrimSpace(string(out)), Acted: true}
	}
	return nil
}

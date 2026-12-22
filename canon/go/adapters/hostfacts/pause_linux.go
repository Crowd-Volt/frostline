package hostfacts

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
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

// pipeWait bounds how long a killed systemctl's output copy may wait for a process still holding its pipe.
const pipeWait = 2 * time.Second

// A pause never stops a device inside a hard deadline. DisplayHost arms a POSIX timer that SIGKILLs it for the length of every
// frame it renders (the render watchdog, runtime/arm-display/display.c), and the kernel's freezer does not stop that clock: a
// device frozen mid-frame is killed by its own watchdog 25 s into the pause, and its take-over finds the app gone (thaw MEASURED
// 12-16: the review pool's frozen copies, 1 in 7 thaws). So after the freeze the pause reads the unit's processes' timers; when
// one holds a SIGKILL timer it thaws the unit, waits for that frame to end, and freezes again. A unit that never stops arming
// one within safePauseTries is left running and the pause refused: a refused pause can be asked again, a doomed one cannot.
const (
	safePauseTries = 8
	safePauseWait  = 2 * time.Second      // for one armed frame to end; the watchdog's own base is 25 s
	safePausePoll  = 2 * time.Millisecond // between two reads of the timers while waiting
)

// Pauser implements ports.DevicePauser over the device's launch unit.
type Pauser struct {
	Fork *ForkSource
	// systemctl runs `systemctl --user VERB UNIT` (a test's); nil runs systemctl.
	systemctl func(ctx context.Context, verb, unit string) error
	// session is the device's session record (a test's); nil reads it as ReadControlSession does.
	session func(ctx context.Context, device model.DeviceID) (ControlSession, error)
	// proc is the folder the unit's processes' timers are read under (a test's); "" is /proc.
	proc string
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
	return false, p.freezeOutsideFrames(ctx, dir, name)
}

// freezeOutsideFrames freezes the unit (cgroup folder dir, systemd name) through systemd and keeps it frozen only outside a frame:
// frozen while a process holds its render watchdog, it is thawed, the frame let end, and frozen again, at most safePauseTries times.
// The caller holds lockUnit(dir). nil: frozen. A cancel of ctx ends only the waits between steps: a systemctl call under way
// is never cut off (each is bounded by pauseWait), since systemd can still act on a call whose client was killed, after the
// caller has read the unit as running.
func (p *Pauser) freezeOutsideFrames(ctx context.Context, dir, name string) error {
	call := context.WithoutCancel(ctx)
	for try := 1; ; try++ {
		if err := p.run(call, "freeze", name); err != nil {
			return err
		}
		if state := p.Fork.systemdState(call, name); state != systemdFrozen && (state != systemdUnknown || !cgroupFrozen(dir)) {
			return &ports.ErrPause{Why: "systemd did not report the device's unit frozen (FreezerState " + state + ")", Acted: true}
		}
		if !p.killArmed(dir) {
			return nil
		}
		// frozen inside a frame: its watchdog would kill the device during the pause. Thaw, let the frame end, freeze again.
		if err := p.run(call, "thaw", name); err != nil {
			return err
		}
		if state := p.Fork.systemdState(call, name); state != systemdRunning {
			return &ports.ErrPause{Why: "systemd did not report the device's unit running again after a pause inside a frame (FreezerState " +
				state + ")", Acted: true}
		}
		if try == safePauseTries {
			return &ports.ErrPause{Why: "the device was drawing a frame each time it was frozen (" + strconv.Itoa(try) +
				" tries), and a device frozen mid-frame is killed by its render watchdog; it was left running: try again in a few seconds"}
		}
		for waited := time.Duration(0); waited < safePauseWait && p.killArmed(dir); waited += safePausePoll {
			if err := sleepCtx(ctx, safePausePoll); err != nil {
				return err
			}
		}
	}
}

// killArmed says whether a process of the unit holds a POSIX timer that delivers SIGKILL: DisplayHost's render watchdog, which
// exists only while a frame renders (timer_create at its start, timer_delete at its end). The kernel lists a process's timers in
// /proc/PID/timers ("signal: 9/..."); a process that cannot be read (it ended, or the kernel has no such file) holds none.
func (p *Pauser) killArmed(dir string) bool {
	proc := p.proc
	if proc == "" {
		proc = "/proc"
	}
	armed := false
	_ = filepath.WalkDir(dir, func(path string, entry os.DirEntry, err error) error {
		if err != nil || armed || !entry.IsDir() {
			return nil //nolint:nilerr // an unreadable child cgroup has no process to read
		}
		procs, readErr := os.ReadFile(filepath.Join(path, "cgroup.procs")) //nolint:gosec // the unit's own cgroup file
		if readErr != nil {
			return nil //nolint:nilerr // as above
		}
		for _, pid := range strings.Fields(string(procs)) {
			if _, convErr := strconv.ParseUint(pid, 10, 31); convErr != nil {
				continue
			}
			timers, timersErr := os.ReadFile(filepath.Join(proc, pid, "timers")) //nolint:gosec // a pid the kernel listed, under /proc
			if timersErr == nil && killTimer(string(timers)) {
				armed = true
				return filepath.SkipAll
			}
		}
		return nil
	})
	return armed
}

// killTimer reads /proc/PID/timers: one block per timer, its "signal: N/MASK" line naming the signal it delivers.
func killTimer(timers string) bool {
	for line := range strings.Lines(timers) {
		if sig, ok := strings.CutPrefix(strings.TrimSpace(line), "signal:"); ok {
			if n, _, _ := strings.Cut(strings.TrimSpace(sig), "/"); n == "9" {
				return true
			}
		}
	}
	return false
}

func sleepCtx(ctx context.Context, d time.Duration) error {
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return fmt.Errorf("pause: %w", ctx.Err())
	case <-timer.C:
		return nil
	}
}

// Resume implements ports.DevicePauser: systemd's freeze is thawed through systemd, and a freeze of the kernel's that is neither
// systemd's nor a live fork hold's (a fork's thaw that gave up) is thawed directly. A live fork hold is the fork's to end.
func (p *Pauser) Resume(ctx context.Context, device model.DeviceID) (bool, error) {
	dir, name, err := p.unit(ctx, device)
	if err != nil {
		return false, err
	}
	defer lockUnit(dir)()
	before, beforeErr := readFreeze(dir) // what the unit was, for the answer: the thaw below is sent to a running one too
	acted := false
	switch state := p.Fork.systemdState(ctx, name); {
	case state == systemdRunning && heldByFork(dir): // the freeze is the fork's: a thaw would let the device run under its copy
	case state == systemdRunning, state == systemdFrozen, state == systemdFreezing, state == systemdUnknown:
		// The thaw is sent to a unit systemd says runs, too: a pause's freeze whose call ran out of time can still land after this read,
		// and systemd orders the thaw after it (as StandbyFreezer.thaw, SEC-3471-delta D2). A thaw of a running unit changes nothing.
		if err := p.run(ctx, "thaw", name); err != nil {
			return false, err
		}
		if after := p.Fork.systemdState(ctx, name); after != systemdRunning {
			return false, &ports.ErrPause{Why: "systemd did not report the device's unit running again (FreezerState " + after + ")", Acted: true}
		}
		acted = state != systemdRunning || beforeErr == nil && before != "0"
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
	cmd := exec.CommandContext(ctx, "systemctl", "--user", verb, unit) // #nosec G204 -- fixed program, the unit is one argument
	cmd.WaitDelay = pipeWait                                           // a grandchild holding the output cannot outlast the kill
	out, err := cmd.CombinedOutput()
	if err != nil { // systemd may have acted before it failed or ran out of time: the unit may be frozen or freezing
		return &ports.ErrPause{Why: "systemctl --user " + verb + " " + unit + " failed: " + strings.TrimSpace(string(out)), Acted: true}
	}
	return nil
}

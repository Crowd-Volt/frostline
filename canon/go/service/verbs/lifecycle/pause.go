package lifecycleverbs

import (
	"context"
	"errors"
	"time"

	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/service"
)

// Pause serves `device pause` and `device resume`: systemd's freezer on the device's launch unit (ports.DevicePauser). Every
// process of the device stops where it is and starts again where it stopped; memory stays charged and the session's bound keeps
// running. While a device is paused the server's pause gate refuses the calls that need it running (service/pause.go); both verbs
// make the gate forget the device, so the call after a resume is never refused from its cache. Pausing a paused device or
// resuming a running one answers already, so a repeat converges.
type Pause struct {
	Pauser ports.DevicePauser
	// Forget drops the pause gate's cached answer for a device (service.PauseGate.Forget); nil when the server has no gate.
	Forget func(device string)
	// Keep runs pause so that a device that sleeps between calls is a paused one from then on (service.Sleeper.Keep); nil: none sleeps.
	Keep func(ctx context.Context, device string, pause func(ctx context.Context) (already bool, err error)) (already bool, err error)
	Reads
}

// Natives are the two verbs, ready to register.
func (h *Pause) Natives() []service.Native {
	return []service.Native{
		{Name: "device pause", Handle: func(ctx context.Context, c *service.Request) (service.Reply, error) { return h.handle(ctx, c, true) }, Repeat: service.Converges},
		{Name: "device resume", Handle: func(ctx context.Context, c *service.Request) (service.Reply, error) { return h.handle(ctx, c, false) }, Repeat: service.Converges},
	}
}

// refuse answers a refusal of a pause or resume as Down.refuse does: the failure's own next line, its timing, the caller's marks.
func (h *Pause) refuse(c *service.Request, cmd string, started time.Time, f *service.Failure) service.Reply {
	f.Cmd, f.Started = cmd, true
	f.SetMS(float64(h.now().Sub(started).Microseconds()) / 1000)
	return f.Reply(c, h.marks(c))
}

func verbWord(pause bool, paused, resumed string) string {
	if pause {
		return paused
	}
	return resumed
}

func (h *Pause) handle(ctx context.Context, c *service.Request, pause bool) (service.Reply, error) {
	started := h.now()
	cmd, device := "device resume", string(c.Device)
	if pause {
		cmd = "device pause"
	}
	named := "the device"
	if device != "" {
		named = "device " + device
	}
	if device == bgDevice || device == lsDevice {
		return h.refuse(c, cmd, started, cliFail("usage", device+" is Frostline's own background device; it pauses itself while you use Frostline",
			map[string]any{"next": nextstep.Frostline("device", "list")})), nil
	}
	if h.Pauser == nil {
		return h.refuse(c, cmd, started, cliFail("unsupported", "this core cannot pause devices", nil)), nil
	}
	resume := nextstep.Frostline("device", "resume")
	var already bool
	var err error
	freeze := func(ctx context.Context) (bool, error) { return h.Pauser.Pause(ctx, model.DeviceID(device)) }
	switch {
	case !pause:
		already, err = h.Pauser.Resume(ctx, model.DeviceID(device))
	case h.Keep != nil:
		already, err = h.Keep(ctx, device, freeze)
	default:
		already, err = freeze(ctx)
	}
	if h.Forget != nil {
		h.Forget(device) // whatever systemd answered, the gate asks again
	}
	if err != nil {
		var refused *ports.ErrPause
		var read *ports.ReadError
		switch {
		case errors.As(err, &read) && read.Kind == ports.ReadNoSession:
			return h.refuse(c, cmd, started, cliFail("no-session", "no app is running on "+named+": nothing to "+verbWord(pause, "pause", "resume"),
				map[string]any{"next": nextstep.Frostline("device", "list")})), nil
		case errors.As(err, &refused) && refused.Acted: // systemd was asked: the device may be stopped, or half-way
			return h.refuse(c, cmd, started, cliFail("session", named+" may not have "+verbWord(pause, "paused", "resumed")+": "+refused.Why+
				"; it may be paused now, and calls that need it running are refused until it resumes",
				map[string]any{"next": resume})), nil
		case errors.As(err, &refused):
			return h.refuse(c, cmd, started, cliFail("session", named+" could not be "+verbWord(pause, "paused", "resumed")+": "+refused.Why+"; nothing was done",
				map[string]any{"next": nextstep.Frostline("status")})), nil
		}
		return h.stepFailure(c, cmd, started, err)
	}
	res := map[string]any{"ok": true, "device": nilIfEmpty(device), "paused": pause, "already": already}
	return h.reply(c, cmd, started, res, func(m status.Marks) []string {
		switch {
		case pause && already:
			return []string{m.OK + " " + named + " was already paused   (" + resume.Said(device).Next + " starts it again)"}
		case pause:
			return []string{m.OK + " " + named + " is paused: its processes are stopped where they were, its memory and slot are kept, and its --minutes bound keeps running",
				"  Resume it:  " + resume.Said(device).Next}
		case already:
			return []string{m.OK + " " + named + " was not paused"}
		}
		return []string{m.OK + " " + named + " is running again"}
	})
}

// pausedMark is the `paused` field of a device that `device pause` stopped, in its `status` answer and its `device list` row: the
// same field the background build's own pause fills there (why, until), with the call that starts it again.
func pausedMark(device string) map[string]any {
	return map[string]any{"why": "device pause: its processes are stopped where they are", "until": nil,
		"next": nextstep.Frostline("device", "resume").Said(device).Next}
}

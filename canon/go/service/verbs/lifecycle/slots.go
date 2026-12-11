package lifecycleverbs

import (
	"context"
	"fmt"
	"strings"

	"frostline/ports"
	"frostline/service"
)

// slotRefusal is the team box saying a launch would get no slot: at once, before the app is installed or the supervisor is started,
// in the words the arbiter uses and with what the caller runs now. `busy` is the caller's own cap (it frees one of its devices),
// `full` the box's (others hold the rest); both exit 4 and carry `reason: slots` and the counts.
func slotRefusal(r *ports.SlotRefusal) *service.Failure {
	switch r.Scope {
	case "not-member":
		f := service.Fail(service.ClassPermission, r.Message)
		f.Next = "ask an administrator to run: sudo frostline team add NAME"
		return f
	case "memory":
		f := service.Fail(service.ClassFull, r.Message)
		f.Next = "frostline limits   (your memory share, and what raises it)"
		if len(r.Devices) > 0 {
			f.Next = fmt.Sprintf("frostline down --device %s   (your devices: %s; frostline limits shows your memory share)",
				r.Devices[0], strings.Join(r.Devices, ", "))
		}
		slotFields(f, r)
		f.SetText("reason", "memory-share")
		return f
	case "box":
		f := service.Fail(service.ClassFull, r.Message)
		f.Next = "frostline team ls --devices   (who holds the box's slots), then retry when a device is down"
		slotFields(f, r)
		return f
	}
	f := service.Fail(service.ClassBusy, r.Message)
	f.Next = "frostline down --device NAME   (or ask an administrator to raise the limit: sudo frostline team set NAME --slots N)"
	if len(r.Devices) > 0 {
		f.Next = fmt.Sprintf("frostline down --device %s   (your devices: %s; or ask an administrator to raise the limit: sudo frostline team set NAME --slots N)",
			r.Devices[0], strings.Join(r.Devices, ", "))
	}
	slotFields(f, r)
	return f
}

func slotFields(f *service.Failure, r *ports.SlotRefusal) {
	f.SetText("reason", "slots")
	f.SetInt("held", int64(r.Held))
	f.SetInt("slots", int64(r.Slots))
	f.SetInt("box_held", int64(r.BoxHeld))
	f.SetInt("box_slots", int64(r.BoxSlots))
	devices := r.Devices
	if devices == nil {
		devices = []string{}
	}
	f.Set("devices", mustRaw(devices))
}

// slotRoom is the precheck of a launch on a team box: nil when there is room (or no team, or the arbiter cannot be asked: its
// spawn enforces the limit), else the refusal. A device that is up already takes no new slot, so a repeat `up` of it is the launch's
// own answer (busy or already), not this one.
//
// queue (`up --queue`): a refusal the line can wait out is no refusal here; the launch goes on and its supervise waits its turn.
func (h *Up) slotRoom(ctx context.Context, tgt ports.RunAs, queue bool) *service.Failure {
	if h.Slots == nil {
		return nil
	}
	if tgt.Device != "auto" { // `auto` is a device to be made: it is always a new slot
		if cur := h.read(ctx, deviceKey(tgt.Device)); cur != nil && cur.rec.SupervisorPID > 0 && h.Judge().Judge(&cur.rec) == service.Alive {
			return nil
		}
	}
	refusal, err := h.Slots.Room(ctx)
	if err != nil {
		return nil //nolint:nilerr // a gate that cannot answer is no refusal: the supervisor's spawn enforces the limit
	}
	if refusal == nil || queue && refusal.Queueable {
		return nil
	}
	f := slotRefusal(refusal)
	if refusal.Queueable && f.Class != service.ClassPermission {
		f.Next += "; or frostline up APP --queue   (wait in line for a slot, your turn among the members"
		if refusal.Queued > 0 {
			f.Next += fmt.Sprintf(": %d already waiting", refusal.Queued)
		}
		f.Next += ")"
	}
	return f
}

// withPressure adds the arbiter's memory-pressure warning to the answer of an `up` that worked: a team member's slice that sat at its
// limit and stalled is re-reading its files, and starting devices only makes it worse. It is a warning, never a refusal, and a gate
// that cannot answer adds nothing.
func (h *Up) withPressure(ctx context.Context, answer map[string]any) map[string]any {
	gate, ok := h.Slots.(ports.PressureGate)
	if !ok || answer == nil {
		return answer
	}
	if good, _ := answer["ok"].(bool); !good {
		return answer
	}
	warn, err := gate.Pressure(ctx)
	if err != nil || warn == "" {
		return answer
	}
	answer["memory_pressure"] = warn
	if str(answer, "next") == "" {
		answer["next"] = "frostline limits   (your memory share and what your devices are doing to it)"
	}
	return answer
}

func deviceKey(device string) string {
	if device == "" {
		return soloKey
	}
	return device
}

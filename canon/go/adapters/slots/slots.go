// Package slots is ports.SlotGate over the team arbiter (canon/docs/ARBITER.md): `slot.status` says whether a launch would get a
// slot, `devices.list` names the devices the caller already holds.
package slots

import (
	"context"
	"errors"
	"slices"
	"time"

	"frostline/cli/arbiter"
	"frostline/ports"
)

// Asker is the arbiter's operations this gate needs (cli/arbiter.Client in production).
type Asker interface {
	SlotStatus(ctx context.Context) (arbiter.SlotStatus, error)
	Devices(ctx context.Context, all bool) ([]arbiter.Device, error)
}

// askTimeout bounds the question: it is a precheck, never the reason a launch waits.
const askTimeout = 3 * time.Second

// internalDevices are the runtime's own chores: listed by the arbiter, never a slot of the caller's.
var internalDevices = []string{"bgcache", "bgls"} //nolint:gochecknoglobals // a fixed list

// Gate asks the arbiter.
type Gate struct {
	Arbiter Asker
}

// New is a gate over the namespace service at socket ("" is the default socket).
func New(socket string) *Gate { return &Gate{Arbiter: &arbiter.Client{Socket: socket}} }

// Room answers ports.SlotGate. An arbiter that cannot be asked is not a refusal: the supervisor's own spawn enforces the limit.
func (g *Gate) Room(ctx context.Context) (*ports.SlotRefusal, error) {
	ctx, cancel := context.WithTimeout(ctx, askTimeout)
	defer cancel()
	status, err := g.Arbiter.SlotStatus(ctx)
	if err != nil {
		if errors.Is(err, arbiter.ErrUnreachable) || arbiter.IsCode(err, arbiter.CodeNoTeam) {
			return nil, nil //nolint:nilnil // nothing to refuse
		}
		var refused *arbiter.Refusal
		if errors.As(err, &refused) && refused.Code == arbiter.CodeNotMember {
			return &ports.SlotRefusal{Scope: "not-member", Message: refused.Message}, nil
		}
		return nil, err //nolint:wrapcheck // the arbiter's own refusal or failure
	}
	if status.Free {
		return nil, nil //nolint:nilnil // there is room
	}
	refusal := &ports.SlotRefusal{
		Message: status.Why, Held: status.Held, Slots: status.Slots, BoxHeld: status.BoxHeld, BoxSlots: status.BoxSlots,
		Scope: "member",
	}
	if status.Slots > 0 && status.Held < status.Slots {
		refusal.Scope = "box"
		if status.MemoryDevices > 0 && status.Held >= status.MemoryDevices && status.BoxHeld < status.BoxSlots {
			refusal.Scope = "memory"
		}
	}
	if rows, derr := g.Arbiter.Devices(ctx, false); derr == nil {
		for _, row := range rows {
			if row.Device == "" || slices.Contains(internalDevices, row.Device) {
				continue
			}
			refusal.Devices = append(refusal.Devices, row.Device)
		}
		slices.Sort(refusal.Devices)
		refusal.Devices = slices.Compact(refusal.Devices)
	}
	return refusal, nil
}

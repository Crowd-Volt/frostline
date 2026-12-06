package slots

import (
	"context"
	"errors"
	"testing"

	"frostline/cli/arbiter"
)

type asker struct {
	err     error
	devices []arbiter.Device
	status  arbiter.SlotStatus
}

func (a *asker) SlotStatus(context.Context) (arbiter.SlotStatus, error)  { return a.status, a.err }
func (a *asker) Devices(context.Context, bool) ([]arbiter.Device, error) { return a.devices, nil }

func TestRoomAnswersWhoseLimitItIsAndWhatTheCallerRuns(t *testing.T) {
	t.Parallel()
	rows := []arbiter.Device{{Device: "d2"}, {Device: "bgcache"}, {Device: "d1"}, {Device: "d1"}}
	got, err := (&Gate{Arbiter: &asker{status: arbiter.SlotStatus{Why: "alice is full", Held: 2, Slots: 2, BoxHeld: 5, BoxSlots: 24}, devices: rows}}).Room(t.Context())
	if err != nil || got == nil || got.Scope != "member" || got.Message != "alice is full" || len(got.Devices) != 2 || got.Devices[0] != "d1" || got.Devices[1] != "d2" {
		t.Fatalf("member cap: %+v, %v", got, err)
	}
	got, err = (&Gate{Arbiter: &asker{status: arbiter.SlotStatus{Why: "box is full", Held: 1, Slots: 6, BoxHeld: 24, BoxSlots: 24}, devices: rows}}).Room(t.Context())
	if err != nil || got == nil || got.Scope != "box" {
		t.Fatalf("box cap: %+v, %v", got, err)
	}
	got, err = (&Gate{Arbiter: &asker{status: arbiter.SlotStatus{Why: "paused", Held: 0, Slots: 0, BoxSlots: 24}}}).Room(t.Context())
	if err != nil || got == nil || got.Scope != "member" {
		t.Fatalf("a member of 0 slots is a member's cap: %+v, %v", got, err)
	}
}

// Under both slot caps, a device past what the caller's memory share holds is the share's refusal, not the box's.
func TestRoomNamesTheMemoryShare(t *testing.T) {
	t.Parallel()
	status := arbiter.SlotStatus{Why: "alice's memory share", Held: 3, Slots: 6, BoxHeld: 3, BoxSlots: 24, MemoryDevices: 3}
	got, err := (&Gate{Arbiter: &asker{status: status}}).Room(t.Context())
	if err != nil || got == nil || got.Scope != "memory" {
		t.Fatalf("memory share: %+v, %v", got, err)
	}
}

func TestRoomIsNilWhenThereIsRoomOrNoTeamToAsk(t *testing.T) {
	t.Parallel()
	for name, a := range map[string]*asker{
		"free":        {status: arbiter.SlotStatus{Free: true}},
		"unreachable": {err: arbiter.ErrUnreachable},
		"no team":     {err: &arbiter.Refusal{Code: arbiter.CodeNoTeam}},
	} {
		if got, err := (&Gate{Arbiter: a}).Room(t.Context()); got != nil || err != nil {
			t.Errorf("%s: %+v, %v", name, got, err)
		}
	}
	got, err := (&Gate{Arbiter: &asker{err: &arbiter.Refusal{Code: arbiter.CodeNotMember, Message: "carol is not on the team"}}}).Room(t.Context())
	if err != nil || got == nil || got.Scope != "not-member" || got.Message != "carol is not on the team" {
		t.Errorf("not a member: %+v, %v", got, err)
	}
	other := errors.New("protocol")
	if _, err := (&Gate{Arbiter: &asker{err: other}}).Room(t.Context()); !errors.Is(err, other) {
		t.Errorf("another failure is the caller's to judge: %v", err)
	}
}

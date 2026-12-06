package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service"
)

type gateStub struct {
	refusal *ports.SlotRefusal
	err     error
	asked   int
}

func (g *gateStub) Room(context.Context) (*ports.SlotRefusal, error) {
	g.asked++
	return g.refusal, g.err
}

// A team box's refused slot is the answer of `up` at once: typed, naming the cap and the caller's devices, with nothing booted.
func TestARefusedSlotAnswersAtOnceAndBootsNothing(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct {
		refusal   *ports.SlotRefusal
		wantError string
		wantNext  string
	}{
		"the member's cap": {&ports.SlotRefusal{Scope: "member", Message: "alice already runs 2 devices, the limit for this account", Held: 2, Slots: 2, BoxHeld: 5, BoxSlots: 24, Devices: []string{"d1", "d2"}},
			"busy", "frostline down --device d1"},
		"the box's cap": {&ports.SlotRefusal{Scope: "box", Message: "this box already runs 24 devices, its limit", Held: 1, Slots: 6, BoxHeld: 24, BoxSlots: 24, Devices: []string{"d1"}},
			"full", "frostline team ls --devices"},
		"the memory share": {&ports.SlotRefusal{Scope: "memory", Message: "alice's memory share (5.1 GiB) holds 3 devices and 3 are up", Held: 3, Slots: 6, BoxHeld: 3, BoxSlots: 24, Devices: []string{"d1"}},
			"full", "frostline down --device d1"},
		"not a member": {&ports.SlotRefusal{Scope: "not-member", Message: "carol is not on this box's team"}, "permission", "sudo frostline team add"},
	} {
		boot := &recLauncher{Runtime: &fake.Runtime{}}
		gate := &gateStub{refusal: tc.refusal}
		h := &Up{Runtime: boot, Sessions: emptySessions{}, Slots: gate}
		var out strings.Builder
		c := &service.Request{Output: wire.OutputJSON, Stdout: &out, Stderr: &strings.Builder{}, Args: upArgs(t)}
		reply, err := h.Handle(t.Context(), c)
		if err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		var obj map[string]any
		if json.Unmarshal([]byte(out.String()), &obj) != nil || obj["error"] != tc.wantError || obj["ok"] != false || obj["cmd"] != "up" {
			t.Fatalf("%s: answer %q", name, out.String())
		}
		if want := service.ExitFor(service.Class(tc.wantError)); reply.Code != want {
			t.Errorf("%s: exit %d, want %d", name, reply.Code, want)
		}
		if next, _ := obj["next"].(string); !strings.Contains(next, tc.wantNext) {
			t.Errorf("%s: next %q does not say %q", name, next, tc.wantNext)
		}
		if msg, _ := obj["message"].(string); msg != tc.refusal.Message {
			t.Errorf("%s: message %q is not the arbiter's %q", name, msg, tc.refusal.Message)
		}
		if tc.refusal.Scope != "not-member" {
			reason := "slots"
			if tc.refusal.Scope == "memory" {
				reason = "memory-share"
			}
			if obj["reason"] != reason || obj["slots"] != float64(tc.refusal.Slots) || obj["box_slots"] != float64(tc.refusal.BoxSlots) {
				t.Errorf("%s: the counts are missing: %q", name, out.String())
			}
			if devices, _ := obj["devices"].([]any); len(devices) != len(tc.refusal.Devices) {
				t.Errorf("%s: devices %v", name, obj["devices"])
			}
		}
		if len(boot.launch) != 0 || gate.asked != 1 {
			t.Errorf("%s: boot %d, asked %d: a refused slot starts nothing", name, len(boot.launch), gate.asked)
		}
	}
}

// Room, no team, or an arbiter that cannot be asked: the launch goes on (the supervisor's spawn is the enforcement).
func TestAGateWithRoomOrNoAnswerLetsTheLaunchGoOn(t *testing.T) {
	t.Parallel()
	for name, gate := range map[string]*gateStub{"room": {}, "unreachable": {err: errors.New("the namespace service is not reachable")}} {
		boot := &recLauncher{Runtime: &fake.Runtime{}}
		h := &Up{Runtime: boot, Sessions: emptySessions{}, Slots: gate}
		h.Judge = func() service.Judge { return service.Judge{Procfs: "/proc"} }
		c := &service.Request{Output: wire.OutputJSON, Stdout: &strings.Builder{}, Stderr: &strings.Builder{}, Args: upArgs(t)}
		if _, err := h.Handle(t.Context(), c); err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		if len(boot.launch) != 1 {
			t.Errorf("%s: boot ran %d times, want 1", name, len(boot.launch))
		}
	}
}

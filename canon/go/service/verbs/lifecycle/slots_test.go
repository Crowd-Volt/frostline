package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/status"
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
		wantHint  string
	}{
		"the member's cap": {&ports.SlotRefusal{Scope: "member", Message: "alice already runs 2 devices, the limit for this account", Held: 2, Slots: 2, BoxHeld: 5, BoxSlots: 24, Devices: []string{"d1", "d2"}},
			"busy", "frostline device list", "your devices are d1, d2: "},
		"the box's cap": {&ports.SlotRefusal{Scope: "box", Message: "this box already runs 24 devices, its limit", Held: 1, Slots: 6, BoxHeld: 24, BoxSlots: 24, Devices: []string{"d1"}},
			"full", "frostline team ls --devices", "who holds the box's slots"},
		"the memory share": {&ports.SlotRefusal{Scope: "memory", Message: "alice's memory share (5.1 GiB) holds 3 devices and 3 are up", Held: 3, Slots: 6, BoxHeld: 3, BoxSlots: 24, Devices: []string{"d1"}},
			"full", "frostline limits", "your devices are d1: "},
		"not a member": {&ports.SlotRefusal{Scope: "not-member", Message: "carol is not on this box's team"}, "permission", "", "ask an administrator"},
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
		if said := saidNext(obj); said.Next != tc.wantNext || !strings.Contains(said.Hint, tc.wantHint) {
			t.Errorf("%s: %+v, want %q, %q", name, said, tc.wantNext, tc.wantHint)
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
		h.Judge = func() service.Judge { return service.Judge{} }
		c := &service.Request{Output: wire.OutputJSON, Stdout: &strings.Builder{}, Stderr: &strings.Builder{}, Args: upArgs(t)}
		if _, err := h.Handle(t.Context(), c); err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		if len(boot.launch) != 1 {
			t.Errorf("%s: boot ran %d times, want 1", name, len(boot.launch))
		}
	}
}

// pressureGate is a gate with room that can also say what the caller's own slice reports.
type pressureGate struct {
	perr error
	warn string
	gateStub
	asked int
}

func (g *pressureGate) Pressure(context.Context) (string, error) {
	g.asked++
	return g.warn, g.perr
}

// A slice that sat at its memory limit and stalled is a warning on the answer of an `up` that worked, with the way on, and never
// a refusal; nothing wrong, a gate that cannot say, and a gate that does not report add nothing.
func TestAnUpOnASliceUnderPressureWarnsAndStillLaunches(t *testing.T) {
	t.Parallel()
	const line = "your devices are re-reading files: run fewer devices at once"
	for name, tc := range map[string]struct {
		gate ports.SlotGate
		want string
	}{
		"under pressure":    {&pressureGate{warn: line}, line},
		"nothing wrong":     {&pressureGate{}, ""},
		"cannot say":        {&pressureGate{warn: line, perr: errors.New("the namespace service is not reachable")}, ""},
		"does not report":   {&gateStub{}, ""},
		"no gate (no team)": {nil, ""},
	} {
		boot := &recLauncher{Runtime: &fake.Runtime{}}
		h := &Up{Runtime: boot, Sessions: emptySessions{}, Slots: tc.gate}
		h.Judge = func() service.Judge { return service.Judge{} }
		var out strings.Builder
		c := &service.Request{Output: wire.OutputJSON, Stdout: &out, Stderr: &strings.Builder{}, Args: upArgs(t)}
		if _, err := h.Handle(t.Context(), c); err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		if len(boot.launch) != 1 {
			t.Fatalf("%s: boot ran %d times, want 1 (a warning is no refusal): %s", name, len(boot.launch), out.String())
		}
		var obj map[string]any
		if err := json.Unmarshal([]byte(out.String()), &obj); err != nil {
			t.Fatalf("%s: answer %q", name, out.String())
		}
		got, _ := obj["memory_pressure"].(string)
		if got != tc.want {
			t.Errorf("%s: memory_pressure %q, want %q (answer %s)", name, got, tc.want, out.String())
		}
		if tc.want != "" && !strings.Contains(fmt.Sprint(obj["next"]), "frostline limits") {
			t.Errorf("%s: no way on in next: %v", name, obj["next"])
		}
		if tc.want == "" && obj["memory_pressure"] != nil {
			t.Errorf("%s: a warning where there is none: %v", name, obj["memory_pressure"])
		}
	}
}

// REV-2238 round 2: the warning goes only on an `up` that worked (a failed or empty answer is left alone and the gate is not
// asked), and the human answer prints it with the way on.
func TestThePressureWarningIsOnlyForAnUpThatWorked(t *testing.T) {
	t.Parallel()
	const line = "your devices are re-reading files"
	for name, tc := range map[string]struct {
		answer map[string]any
		want   string
		asked  int
	}{
		"worked":  {map[string]any{"ok": true}, line, 1},
		"failed":  {map[string]any{"ok": false, "error": "busy"}, "", 0},
		"no ok":   {map[string]any{"error": "busy"}, "", 0},
		"nothing": {nil, "", 0},
	} {
		gate := &pressureGate{warn: line}
		got := (&Up{Slots: gate}).withPressure(t.Context(), tc.answer)
		warn, _ := got["memory_pressure"].(string)
		if warn != tc.want || gate.asked != tc.asked {
			t.Errorf("%s: memory_pressure %q after %d asks, want %q after %d", name, warn, gate.asked, tc.want, tc.asked)
		}
	}
	text := strings.Join(upLines(status.UnicodeMarks, map[string]any{"ok": true, "memory_pressure": line}, wire.OriginCLI, 0), "\n")
	if !strings.Contains(text, "Memory      "+line) || !strings.Contains(text, "frostline limits") {
		t.Errorf("the human answer does not show the warning and the way on:\n%s", text)
	}
}

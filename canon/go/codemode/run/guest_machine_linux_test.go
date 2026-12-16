//go:build linux

package run

import (
	"strings"
	"testing"

	"frostline/codemode/runjson"
)

// What a forward carries is on the agent's machine, so net forward (and rn up) are MCP tools its front runs (agent-ax r3 F2).
// A script on the box cannot carry it: d.net.forward is declared, found by search, and says which tool to call
// (stack/tools/tests/test_codemode_machine.py, ported). The guest is node running the real prelude against a real Broker
// (guest_bridge_linux_test.go).

func TestGuestMachineAScriptIsToldWhichToolRunsOnTheMachine(t *testing.T) {
	for _, c := range []struct{ call, tool string }{
		{"d.net.forward({port: 8081})", "net"},
		{"d.rn.up({app: 'A'})", "rn"},
		{"d.rn.reload()", "rn"},
	} {
		t.Run(c.call, func(t *testing.T) {
			device := newDevice(nil)
			run := runGuest(t, "try { "+c.call+" } catch (e) { return {code: e.code, text: e.message, type: e.constructor.name} }", device, nil)
			said, _ := run.value(t).(runjson.Object)
			// a TypeError: the prelude refuses it, nothing is sent
			if said["code"] != "usage" || said["type"] != "TypeError" {
				t.Fatalf("said %s", runjson.Encode(said))
			}
			if text, _ := said["text"].(string); !strings.Contains(text, "runs on your machine, not in a script: call the MCP tool "+c.tool) {
				t.Fatalf("text %q", text)
			}
			if asked := device.asked(); len(asked) != 0 {
				t.Fatalf("the box was asked for %q", asked)
			}
		})
	}
}

func TestGuestMachineDNetStatusAsksTheBox(t *testing.T) {
	device := newDevice(map[string]guestReply{"net": runjson.Object{"ok": true, "cmd": "net", "address": "10.0.2.2", "forwards": []any{}}})
	run := runGuest(t, "return {address: d.net.status().address}", device, nil)
	if got := run.value(t); !jsonEqual(t, got, runjson.Object{"address": "10.0.2.2"}) {
		t.Fatalf("value %v", got)
	}
	failuresVerbs(t, device, "net")
}

//go:build linux

package run

import (
	"context"
	"strings"
	"testing"

	"frostline/codemode/runjson"
)

const busyMessage = "A solo session of Preferences (started 21:23, 2 min ago, ends by 21:46) is using the whole box; devices can " +
	"start once it ends. Wait for it, or run `frostline down` and try again."

// busyUp is an agent's d.up on its device while the box is held, with reply message as the core's.
func busyUp(t *testing.T, message string) runjson.Object {
	t.Helper()
	caller := &fakeCaller{reply: func([]string) jsonValue {
		return runjson.Object{"ok": false, "error": "busy", "message": message, "next": "frostline down", "cmd": "up"}
	}}
	b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "r-busy", Device: "a-sessa"})
	if err != nil {
		t.Fatal(err)
	}
	req, err := runjson.Decode([]byte(`{"op": "device", "args": {"path": "up", "options": {"app": "settings"}}}`))
	if err != nil {
		t.Fatal(err)
	}
	return b.HandleValue(context.Background(), req)
}

// First-hour dogfood (12-14): an agent's d.up while the box was held said only "up failed (busy)"; the CLI said who held it
// and the command that frees it. The core's words reach the script.
func TestAnAgentsBusyUpSaysWhoHoldsTheBox(t *testing.T) {
	got := busyUp(t, busyMessage)
	if got["ok"] != false || got["error"] != "busy" || got["message"] != busyMessage || got["next"] != "frostline down" {
		t.Fatalf("busy up %v", got)
	}
}

func TestABusyUpShowsNoPathOrUnprintableWords(t *testing.T) {
	for _, message := range []string{"/var/lib/frostline/x holds it", "a\x1b[31mb", strings.Repeat("x", 401)} {
		if got := busyUp(t, message); got["message"] != "up failed (busy)" {
			t.Errorf("%.20q: message %v", message, got["message"])
		}
	}
}

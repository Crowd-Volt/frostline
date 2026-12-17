//go:build linux

package run

import (
	"testing"
)

// A net probe's refusal keeps a listed reason; the refusals that would tell the box's own addresses or the administrator's list
// apart read as one (#3333, SEC-3339).
func TestANetProbeRefusalKeepsItsReason(t *testing.T) {
	for _, c := range []struct {
		res           map[string]any
		message, next string
	}{
		{map[string]any{"ok": false, "error": "usage", "message": "Probes require an origin observed on this device."},
			probeNotReachable, ""},
		{map[string]any{"ok": false, "error": "usage", "message": "A probe never reaches this box's own tailnet address.",
			"next": "Run the backend where you run the client and use frostline net forward PORT."},
			probeNotReachable, ""},
		{map[string]any{"ok": false, "error": "usage", "message": "The box administrator must authorize probes to this restricted origin.",
			"next": "Only the box administrator can allow this origin: as root, add the line https://api.test to /etc/frostline/probe-origins"},
			probeNotReachable, ""},
		{map[string]any{"ok": false, "error": "usage", "message": "The device could not use this probe request.", "next": "Check the URL, --method and --contains."},
			"The device could not use this probe request.", "Check the URL, --method and --contains."},
		{map[string]any{"ok": false, "error": "device-failed", "message": "the screen could not be read: dial tcp 192.0.2.4:443: connection refused"},
			"net_probe failed (device-failed)", ""},
		{map[string]any{"ok": false, "error": "tool-failed", "message": "read /home/someone/.cache/x: no such file"},
			"net_probe failed (tool-failed)", ""},
	} {
		out := privateFailure("net_probe", map[string]any{"url": "https://api.test"}, c.res)
		next, _ := out["next"].(string)
		if out["message"] != c.message || next != c.next || out["error"] != c.res["error"] {
			t.Errorf("%v became %v", c.res, out)
		}
	}
}

//go:build linux

package run

import (
	"strings"
	"testing"

	"frostline/codemode/runjson"
)

// The first call on a fresh device, an app that is not added, and a refused call the script did not catch (agent-ax r3 F4 and
// the `other` error class): each answers a class an agent can act on, not `permission` or a generic script error
// (stack/tools/tests/test_codemode_first_call.py, ported). The guest is node running the real prelude against a real Broker
// (guest_bridge_linux_test.go).

func TestGuestFirstCallUpOfAnAppThatIsNotAddedNamesTheAppAndWhatIs(t *testing.T) {
	missing := runjson.Object{
		"ok": false, "cmd": "up", "error": "not-found", "message": "no app called 'MotionProbe'",
		"apps": []any{"TaskBoard", "alice/Bark", "bob/Pantry", "evil/../x/y"},
	}
	run := runGuest(t, "try { d.up({app: 'MotionProbe'}) } catch (e) { return {code: e.code, text: e.message, next: e.next, hint: e.hint} }",
		newDevice(map[string]guestReply{"up": missing}), nil)
	said, _ := run.value(t).(runjson.Object)
	if said["code"] != "not-found" {
		t.Fatalf("said %s", runjson.Encode(said))
	}
	if text, _ := said["text"].(string); !strings.Contains(text, "no app called 'MotionProbe' is added. Added: TaskBoard, alice/Bark, bob/Pantry") {
		t.Fatalf("text %q", text)
	}
	if hint, _ := said["hint"].(string); said["next"] != "frostline app add --help" || !strings.Contains(hint, "--name MotionProbe") {
		t.Fatalf("next %q, hint %q", said["next"], hint)
	}
}

func TestGuestFirstCallARefusedCallTheScriptDidNotCatchIsAUsageErrorNotOther(t *testing.T) {
	for _, script := range []string{"d.device.rotate()", "d.net.probe(7)", "d.record({nope: 1, during: () => {}})"} {
		t.Run(script, func(t *testing.T) {
			run := runGuest(t, script, newDevice(nil), nil)
			if run.status == 0 {
				t.Fatalf("the script ended well:\n%s", run.out)
			}
			if kind := run.broker.Uncaught()["kind"]; kind != "usage" {
				t.Fatalf("uncaught %v, want kind usage\n%s", run.broker.Uncaught(), run.out)
			}
		})
	}
}

func TestGuestFirstCallAScriptBugStaysAScriptError(t *testing.T) {
	run := runGuest(t, "return nothingHere.length", newDevice(nil), nil)
	if run.status == 0 {
		t.Fatalf("the script ended well:\n%s", run.out)
	}
	if kind := run.broker.Uncaught()["kind"]; kind != "other" {
		t.Fatalf("uncaught %v, want kind other\n%s", run.broker.Uncaught(), run.out)
	}
}

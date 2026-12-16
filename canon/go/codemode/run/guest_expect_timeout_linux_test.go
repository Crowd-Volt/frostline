//go:build linux

package run

import (
	"testing"

	"frostline/codemode/runjson"
)

// A met expectation says which timeout it had (agent-ax r3 F5: a saved check passed on a fast backend with the default 10 s and
// failed on a slow one, and nothing in the file or the passing run said so; stack/tools/tests/test_codemode_expect_timeout.py,
// ported). The guest is node running the real prelude against a real Broker (guest_bridge_linux_test.go).

// expectTimeoutMet is the device's report of an expectation met after waitedMS of app time.
func expectTimeoutMet(waitedMS int) runjson.Object {
	return runjson.Object{"met": []any{"visible 'Home'"}, "step": "step", "waited_app_ms": waitedMS}
}

// expectTimeoutTap is the expect part of d.tap("Sign in", {expect: {visible: "Home"<more>}}) when the device met it after
// waitedMS.
func expectTimeoutTap(t *testing.T, more string, waitedMS int) runjson.Object {
	t.Helper()
	device := newDevice(map[string]guestReply{
		"tap-label": runjson.Object{"ok": true, "cmd": "tap-label", "expect": expectTimeoutMet(waitedMS)},
	})
	run := runGuest(t, `return d.tap("Sign in", {expect: {visible: "Home"`+more+`}}).expect`, device, nil)
	answer, ok := run.value(t).(runjson.Object)
	if !ok {
		t.Fatalf("the expect part is no object:\n%s", run.out)
	}
	return answer
}

func TestGuestExpectTimeoutTheDefaultIsNamedInTheReply(t *testing.T) {
	answer := expectTimeoutTap(t, "", 400)
	if !jsonEqual(t, answer["timeout_s"], 10.0) || answer["timeout_default"] != true {
		t.Fatalf("answer %s", runjson.Encode(answer))
	}
	if _, slow := answer["slow"]; slow {
		t.Fatalf("a quick pass is slow: %s", runjson.Encode(answer))
	}
}

func TestGuestExpectTimeoutTheScriptsOwnTimeoutIsReportedAndIsNotADefault(t *testing.T) {
	answer := expectTimeoutTap(t, ", timeout: 20", 400)
	if !jsonEqual(t, answer["timeout_s"], 20.0) {
		t.Fatalf("answer %s", runjson.Encode(answer))
	}
	if _, isDefault := answer["timeout_default"]; isDefault {
		t.Fatalf("a set timeout is called a default: %s", runjson.Encode(answer))
	}
}

func TestGuestExpectTimeoutAPassAfterHalfTheTimeoutSaysItWasSlow(t *testing.T) {
	if got := expectTimeoutTap(t, "", 7900)["slow"]; !jsonEqual(t, got, runjson.Object{"waited_s": 7.9, "timeout_s": 10.0}) {
		t.Fatalf("slow %v", got)
	}
	if got := expectTimeoutTap(t, ", timeout: 20", 12000)["slow"]; !jsonEqual(t, got, runjson.Object{"waited_s": 12.0, "timeout_s": 20.0}) {
		t.Fatalf("slow %v", got)
	}
	if answer := expectTimeoutTap(t, ", timeout: 20", 9000); answer["slow"] != nil {
		t.Fatalf("under half the timeout is slow: %s", runjson.Encode(answer))
	}
}

func TestGuestExpectTimeoutDExpectSaysItToo(t *testing.T) {
	reply := expectTimeoutMet(6000)
	reply["ok"], reply["cmd"] = true, "expect"
	run := runGuest(t, `return d.expect({visible: "Home"})`, newDevice(map[string]guestReply{"expect": reply}), nil)
	answer, _ := run.value(t).(runjson.Object)
	got := []any{answer["timeout_s"], answer["timeout_default"], answer["slow"]}
	if !jsonEqual(t, got, []any{10.0, true, runjson.Object{"waited_s": 6.0, "timeout_s": 10.0}}) {
		t.Fatalf("answer %s", runjson.Encode(answer))
	}
}

//go:build linux

package run

import (
	"slices"
	"strings"
	"testing"

	"frostline/codemode/runjson"
)

// test_codemode_custody_refusal: the core's custody refusal (a device another agent session owns) reaches the script as said,
// for the lifecycle ops whose other failures the broker words itself (PRIVATE_FAILURE_OPS).

func bkCustodyRefusal() runjson.Object {
	return runjson.Object{"ok": false, "error": "permission", "refused_by": "custody",
		"message": "device a-sessb belongs to agent session sessb and this run is agent session sessa's: a Code Mode run acts only on its own session's devices",
		"next":    `use d for your own device, or d.on("NAME") with a device no other agent session owns`}
}

// bkCustodyCall is d.on("a-sessb").PATH() from a run on a-sessa, every verb answered with reply.
func bkCustodyCall(t *testing.T, reply runjson.Object, path string) runjson.Object {
	t.Helper()
	caller := &fakeCaller{reply: func(argv []string) jsonValue {
		answer, _ := runjson.Clone(reply).(runjson.Object)
		if at := slices.Index(argv, "a-sessb"); at >= 0 && at+1 < len(argv) {
			answer["cmd"] = argv[at+1]
		}
		return answer
	}}
	b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "r-custody", Device: "a-sessa"})
	if err != nil {
		t.Fatal(err)
	}
	return handled(t, b, `{"op": "device", "args": {"path": "`+path+`", "options": {}, "device": "a-sessb"}}`)
}

func TestBkStatusAndDownShowTheCoresWords(t *testing.T) {
	for _, path := range []string{"status", "down"} {
		got := bkCustodyCall(t, bkCustodyRefusal(), path)
		if got["ok"] != false || got["error"] != "permission" || got["refused_by"] != "custody" {
			t.Fatalf("%s: %s", path, runjson.Encode(got))
		}
		if got["message"] != bkCustodyRefusal()["message"] || !strings.Contains(runjson.Text(got["next"]), "d.on") {
			t.Fatalf("%s: %s", path, runjson.Encode(got))
		}
	}
}

func TestBkAnyOtherPermissionFailureKeepsTheBrokersWords(t *testing.T) {
	got := bkCustodyCall(t, runjson.Object{"ok": false, "error": "permission", "message": "/var/lib/frostline/x: permission denied"}, "status")
	if strings.Contains(runjson.Text(got["message"]), "/var/lib") {
		t.Fatalf("the core's path reached the script: %s", runjson.Encode(got))
	}
	if _, has := got["refused_by"]; has {
		t.Fatalf("refused_by without custody: %s", runjson.Encode(got))
	}
}

func TestBkAnUnprintableOrLongCustodyMessageIsNotShown(t *testing.T) {
	for _, message := range []string{"a\x1b[31mb", strings.Repeat("x", 401)} {
		refusal := bkCustodyRefusal()
		refusal["message"] = message
		if got := bkCustodyCall(t, refusal, "status"); got["message"] == message {
			t.Fatalf("shown: %q", message)
		}
	}
}

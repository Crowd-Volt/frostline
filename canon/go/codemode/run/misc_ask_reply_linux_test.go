//go:build linux

package run

import (
	"context"
	"testing"

	"frostline/codemode/runjson"
)

// d.device.ask answers what its type declares (answered, waited_s), not only the note; a generic field the verb's reply is not
// reviewed for (launch) stays out (4.38.46 dropped answered; SEC-3340).
func TestADeviceAskReplyKeepsAnsweredAndWaited(t *testing.T) {
	caller := &fakeCaller{reply: func([]string) jsonValue {
		return runjson.Object{"ok": true, "cmd": "device ask", "answered": true, "waited_s": 2.5, "device": "d2", "note": nil,
			"launch": runjson.Object{"token": "0123456789abcdef0123456789abcdef"}}
	}}
	reply := newTestBroker(t, caller, nil).HandleValue(context.Background(), runjson.Object{"op": "device",
		"args": runjson.Object{"path": "device.ask", "options": runjson.Object{"why": "sign in"}}})
	if reply["answered"] != true || reply["waited_s"] != 2.5 || reply["launch"] != nil {
		t.Fatalf("reply %s", runjson.Encode(reply))
	}
}

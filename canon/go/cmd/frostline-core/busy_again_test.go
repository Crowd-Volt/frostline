package main

import (
	"encoding/json"
	"os"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/service"
)

// A device that has its limit of calls takes the next one a moment later. The refusal says so to a script, and at a terminal too: there
// it was the message alone, with nothing to do next (01-02).
func TestAFullDeviceSaysToAskAgain(t *testing.T) {
	t.Parallel()
	if os.Getuid() == 0 {
		t.Skip("root is exempt from the per-account call limit")
	}
	release := make(chan struct{})
	defer close(release)
	b := newBoxWith(t, time.Second, map[string]service.Handler{"look": heldUntil(release, nil)})
	for i := range service.MaxPerUIDPerDevice {
		w := dial(t, b.sock)
		must(t, w.Send(call("look", "d1", `{}`, nil)))
		if _, ok := firstFrame(t, w).(wire.Accepted); !ok {
			t.Fatalf("look %d was not accepted", i+1)
		}
	}
	const hint = "ask the same again in a moment; nothing was sent"
	script := roundTrip(t, b.sock, call("look", "d1", `{}`, nil))
	var said struct {
		Next        *string
		Error, Hint string
	}
	if err := json.Unmarshal([]byte(script.out), &said); err != nil || said.Error != "busy" || said.Hint != hint || said.Next != nil {
		t.Errorf("a script reads %q (%v), want busy, the hint %q and no next", script.out, err, hint)
	}
	person := call("look", "d1", `{}`, nil)
	person.Output = wire.OutputHuman
	r := roundTrip(t, b.sock, person)
	if r.exit == nil || r.exit.Code != 4 || !strings.HasPrefix(r.errText, "frostline: device d1 already has its limit") || !strings.HasSuffix(r.errText, "\n  Hint:  "+hint+"\n") {
		t.Errorf("a terminal reads %q (%+v), want the message and the hint", r.errText, r.exit)
	}
}

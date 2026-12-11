package main

import (
	"context"
	"strings"
	"testing"
	"time"

	"frostline/service"
)

// status names the session started without --device "solo", and a client passes that name back (agent-device, scripts).
// A call that names "solo" is that session's call: its handler sees the same device as a call that names none, so the
// session store key, the box lane, custody and every device-keyed book agree on one name.
func TestSoloNamesTheSessionStartedWithoutADevice(t *testing.T) {
	t.Parallel()
	seen := make(chan string, 4)
	b := newBoxWith(t, time.Second, map[string]service.Handler{"look": func(_ context.Context, c *service.Request) (service.Reply, error) {
		seen <- string(c.Device)
		return service.Reply{}, nil
	}})
	for _, device := range []string{"", "solo"} {
		r := roundTrip(t, b.sock, call("look", device, `{}`, nil))
		if !r.accepted || r.exit == nil || r.exit.Code != 0 {
			t.Fatalf("look on %q: %+v", device, r)
		}
		if got := <-seen; got != "" {
			t.Fatalf("look on %q reached its handler as device %q, want the solo session (\"\")", device, got)
		}
	}
	// Another name is its own device.
	if roundTrip(t, b.sock, call("look", "d1", `{}`, nil)); <-seen != "d1" {
		t.Fatal("a named device lost its name")
	}
	// No device can be up under the name: up --device solo is refused before anything is allocated, as a usage error.
	r := roundTrip(t, b.sock, call("up", "solo", `{"target":"Hello"}`, nil))
	if r.accepted || r.exit == nil || r.exit.Code != 2 || !strings.Contains(r.out+r.errText, "solo is reserved") {
		t.Fatalf("up --device solo: %+v", r)
	}
}

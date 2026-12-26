package observeverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"

	"frostline/api/wire"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// forwardInstall is how a machine that holds the target gets its client (frostline_forward.CLIENT_INSTALL).
const forwardInstall = "on the laptop, run `ssh YOU@BOX frostline connect YOU@BOX | sh` (a team box: run the install line " +
	"`sudo frostline team add NAME` prints)"

// Forward is `net status`: what a device's forwards are and the address it reaches them at, in one reply. A forward is added
// by the client on the machine that holds the target (`net forward`); its box end (the hidden `_forward-agent` step) is started
// through the privileged supervisor and never answers from the core, and the supervisor's note that one ended is its own step.
type Forward struct {
	Host  ports.ForwardHost
	Clock Clock
}

func (f *Forward) begin(c *service.Request) *run {
	return &run{call: c, clock: f.Clock, verb: "net", started: f.Clock.Now(), scale: 1, echo: newObject()}
}

// Status serves net status. It only looks, and a repeat finds what the first call found (the listing also removes the records
// of agents that are gone). A member's own device that was never started has no owner yet: it is answered from what its folder
// holds (a client may arm its forwards before `up`), for a device the member may start, and refused otherwise (StartScoped);
// another member's device is refused by the permission stage.
func (f *Forward) Status(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := f.begin(c)
	if args, ok := service.TypedArguments(c.Args).(*schema.NetStatusArgs); !ok || args == nil {
		return r.failed(fail("usage", "invalid net status arguments")), nil
	}
	if c.Commit != nil {
		if err := c.Commit(); err != nil {
			return r.failed(fail("permission", "net authorization changed")), nil //nolint:nilerr // a refusal is the reply, not an error of the call
		}
	}
	found := f.Host.List(ctx, string(c.Device))
	live, ended := found.Live, found.Ended
	if live == nil {
		live = []json.RawMessage{}
	}
	reply := newObject().set("ok", true).set("device", deviceName(c.Device)).set("address", f.Host.Address(string(c.Device))).set("forwards", live).
		set("next", forwardHint("this device reaches its forwards at address; nothing listens there until a forward is added", string(c.Device)))
	if len(ended) > 0 {
		reply.set("ended", ended)
	}
	return r.finish(reply), nil
}

// deviceName is the device as an answer names it: null for the solo session.
func deviceName(device wire.DeviceID) any {
	if device != "" {
		return string(device)
	}
	return nil
}

// forwardHint is frostline_forward.client_hint: the client runs on any Mac or Linux machine that holds the target.
func forwardHint(what, device string) string {
	if device == "" {
		device = "NAME"
	}
	return fmt.Sprintf("%s (run it on the machine that holds the target: this box, or a laptop or another Linux machine that is logged in once: %s): frostline --device %s net forward 8081",
		what, forwardInstall, device)
}

// forwardHuman is the line of a forward answer, as the CLI's generic renderer wrote it: the command and its first four plain fields.
func forwardHuman(reply *object) string {
	var parts []string
	for _, key := range reply.keys {
		if key == "ok" || key == "cmd" || key == "ms" {
			continue
		}
		raw := reply.values[key]
		if len(parts) == 4 || strings.HasPrefix(string(raw), "[") || strings.HasPrefix(string(raw), "{") {
			continue
		}
		var text string
		switch {
		case string(raw) == "null":
			text = "None"
		case json.Unmarshal(raw, &text) != nil:
			text = string(raw)
		}
		parts = append(parts, key+" "+text)
	}
	if len(parts) == 0 {
		return "✓ net status"
	}
	return "✓ net status · " + strings.Join(parts, ", ")
}

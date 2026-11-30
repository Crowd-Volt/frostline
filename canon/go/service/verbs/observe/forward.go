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
const forwardInstall = "run the install line that `sudo frostline team add NAME` prints on the box (it runs `frostline login INVITE`; " +
	"the box needs team mode, installed with --team; NAME may be your own account)"

// Forward is `forward ls` and `forward address`: what a device's forwards are and the address it reaches them at. A forward is
// added by the client on the machine that holds the target; its box end (`forward agent`) is started through the privileged
// supervisor and never answers from the core, and the supervisor's note that one ended is its own step.
type Forward struct {
	Host  ports.ForwardHost
	Clock Clock
}

// Native is forward, ready to register. Both actions only look, and a repeat finds what the first call found (ls also removes the
// records of agents that are gone). A member's own device that was never started has no owner yet: it is answered from what its
// folder holds (a client may arm its forwards before `up`), for a device the member may start, and refused otherwise (StartScoped);
// another member's device is refused by the permission stage.
func (f *Forward) Native() service.Native {
	return service.Native{Name: "forward", Handle: f.Handle, Repeat: service.Converges, Gate: service.GrantRequired, OwnDevice: true,
		NothingRunningNamed: true, StartScoped: true, NothingRunning: func(c *service.Request) service.Reply {
			reply, _ := f.Handle(context.Background(), c)
			return reply
		}}
}

func (f *Forward) begin(c *service.Request) *run {
	return &run{call: c, clock: f.Clock, verb: "forward", started: f.Clock.Now(), scale: 1, echo: newObject()}
}

// Handle serves forward ls and forward address.
func (f *Forward) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := f.begin(c)
	args, ok := service.TypedArguments(c.Args).(*schema.ForwardArgs)
	if !ok || args.Action == nil {
		return r.failed(fail("usage", "invalid forward arguments")), nil
	}
	action := *args.Action
	if action != "ls" && action != "address" {
		// agent is the box end of a tunnel (the front starts it through the supervisor); ended is the supervisor's own note
		return r.failed(fail("usage", "the service answers only forward ls and forward address")), nil
	}
	for name, given := range map[string]bool{"port": args.Port != nil, "name": args.Name != nil, "localhost": args.Localhost != nil && *args.Localhost,
		"id": args.Id != nil && action == "ls"} {
		if given {
			return r.failed(fail("usage", fmt.Sprintf("forward %s takes no %s", action, name))), nil
		}
	}
	if refused, ok := f.commit(c, r); !ok {
		return refused, nil
	}
	if action == "address" {
		reply := newObject().set("ok", true).set("device", deviceName(c.Device)).set("address", f.Host.Address(string(c.Device))).
			set("note", "this device reaches its forwards at this address; nothing listens there until a forward is added")
		return r.finish(reply, nil), nil
	}
	return f.list(c, r, f.Host.List(ctx, string(c.Device))), nil
}

// commit is the authorization recheck of a call that has a grant; the answer for a device nobody has started is made without one.
func (f *Forward) commit(c *service.Request, r *run) (service.Reply, bool) {
	if c.Commit == nil {
		return service.Reply{}, true
	}
	if err := c.Commit(); err != nil {
		return r.failed(fail("permission", "forward authorization changed")), false
	}
	return service.Reply{}, true
}

func (f *Forward) list(c *service.Request, r *run, found ports.ForwardList) service.Reply {
	live, ended := found.Live, found.Ended
	if live == nil {
		live = []json.RawMessage{}
	}
	reply := newObject().set("ok", true).set("device", deviceName(c.Device)).set("forwards", live).
		set("next", forwardHint("forwards are added by the client on the machine that holds the target", string(c.Device)))
	if len(ended) > 0 {
		reply.set("ended", ended)
	}
	return r.finish(reply, nil)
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
	return fmt.Sprintf("%s (run it from a laptop or any Linux machine that holds the target; log in there once: %s): frostline --device %s forward 8081",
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
		return "✓ forward"
	}
	return "✓ forward · " + strings.Join(parts, ", ")
}

package lifecycleverbs

import (
	"context"
	"fmt"
	"regexp"

	"frostline/api/wire"
	"frostline/domain/status"
	"frostline/schema"
	"frostline/service"
)

// sessionID is an agent session's id (session.Valid): the session's own device is a-ID, at most 16 characters.
var sessionID = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z-]{0,13}$`) //nolint:gochecknoglobals // a compiled constant

// Claim serves the verb `device claim ID`. The core runs as one account, so every device is that account's already: the verb only
// answers that nothing needs claiming (the verb leaves with the team model, in the surface clean-up).
type Claim struct{ Reads }

// Handle answers one claim call.
func (h *Claim) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, ok := typedArgs[schema.DeviceClaimArgs](c.Args)
	if !ok || args.Session == nil || !sessionID.MatchString(*args.Session) {
		return service.Reply{}, failure(wire.CodeUsage, "device claim takes a session id: letters, digits and - (at most 14 characters)")
	}
	device := "a-" + *args.Session
	if c.Device != "" && string(c.Device) != device {
		return service.Reply{}, failure(wire.CodeDenied, fmt.Sprintf("a session claims only its own device (%s); this call is for %s", device, c.Device))
	}
	return h.reply(c, "device claim", started, map[string]any{"ok": true, "device": device, "note": "this box does not record device owners"},
		func(m status.Marks) []string { return []string{m.OK + " " + device + " needs no claim on this box"} })
}

// Native is the verb for the core's registry: a repeat leaves the record as it is.
func (h *Claim) Native() service.Native {
	return service.Native{Name: "device claim", Handle: h.Handle, Repeat: service.Converges}
}

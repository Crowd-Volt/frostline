package lifecycleverbs

import (
	"context"
	"fmt"
	"regexp"
	"slices"

	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/domain/status"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
)

// sessionID is an agent session's id (session.Valid): the session's own device is a-ID, at most 16 characters.
var sessionID = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z-]{0,13}$`) //nolint:gochecknoglobals // a compiled constant

// Claim serves the verb `claim ID`: an agent's own fresh session device (a-ID) becomes its member's before its first
// `up`. A forward is armed only for a device's owner (the forward agent's owner check), and a session's device is owned after its
// first `up`, so without this the agent's first `rn up` had to start and end the device just to own it.
//
// The claim is the ownership record an `up` makes (the core's one store), made in one statement: it never replaces an owner. It
// takes exactly the device named by the call's session id, for the account the call is made as, and nothing else:
//   - the device must be a-ID for the ID the call names (a call that names another device is refused);
//   - a device another account owns (another member's, or the operator's) is refused, and the record stays as it was;
//   - a device that is running with no owner (the service or root started it) is refused, as `up` refuses it: the claim would
//     hand the member someone else's session;
//   - another member's default or tool device (an account may be named a-bob) is refused, as `up` refuses it;
//   - a device the account already owns is answered as owned.
//
// The core cannot read an agent's session records (they are the member's own files), so ID is what the caller says. What that
// lets a member do is what `up` on an unowned a-ID already lets them: take a free session device for themselves.
type Claim struct{ Reads }

// claimNext is what a refused claim says to do instead.
const claimNext = "start a session of your own with frostline mcp, or name a device of yours"

// Handle answers one claim call.
func (h *Claim) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, ok := typedArgs[schema.ClaimArgs](c.Args)
	if !ok || args.Session == nil || !sessionID.MatchString(*args.Session) {
		return service.Reply{}, failure(wire.CodeUsage, "claim takes a session id: letters, digits and - (at most 14 characters)")
	}
	device := "a-" + *args.Session
	if c.Device != "" && string(c.Device) != device {
		return service.Reply{}, failure(wire.CodeDenied, fmt.Sprintf("a session claims only its own device (%s); this call is for %s", device, c.Device))
	}
	p := c.Principal
	if (p.Role != principal.RoleMember && p.Role != principal.RoleAdmin) || p.Account == "" {
		return service.Reply{}, failure(wire.CodeDenied, "claim is for the box's people, not the service")
	}
	if !c.Team {
		return h.reply(c, "claim", started, map[string]any{"ok": true, "device": device, "note": "this box does not record device owners"},
			func(m status.Marks) []string { return []string{m.OK + " " + device + " needs no claim on this box"} })
	}
	if refusal, err := h.claimable(ctx, device, p.Account); err != nil || refusal != "" {
		if err != nil {
			return service.Reply{}, failure(wire.CodeDeviceFailure, "the device's owner could not be read; nothing was done")
		}
		return service.Reply{}, failure(wire.CodeDenied, refusal+" ("+claimNext+")")
	}
	owned, err := h.ClaimDevice(ctx, device, p.Account)
	if err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the device's owner could not be recorded; nothing was done")
	}
	if !owned {
		return service.Reply{}, failure(wire.CodeDenied, "device "+device+" belongs to another account, so it cannot be claimed ("+claimNext+")")
	}
	return h.reply(c, "claim", started, map[string]any{"ok": true, "device": device, "owner": p.Account},
		func(m status.Marks) []string { return []string{m.OK + " " + device + " is yours"} })
}

// claimable says why a device may not be claimed by account ("" when it may): what `up` refuses on a device nobody owns.
func (h *Claim) claimable(ctx context.Context, device, account string) (string, error) {
	owners, err := h.Owners(ctx)
	if err != nil {
		return "", err
	}
	if _, found := owners[device]; found {
		return "", nil // an owner's record is decided by the store: theirs is answered as owned, another's as taken
	}
	holders, err := authz.ReservedBy(device, h.Facts)
	if err != nil {
		return "", fmt.Errorf("members: %w", err)
	}
	if slices.ContainsFunc(holders, func(m string) bool { return m != account }) {
		return "device " + device + " is another member's default device, so it cannot be claimed", nil
	}
	all, err := h.load(ctx)
	if err != nil {
		return "", err
	}
	judge := h.Judge()
	running := func(s *stored) bool { // a record still launching has no supervisor yet: the judge calls it alive while it is fresh
		return s.device() == device && !terminal(str(s.doc, "state")) && judge.Judge(&s.rec) == service.Alive
	}
	if slices.ContainsFunc(all, running) {
		return "device " + device + " is running and was started outside a member's account, so it belongs to the admins", nil
	}
	return "", nil
}

// Native is the verb for the core's registry: a repeat leaves the record as it is.
func (h *Claim) Native() service.Native {
	return service.Native{Name: "claim", Handle: h.Handle, Repeat: service.Converges, Gate: service.GrantRequired}
}

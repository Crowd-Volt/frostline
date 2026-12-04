package service

import (
	"encoding/json"
	"fmt"
	"slices"

	"frostline/api/wire"
	"frostline/schema"
	"frostline/service/authz"
	"frostline/session"
)

// AgentSessions is the account's agent session book (session.Store): the sessions that own a device, by the a-ID name or by
// the device their record names.
type AgentSessions interface {
	Owners(device string) []session.ID
}

// ArgReach is one catalog argument of a verb that names something besides the call's own device: its name, its spelling and its
// reach (schema.Argument.Reach). The manifest keeps them for every verb (ManifestFromSchema); the custody check reads only them.
type ArgReach struct {
	Arg, Flag string
	Reach     schema.Reach
}

// custodyRule is the refused_by a custody refusal carries: the Code Mode broker and the MCP server show its words as said.
const custodyRule = "custody"

// custodyRefusal is why an agent's call may not run, or nil. The check is keyed on the call being an agent's (RunOwnerOnly: every
// process under `frostline mcp` and every Code Mode inner call, whatever origin marker also came with it; REVIEW-2006 G1, G2), not
// on the origin label. Such a call acts for one agent session (wire.Call.Session; none for a run started outside one). It may reach
// its own session's devices and any device of the account no other agent session owns (the skill's d.on("b"): another device of
// yours), never a device another agent session owns, and never every device at once. The check reads the call's device and every
// device its arguments name, for every verb: no verb opts out, and a handler never runs on a call it refuses.
//
// Threat model: this confines an agent limited to MCP execute, which sets no environment and starts no process. The session and
// the markers come from the caller's environment, so a shell-capable agent of the same account is not isolated by it; that is
// the tenancy model's job.
func (s *Server) custodyRefusal(c *Caller, w *wire.Call, verb *Verb) *authz.Denial {
	if !c.RunOwnerOnly {
		return nil
	}
	devices := []string{}
	if w.Device != "" {
		devices = append(devices, string(w.Device))
	}
	if len(verb.Reaches) > 0 {
		var args map[string]json.RawMessage
		if err := json.Unmarshal(w.Args, &args); err != nil {
			return &authz.Denial{Rule: custodyRule, Message: "an agent's call could not be read for its device check", Next: "frostline help " + string(w.Verb)}
		}
		for _, reach := range verb.Reaches {
			flag := string(w.Verb) + " " + reach.Flag
			raw, given := args[reach.Arg]
			if !given || string(raw) == "null" || string(raw) == "false" {
				continue
			}
			var value string
			if reach.Reach != schema.ReachEvery && json.Unmarshal(raw, &value) != nil { // fail closed: a name is a string (REVIEW-2006b H3)
				return &authz.Denial{Rule: custodyRule, Message: "an agent's call gives " + flag + " a value that is not a name", Next: "frostline help " + string(w.Verb)}
			}
			switch reach.Reach {
			case schema.ReachEvery:
				return &authz.Denial{Rule: custodyRule,
					Message: "an agent session's call cannot use " + flag + ": it reaches every device, other agent sessions' too",
					Next:    "stop your own device with d.down(), or run frostline " + flag + " from a shell"}
			case schema.ReachRun:
				return &authz.Denial{Rule: custodyRule,
					Message: "an agent session's call cannot use " + flag + ": it names a run, which may be another agent session's",
					Next:    "run frostline " + flag + " from a shell"}
			case schema.ReachSession:
				devices = append(devices, session.DeviceOf(session.ID(value)))
			case schema.ReachDevice, schema.ReachSnapshotOrDevice: // a snapshot's custody is the state verbs'
				devices = append(devices, value)
			case schema.ReachNone, schema.ReachSnapshot:
			}
		}
	}
	for _, device := range devices {
		if s.foreign(device, w.Session) {
			mine := "this call belongs to no agent session"
			if w.Session != "" {
				mine = "this call is agent session " + w.Session + "'s"
			}
			return &authz.Denial{Rule: custodyRule,
				Message: fmt.Sprintf("device %s belongs to another agent session and %s: an agent acts only on its own session's devices", device, mine),
				Next:    "use d for your own device, or d.on(\"NAME\") with a device no other agent session owns"}
		}
	}
	return nil
}

// foreign says whether an agent session other than caller owns device and caller does not own it too. An a-ID is its named
// session's alone (session.Store.Owners).
func (s *Server) foreign(device, caller string) bool {
	owners := []session.ID{}
	if named, ok := session.NamedOwner(device); ok {
		owners = append(owners, named)
	} else if s.cfg.AgentSessions != nil {
		owners = s.cfg.AgentSessions.Owners(device)
	}
	return len(owners) > 0 && (caller == "" || !slices.Contains(owners, session.ID(caller)))
}

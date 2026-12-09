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
	// Holding says how session id holds device: its role ("session", "started") and what ends it; "" for a device it does not hold.
	Holding(id session.ID, device string) (role, ends string)
	// ClaimStarted records a device session id's run started (session.Store.ClaimStarted): session.ErrOwned when another session
	// owns it.
	ClaimStarted(id session.ID, started *session.Started) error
	// MarkUsed marks used the sessions a launch of device starts something of (session.Store.MarkUsed).
	MarkUsed(device string, caller session.ID) error
	// Launched settles that claim with the run the launch made, "" for a failed launch (session.Store.Launched).
	Launched(id session.ID, device, run string) error
	// Release ends every session's ended claim of device after a person wrote its saved data (session.Store.Release).
	Release(device string) error
	// WithCurrent is the book that asks current which run a device runs now (session.Store.WithCurrent).
	WithCurrent(current session.Current) *session.Store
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
			case schema.ReachDevice: // a fork's new device too (fork NAME)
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
			next := "use d for your own device, or d.on(\"NAME\") with a device no other agent session owns"
			if s.startedByAnother(device) { // a person frees what a run started, never an a-ID or a device a record names (REVIEW-2180 F2)
				next += "; a device another agent session started stays that session's while it is away, until that session ends " +
					"(a --keep session about 7 days after it left). Only a person can free it sooner: ask the person to run, in a shell, " +
					"frostline --device " + device + " up APP (its saved data becomes theirs) or frostline --device " + device +
					" state clear APP"
			}
			return &authz.Denial{Rule: custodyRule,
				Message: fmt.Sprintf("device %s belongs to another agent session and %s: an agent acts only on its own session's devices", device, mine),
				Next:    next}
		}
	}
	return nil
}

// startedByAnother says whether device is one an agent session's run started (a claim that holds), the kind a person frees.
func (s *Server) startedByAnother(device string) bool {
	if s.cfg.AgentSessions == nil || session.IsSessionDevice(device) {
		return false
	}
	for _, owner := range s.cfg.AgentSessions.Owners(device) {
		if role, _ := s.cfg.AgentSessions.Holding(owner, device); role == "started" {
			return true
		}
	}
	return false
}

// holding is how caller's session holds device (AgentSessions.Holding); a call of no session holds every device no session owns.
func (s *Server) holding(device, caller string) (role, ends string, mine bool) {
	if caller == "" {
		return "", "", s.ownerless(device)
	}
	if s.cfg.AgentSessions == nil {
		return "", "", !s.foreign(device, caller)
	}
	role, ends = s.cfg.AgentSessions.Holding(session.ID(caller), device)
	return role, ends, role != ""
}

// ownerless says whether no agent session owns device.
func (s *Server) ownerless(device string) bool {
	if _, named := session.NamedOwner(device); named {
		return false
	}
	return s.cfg.AgentSessions == nil || len(s.cfg.AgentSessions.Owners(device)) == 0
}

// claim records a device as started by caller's session (AgentSessions.ClaimStarted); nil without a book or a session.
func (s *Server) claim(caller string, started *session.Started) error {
	if s.cfg.AgentSessions == nil || caller == "" {
		return nil
	}
	return s.cfg.AgentSessions.ClaimStarted(session.ID(caller), started) //nolint:wrapcheck // the store's words are the refusal's
}

// markUsed marks used the sessions a launch of device starts something of (AgentSessions.MarkUsed); nil without a book.
func (s *Server) markUsed(device, caller string) error {
	if s.cfg.AgentSessions == nil {
		return nil
	}
	return s.cfg.AgentSessions.MarkUsed(device, session.ID(caller)) //nolint:wrapcheck // the store's own words
}

// launched settles caller's claim of device with the run its launch made (AgentSessions.Launched).
func (s *Server) launched(device, caller, run string) error {
	if s.cfg.AgentSessions == nil || caller == "" {
		return nil
	}
	return s.cfg.AgentSessions.Launched(session.ID(caller), device, run) //nolint:wrapcheck // the store's own words
}

// release ends every agent session's ended claim of device a person's call wrote (AgentSessions.Release).
func (s *Server) release(device string) error {
	if s.cfg.AgentSessions == nil {
		return nil
	}
	return s.cfg.AgentSessions.Release(device) //nolint:wrapcheck // the store's own words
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

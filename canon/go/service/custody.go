package service

import (
	"encoding/json"
	"fmt"
	"maps"
	"slices"

	"frostline/api/wire"
	"frostline/ports"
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
	// Client is the MCP client of the agent session that owns device, nil for none (session.Store.Client).
	Client(device string) *session.Client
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
// its own session's devices and any named device of the account no other agent session owns (the skill's d.on("b"): another
// device of yours), never a device another agent session owns, and never every device at once. The session started without
// --device (named "", "solo" or its store key @solo, by the call or by an argument) is the person's: an agent session's call
// reaches it only while that session names it (frostline mcp --device solo), and so never starts it either; a call of no agent
// session (the person's own `frostline run` from a shell) reaches it while no agent session names it, as any device no agent
// session owns (soloRefusal). That check runs for every verb but the few that never touch a device (deviceFree). The agent book
// keeps the session under its reserved name, solo (bookName). The check reads the call's device and every device its arguments
// name, for every verb: no verb opts out, and a handler never runs on a call it refuses.
//
// Threat model: this confines an agent limited to MCP execute, which sets no environment and starts no process. The session and
// the markers come from the caller's environment, so a shell-capable agent of the same account is not isolated by it; that is
// the tenancy model's job.
func (s *Server) custodyRefusal(c *Caller, w *wire.Call, verb *Verb) *authz.Denial {
	if !c.RunOwnerOnly {
		return nil
	}
	devices := []string{}
	// callSolo: the call's own device is the session started without --device ("solo" itself reaches here only on up, which the
	// device name check then refuses); argSolo: an argument names it; byArgument: the verb names the device it touches by an argument.
	callSolo, argSolo, byArgument := false, false, false
	if soloName(string(w.Device)) {
		callSolo = !DeviceFree(verb.Name)
	} else {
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
				byArgument = byArgument || namesByArgument(verb.Name, reach.Arg, args)
				if soloName(value) {
					argSolo = true
				} else {
					devices = append(devices, value)
				}
			case schema.ReachNone, schema.ReachSnapshot:
			}
		}
	}
	if argSolo || callSolo && !byArgument {
		if d := s.soloRefusal(w); d != nil {
			return d
		}
	}
	for _, device := range devices {
		if s.foreign(device, w.Session) {
			if s.unreadable(device) {
				return unreadableDenial(device)
			}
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

// deviceFree are the verbs that never touch a device, the only ones an agent's call naming no device runs without the check of
// the session started without --device: every other verb, a new one too, is checked. Each says why it is free.
var deviceFree = map[string]bool{ //nolint:gochecknoglobals // a fixed table
	"version":      true, // the kit's own version and licence
	"device types": true, // the catalog of device types the kit can start
	"device list":  true, // a listing an agent's call sees only its own session's rows of (Caller.Holds)
	"device claim": true, // names its device by session (reach: session), which the check above reads
	"app add":      true, // the account's app library, not a device
	"app list":     true, // the account's app library
	"app remove":   true, // the account's app library
	"_blob":        true, // the content-addressed upload store
	"_enroll":      true, // the account's enrolment
}

// deviceArgument are the verbs that, in the actions listed, name the device they touch by an argument, not by the call's device:
// such a call naming no device reaches the device its argument names, which the check reads (solo names included), not the
// session started without --device. A Code Mode step's own store call reads its device's record this way (`device appearance`).
// Their other actions use that argument for something else (a run, a count, a cursor), so they keep the call device's check.
var deviceArgument = map[string]struct { //nolint:gochecknoglobals // a fixed table
	arg     string
	actions []string
}{"_session": {arg: "device", actions: []string{"get", "put", "merge", "prepared-take", "prepared-refill"}}}

// namesByArgument says whether verb's argument arg names the device the call touches, for the action args give (deviceArgument).
func namesByArgument(verb, arg string, args map[string]json.RawMessage) bool {
	by, ok := deviceArgument[verb]
	if !ok || by.arg != arg {
		return false
	}
	var action string
	return json.Unmarshal(args["action"], &action) == nil && slices.Contains(by.actions, action)
}

// DeviceFree says whether verb never touches a device (deviceFree): the custody tests read the same table.
func DeviceFree(verb string) bool { return deviceFree[verb] }

// DeviceFreeVerbs are deviceFree's verbs, sorted: a test holds each to be a verb the core serves.
func DeviceFreeVerbs() []string { return slices.Sorted(maps.Keys(deviceFree)) }

// soloName says whether a device name names the session started without --device: none, its reserved name, or its store key.
func soloName(device string) bool {
	return device == "" || device == ports.SoloDevice || device == soloStoreKey
}

// soloStoreKey is the session store's key of the session started without --device (hostfacts.SoloSessionKey).
const soloStoreKey = "@solo"

// soloRefusal is why a call of an agent (RunOwnerOnly) may not reach the session started without --device, or nil. An agent
// session's call reaches it only while that session names it (frostline mcp --device solo: role "session" in the book; an agent
// never starts it, so it never holds it as started). A call of no agent session is the person's own script run from a shell (every
// MCP and serve path carries a session), which reaches it while no agent session names it, as on a device no session owns.
func (s *Server) soloRefusal(w *wire.Call) *authz.Denial {
	if w.Session == "" && s.ownerless(ports.SoloDevice) {
		return nil
	}
	if w.Session != "" && s.cfg.AgentSessions != nil {
		if role, _ := s.cfg.AgentSessions.Holding(session.ID(w.Session), ports.SoloDevice); role == "session" {
			return nil
		}
	}
	if s.unreadable(ports.SoloDevice) {
		return unreadableDenial(ports.SoloDevice)
	}
	mine := "this call belongs to no agent session, and an agent session names it"
	if w.Session != "" {
		mine = "this call is agent session " + w.Session + "'s, which does not name it"
	}
	return &authz.Denial{Rule: custodyRule,
		Message: "the device started without --device (solo) is the person's, and " + mine + ": an agent acts only on its own session's devices",
		Next:    "use d for your own device, or d.on(\"NAME\") with a named device no other agent session owns; to give an agent that device, the person starts its server with frostline mcp --device solo"}
}

// bookName is device's name in the agent session book: the session started without --device is kept under its reserved name,
// solo, which no device can take (authz.DeviceNameError) and which the session store reads as that session.
func bookName(device string) string {
	if device == "" {
		return ports.SoloDevice
	}
	return device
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
	return holdingIn(s.ownerBook(), device, caller)
}

// unreadable says whether who owns device could not be read (session.IsUnreadable): a refusal then says so, not that another
// session owns it. Asked only of a device the check already refuses, so it adds a read only to a refusal.
func (s *Server) unreadable(device string) bool {
	book := s.ownerBook()
	return book != nil && slices.ContainsFunc(book.Owners(device), session.IsUnreadable)
}

// unreadableDenial is the custody refusal of a device whose owners could not be read: the check fails closed.
func unreadableDenial(device string) *authz.Denial {
	return &authz.Denial{Rule: custodyRule,
		Message: "the agent session records could not be read, so who owns device " + device + " is not known: an agent's call on it is refused until they can be",
		Next:    "try the call again; if it repeats, the account cannot read its Frostline state's sessions folder (its open file limit, or the folder's permissions)"}
}

// ownerless says whether no agent session owns device.
func (s *Server) ownerless(device string) bool { return ownerlessIn(s.ownerBook(), device) }

// OwnerBook is what custody reads of who owns a device: the agent session book (AgentSessions), or one read of it for one call
// (session.Book).
type OwnerBook interface {
	Owners(device string) []session.ID
	Holding(id session.ID, device string) (role, ends string)
	Client(device string) *session.Client
}

// ownerBook is the server's agent session book, nil for none.
func (s *Server) ownerBook() OwnerBook {
	if s.cfg.AgentSessions == nil {
		return nil
	}
	return s.cfg.AgentSessions
}

// OwnerLookups are custody's device lookup (Caller.SetCustody's holding) and agent client (Request.AgentClient) read from book: the
// server's own, on its agent session book, or a test's.
func OwnerLookups(book OwnerBook) (holding func(device, caller string) (role, ends string, mine bool), client func(device string) *session.Client) {
	return func(device, caller string) (string, string, bool) { return holdingIn(book, device, caller) },
		func(device string) *session.Client { return clientIn(book, device) }
}

// ownerPass is OwnerLookups on one read of the server's agent session book (session.Book), for a call that asks of every row
// (Request.OwnersOnce); the book itself when it cannot be read once.
func (s *Server) ownerPass() (holding func(device, caller string) (role, ends string, mine bool), client func(device string) *session.Client) {
	book := s.ownerBook()
	if once, ok := book.(interface{ Book() *session.Book }); ok {
		book = once.Book()
	}
	return OwnerLookups(book)
}

func holdingIn(book OwnerBook, device, caller string) (role, ends string, mine bool) {
	device = bookName(device)
	if caller == "" {
		return "", "", ownerlessIn(book, device)
	}
	if book == nil {
		return "", "", !foreignIn(book, device, caller)
	}
	role, ends = book.Holding(session.ID(caller), device)
	return role, ends, role != ""
}

func ownerlessIn(book OwnerBook, device string) bool {
	if _, named := session.NamedOwner(device); named {
		return false
	}
	return book == nil || len(book.Owners(device)) == 0
}

func clientIn(book OwnerBook, device string) *session.Client {
	if book == nil {
		return nil
	}
	return book.Client(device)
}

// claim records a device as started by caller's session (AgentSessions.ClaimStarted); nil without a book or a session.
func (s *Server) claim(caller string, started *session.Started) error {
	if s.cfg.AgentSessions == nil || caller == "" {
		return nil
	}
	started.Name = bookName(started.Name)
	started.Owned = started.Name == ports.SoloDevice                     // never an agent's started device: only re-checked as its session's (soloRefusal)
	return s.cfg.AgentSessions.ClaimStarted(session.ID(caller), started) //nolint:wrapcheck // the store's words are the refusal's
}

// markUsed marks used the sessions a launch of device starts something of (AgentSessions.MarkUsed); nil without a book.
func (s *Server) markUsed(device, caller string) error {
	if s.cfg.AgentSessions == nil {
		return nil
	}
	return s.cfg.AgentSessions.MarkUsed(bookName(device), session.ID(caller)) //nolint:wrapcheck // the store's own words
}

// launched settles caller's claim of device with the run its launch made (AgentSessions.Launched).
func (s *Server) launched(device, caller, run string) error {
	if s.cfg.AgentSessions == nil || caller == "" {
		return nil
	}
	return s.cfg.AgentSessions.Launched(session.ID(caller), bookName(device), run) //nolint:wrapcheck // the store's own words
}

// release ends every agent session's ended claim of device a person's call wrote (AgentSessions.Release).
func (s *Server) release(device string) error {
	if s.cfg.AgentSessions == nil {
		return nil
	}
	return s.cfg.AgentSessions.Release(bookName(device)) //nolint:wrapcheck // the store's own words
}

// foreign says whether an agent session other than caller owns device and caller does not own it too. An a-ID is its named
// session's alone (session.Store.Owners).
func (s *Server) foreign(device, caller string) bool { return foreignIn(s.ownerBook(), device, caller) }

func foreignIn(book OwnerBook, device, caller string) bool {
	owners := []session.ID{}
	if named, ok := session.NamedOwner(device); ok {
		owners = append(owners, named)
	} else if book != nil {
		owners = book.Owners(device)
	}
	return len(owners) > 0 && (caller == "" || !slices.Contains(owners, session.ID(caller)))
}

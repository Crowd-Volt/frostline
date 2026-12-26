package service

import (
	"errors"

	"frostline/api/wire"
	"frostline/domain/nextstep"
	"frostline/domain/principal"
	"frostline/session"
)

// Caller is who a call is made as, built once by serveCall (NewCaller) and carried by the Request. The core runs as one
// account and admits only that account's own processes, so a caller has no role: the call's origin is the only thing that narrows it.
type Caller struct {
	// holding is how the call's session holds a device (Server.holding), set by serveCall; nil reaches no session's book.
	holding func(device, caller string) (role, ends string, mine bool)
	// claim records a device an agent's call starts in its session's record (Server.claim), set by serveCall.
	claim func(caller string, started *session.Started) error
	used  func(device, caller string) error
	// launched settles that claim with the run the launch made, or drops it for a failed launch (Server.launched).
	launched func(device, caller, run string) error
	// release ends every agent session's ended claim of a device a person's call wrote (Server.release).
	release func(device string) error
	// shell is the record of Session when its agent started the call's process from its own shell, else nil (Server.fromShell), set by serveCall.
	shell func() *session.Record
	// joins is the launch token of the claim a fork made of the device its lent up launches (JoinClaim): that up's claim is the
	// fork's, one launch, not a second launch of the device by the session (session.ErrLaunching).
	joins string
	// share is the account's call share now (Server.callShare), set by serveCall; nil in a call the server did not make.
	share func() Limit
	// private is what the call can do with private devices (custody.go SetKey), set by serveCall; nil in a core that keeps none.
	private *keyring
	// Origin is where the call came from (the CLI, serve, Code Mode, MCP); a restricted origin only narrows what the call may do.
	Origin wire.Origin
	// Session is the agent session the call acts for (wire.Call.Session), "" for a call made outside one. A fork records the
	// devices it starts as this session's.
	Session string
	// Principal is the admitted peer: the core's own account.
	Principal principal.Principal
	// RunOwnerOnly marks a call a script or an agent makes (Code Mode, MCP, or a caller that asks): ps hides leftovers and the
	// Python steps answer as a run's. Which devices a Code Mode call may reach is custody.go's check, on the origin and the session.
	RunOwnerOnly bool
	// Pinned marks a call made through a token pinned to a device (wire.Call.Pinned, which serve's transport sets from the token):
	// the request's device is then that device, and the call reaches only the snapshots recorded as saved from it.
	Pinned bool
}

// NewCaller is the one place a caller's facts are put together: the admitted principal, the declared origin, whether the call is
// owner-only (it is, whenever it comes from Code Mode) and whether a device-pinned token made it.
func NewCaller(p principal.Principal, origin wire.Origin, runOwnerOnly, pinned bool, session string) Caller {
	return Caller{Principal: p, Origin: origin, RunOwnerOnly: runOwnerOnly || origin == wire.OriginCodeMode, Pinned: pinned, Session: session}
}

// Foreign says whether an agent's call (RunOwnerOnly, as custody.go keys it) may not reach a record that agent session owner made
// ("" for a record no session made): the device custody rule for records. A call reaches its own session's and those no session
// made.
func (c *Caller) Foreign(owner string) bool {
	return c.RunOwnerOnly && owner != "" && owner != c.Session
}

// Holds says whether an agent's call lists device as its session's (DESIGN-multidev 4a.6), with its role ("session", "started")
// and what ends it: an agent session lists only its own devices, and a run of no session only those no session owns. Every
// device is held, with no role, for a call that is not an agent's. A script the agent's own shell runs lists both: its session's
// devices, and those no session owns, as before the core knew whose shell it is.
func (c *Caller) Holds(device string) (role, ends string, mine bool) {
	if !c.RunOwnerOnly || c.holding == nil {
		return "", "", true
	}
	role, ends, mine = c.holding(device, c.Session)
	if !mine && c.FromShell() {
		_, _, mine = c.holding(device, "")
	}
	return role, ends, mine
}

// Owns says whether device is the call's own agent session's, its own or one that it started; known is false for a call that carries no
// session: nobody can say whose a person's shell is.
func (c *Caller) Owns(device string) (own, known bool) {
	if c.Session == "" || c.holding == nil {
		return false, false
	}
	role, _, _ := c.holding(device, c.Session)
	return role != "", true
}

// AgentOwned says whether an agent session other than an a-ID's own owns device: one its run started, or one its record names.
// False without a custody lookup (a handler's test) and for an a-ID, which is its session's by name.
func (c *Caller) AgentOwned(device string) bool {
	if c.holding == nil || device == "" || session.IsSessionDevice(device) {
		return false
	}
	_, _, free := c.holding(device, "")
	return !free
}

// SetCustody gives c its device lookup, its claim, the claim's settling and the release of claims a person's write ends
// (serveCall gives Server.holding, Server.claim, Server.launched and Server.release; a handler's test its own).
func (c *Caller) SetCustody(holding func(device, caller string) (role, ends string, mine bool), claim func(caller string, started *session.Started) error,
	launched func(device, caller, run string) error, release func(device string) error) {
	c.holding, c.claim, c.launched, c.release = holding, claim, launched, release
}

// SetShell gives c the question whose agent's own shell its process is of: its session's record, or nil (serveCall gives Server.fromShell).
func (c *Caller) SetShell(shell func() *session.Record) { c.shell = shell }

// FromShell says that the call comes from a shell of the agent whose session it carries, by the kernel's word on its process
// (session.Store.ShellOf), never by what its environment says.
func (c *Caller) FromShell() bool { return c.shellSession() != nil }

func (c *Caller) shellSession() *session.Record {
	if c.Session == "" || c.shell == nil {
		return nil
	}
	return c.shell()
}

// GoesWithSession says that device is the own one of the session whose agent's shell the call comes from, the one a command there means
// when it names none: it goes down after the agent has left. DATA says that its saved app data goes then too, as it does for every session
// that nobody gave a name (session.Teardown.Down).
func (c *Caller) GoesWithSession(device string) (goes, data bool) {
	record := c.shellSession()
	if record == nil || device == "" || device != record.DeviceName() {
		return false, false
	}
	return true, record.Anon
}

// Claims says whether what the call starts is its agent session's: an agent's call (RunOwnerOnly) that carries a session, and any
// command of that agent's own shell.
func (c *Caller) Claims() bool { return c.Session != "" && (c.RunOwnerOnly || c.FromShell()) }

// SetUse gives c the marking of the sessions a launch starts something of (serveCall gives Server.markUsed; a handler's test its own).
func (c *Caller) SetUse(used func(device, caller string) error) { c.used = used }

// MarkUsed marks used, before a launch of device, every agent session it starts something of (session.Store.MarkUsed): an unused
// session is ended without a teardown, so it must not be one once a device of it may be up. A launch of an a-ID whose session
// ended unused a moment ago is refused, whoever asks: nothing would ever stop it. Otherwise an agent's call that cannot mark
// fails, and a person's goes on (a session record it cannot write is no reason to refuse a person's own launch).
func (c *Caller) MarkUsed(device string) *Failure { return c.markUsed(device, c.Session) }

// MarkLaunched is MarkUsed for a launch the runtime publishes itself (a flow's cold launch: the _session put of a new run), which
// names no caller session.
func (c *Caller) MarkLaunched(device string) *Failure { return c.markUsed(device, "") }

func (c *Caller) markUsed(device, caller string) *Failure {
	if c.used == nil {
		return nil
	}
	err := c.used(device, caller)
	switch {
	case err == nil:
		return nil
	case errors.Is(err, session.ErrSessionEnded):
		f := Fail(ClassSession, err.Error())
		named, _ := session.NamedOwner(device)
		f.Step = nextstep.Words("mcp --session " + string(named) + " resumes that session, and then this up works; or use a device of another name")
		return f
	case c.RunOwnerOnly && caller != "":
		return Fail(ClassSession, "agent session "+caller+" could not be marked used before device "+device+" starts: "+err.Error())
	}
	return nil
}

// CallShare is the account's call share as this call sees it (limit "calls"): how many calls the account may hold at once and how
// many it holds, this one among them unless it takes no place of the share (doctor, device list). False for a call the server did
// not make (tests) and for root, whom no share holds.
func (c *Caller) CallShare() (Limit, bool) {
	if c.share == nil || c.Principal.UID == 0 {
		return Limit{}, false
	}
	return c.share(), true
}

// SetShare gives c the read of its account's call share (serveCall gives Server.callShare; a handler's test its own).
func (c *Caller) SetShare(share func() Limit) { c.share = share }

// PersonWrote ends every agent session's ended claim of device once a person's call (no agent session's: not owner-only, no
// session) has written the device's saved data (state restore, state clear): the data is the person's now, so no session's end
// clears it (REVIEW-2008d N5). An agent's own write keeps its claim, and so does a session keeper's teardown, which carries its
// session (session.Teardown) and runs while the keeper holds that session's lock: releasing there would wait on that lock under
// the account's claims lock, and the keeper waits on this call. A failure to record is said, never fatal to the write: the claim
// then lasts until its session ends.
func (c *Caller) PersonWrote(device string) error {
	if c.RunOwnerOnly || c.Session != "" || c.release == nil { // "" is the session started without --device (custody.go bookName)
		return nil
	}
	return c.release(device)
}

// JoinClaim makes the claim this call's launch makes (ClaimStarted) the one a fork made with launch token LAUNCH (Claim): the
// fork's lent up launches the device its fork claimed.
func (c *Caller) JoinClaim(launch string) { c.joins = launch }

// LeaveCustody makes a launch this call asks for claim nothing: `relaunch` starting again a device its session does not
// hold, which must leave it as unowned as it found it.
func (c *Caller) LeaveCustody() { c.claim, c.launched = nil, nil }

// Launched settles the claim ClaimStarted made once the launch has answered: run is the device session it made, "" a launch that
// failed, whose claim is dropped so the name is not held (REVIEW-2017 K1, K2). A failure to record is said, never fatal to the
// launch: the claim then lapses after its launch window.
func (c *Caller) Launched(device, run string) error {
	if !c.Claims() || c.launched == nil { // "" is the session started without --device (custody.go bookName)
		return nil
	}
	return c.launched(device, c.Session, run)
}

// ClaimStarted makes device its session's before an agent's call starts it (DESIGN-multidev 4a.1): the session owns it from now
// on and its end stops it; one that the agent's own shell starts stays up after it (session.EndsDown). It answers the claim's launch token, which the launch writes into its run's record ("" for none:
// session.Store.ClaimStarted), and nil for a call that is not an agent session's; the custody refusal when another session owns
// the device, and a session failure when the record could not take it. FOUND says the device already held saved app data.
func (c *Caller) ClaimStarted(device string, found bool) (string, *Failure) {
	started := &session.Started{Name: device, Ends: session.EndsSession, Found: found, Launch: c.joins}
	if c.FromShell() {
		started.Ends = session.EndsDown
	}
	if f := c.Claim(started); f != nil {
		return "", f
	}
	return started.Launch, nil
}

// Claim is ClaimStarted with what ends the device and where it came from: a fork's claim names its parent, what ends it and the
// script run it ends with (session.Store.ClaimStarted, which sets started.Launch).
func (c *Caller) Claim(started *session.Started) *Failure {
	device := started.Name
	if f := c.MarkUsed(device); f != nil {
		return f
	}
	if !c.Claims() || c.claim == nil { // "" is the session started without --device (custody.go bookName)
		return nil
	}
	if err := c.claim(c.Session, started); errors.Is(err, session.ErrOwned) {
		return CustodyFailure(c, "device "+device)
	} else if errors.Is(err, session.ErrNotNamed) { // the session started without --device, which this session stopped naming
		f := Fail(ClassPermission, "the device started without --device (solo) is the person's, and agent session "+c.Session+
			" does not name it: an agent acts only on its own session's devices")
		f.Step = nextstep.Words("use d for your own device").Hint(soloToAgent)
		return f.WithText("refused_by", custodyRule)
	} else if err != nil {
		return Fail(ClassSession, "agent session "+c.Session+" could not record device "+device+" as its own: "+err.Error())
	}
	return nil
}

// PinFailure is the refusal of a call through a token pinned to device that names a record saved from another device, or from
// none the record names: the token reaches only its own device's records (refused_by pin).
func PinFailure(device, what string) *Failure {
	f := Fail(ClassPermission, what+" was not saved from device "+device+", the device this token is pinned to: a pinned token reaches only that device's snapshots")
	f.Step = nextstep.Frostline("state", "list").Hint("the snapshots this token may use")
	return f.WithText("refused_by", "pin")
}

// CustodyFailure is the refusal of an agent's call that names a record another agent session made: the broker shows its words as
// said (refused_by custody).
func CustodyFailure(c *Caller, what string) *Failure {
	mine := "this call belongs to no agent session"
	if c.Session != "" {
		mine = "this call is agent session " + c.Session + "'s"
	}
	f := Fail(ClassPermission, what+" belongs to another agent session and "+mine+
		": an agent reaches only its own session's records and those no session made")
	f.Step = nextstep.Words("list what this run may use with its own list call")
	return f.WithText("refused_by", custodyRule)
}

// OwnersOnce makes the rest of a call that asks who owns every row of a listing (`device list`) read the agent session book once
// (Request.OwnerPass, session.Book), not once a row (#3410): the same answers, on the records as that one read found them. A
// call that changes who owns a device never uses it. Without an OwnerPass, or a lookup the call does not have, nothing changes.
func (r *Request) OwnersOnce() {
	if r.OwnerPass == nil {
		return
	}
	holding, client := r.OwnerPass()
	if r.holding != nil {
		r.holding = holding
	}
	if r.AgentClient != nil {
		r.AgentClient = client
	}
}

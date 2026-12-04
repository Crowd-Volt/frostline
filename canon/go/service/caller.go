package service

import (
	"frostline/api/wire"
	"frostline/domain/principal"
)

// Caller is who a call is made as, built once by serveCall (NewCaller) and carried by the Request. The core runs as one
// account and admits only that account's own processes, so a caller has no role: the call's origin is the only thing that narrows it.
type Caller struct {
	// foreign is the custody check's device lookup (Server.foreign), set by serveCall; nil reaches no session's book.
	foreign func(device, caller string) bool
	// Origin is where the call came from (the CLI, serve, Code Mode, MCP); a restricted origin only narrows what the call may do.
	Origin wire.Origin
	// Session is the agent session the call comes from (wire.Call.Session), "" for none.
	Session string
	// Principal is the admitted peer: the core's own account.
	Principal principal.Principal
	// RunOwnerOnly marks a call a script or an agent makes (Code Mode, MCP, or a caller that asks): ps hides leftovers and the
	// Python steps answer as a run's. Which devices a Code Mode call may reach is custody.go's check, on the origin and the session.
	RunOwnerOnly bool
}

// NewCaller is the one place a caller's facts are put together: the admitted principal, the declared origin and whether the call is
// owner-only (it is, whenever it comes from Code Mode).
func NewCaller(p principal.Principal, origin wire.Origin, runOwnerOnly bool, session string) Caller {
	return Caller{Principal: p, Origin: origin, RunOwnerOnly: runOwnerOnly || origin == wire.OriginCodeMode, Session: session}
}

// Foreign says whether an agent's call (RunOwnerOnly, as custody.go keys it) may not reach a record that agent session owner made
// ("" for a record no session made): the device custody rule for records. A call reaches its own session's and those no session
// made.
func (c *Caller) Foreign(owner string) bool {
	return c.RunOwnerOnly && owner != "" && owner != c.Session
}

// ForeignDevice says whether device belongs to an agent session other than an agent's call's own (custody.go): an agent's device
// list leaves such rows out (REVIEW-2006 G5). False for every call that is not an agent's.
func (c *Caller) ForeignDevice(device string) bool {
	return c.RunOwnerOnly && c.foreign != nil && device != "" && c.foreign(device, c.Session)
}

// SetCustody gives c its custody lookup (serveCall gives Server.foreign; a handler's test gives its own).
func (c *Caller) SetCustody(foreign func(device, caller string) bool) { c.foreign = foreign }

// CustodyFailure is the refusal of an agent's call that names a record another agent session made: the broker shows its words as
// said (refused_by custody).
func CustodyFailure(c *Caller, what string) *Failure {
	mine := "this call belongs to no agent session"
	if c.Session != "" {
		mine = "this call is agent session " + c.Session + "'s"
	}
	f := Fail(ClassPermission, what+" belongs to another agent session and "+mine+
		": an agent reaches only its own session's records and those no session made")
	f.Next = "list what this run may use with its own list call"
	return f.WithText("refused_by", custodyRule)
}

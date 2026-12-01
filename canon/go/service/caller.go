package service

import (
	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/principal"
	"frostline/service/authz"
)

// Caller is who a call is made as, built once by the permission stage (NewCaller) and carried by the Request. The core runs as one
// account and admits only that account's own processes, so a caller has no role: the call's origin is the only thing that narrows it.
type Caller struct {
	// Origin is where the call came from (the CLI, serve, Code Mode, MCP); a restricted origin only narrows what the call may do.
	Origin wire.Origin
	// Principal is the admitted peer: the core's own account.
	Principal principal.Principal
	// RunOwnerOnly limits the call to a device whose run the caller owns: a Code Mode call, or a caller that asks for the custody recheck.
	RunOwnerOnly bool
}

// NewCaller is the one place a caller's facts are put together: the admitted principal, the declared origin and whether the call is
// owner-only (it is, whenever it comes from Code Mode).
func NewCaller(p principal.Principal, origin wire.Origin, runOwnerOnly bool) Caller {
	return Caller{Principal: p, Origin: origin, RunOwnerOnly: runOwnerOnly || origin == wire.OriginCodeMode}
}

// Authz is the caller as the rules see it: always the box's single user (no account, no team), so the member rules never apply.
func (c *Caller) Authz() authz.Caller { return authz.Caller{} }

// Reaches reports whether the caller may act on a session whose recorded owner is owner: the core's user reaches every session.
func (c *Caller) Reaches(owner model.Owner) bool { return true }

// Owns reports whether the caller may act as the owner of a run whose recorded owner is owner: the core's user owns every run.
func (c *Caller) Owns(owner model.Owner) bool { return true }

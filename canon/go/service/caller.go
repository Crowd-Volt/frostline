package service

import (
	"frostline/api/wire"
	"frostline/domain/principal"
)

// Caller is who a call is made as, built once by serveCall (NewCaller) and carried by the Request. The core runs as one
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

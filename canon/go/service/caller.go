package service

import (
	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/principal"
	"frostline/service/authz"
)

// Caller is who a call is made as, built once by the permission stage (NewCaller) and carried by the Request. Every verb, rule and
// adapter reads the caller's account, role and box mode through its methods: none derives them from the principal again.
type Caller struct {
	// Origin is where the call came from (the CLI, serve, Code Mode, MCP); a restricted origin only narrows what the call may do.
	Origin wire.Origin
	// Principal is the admitted peer: the account the call is decided as (the account a service call acts for), its role, its uid and groups.
	Principal principal.Principal
	// Team is the box's team mode: a users group is configured. It never depends on reading the group file.
	Team bool
	// RunOwnerOnly limits the call to a device whose run the caller owns: a Code Mode call, or a caller that asks for the custody recheck.
	RunOwnerOnly bool
}

// NewCaller is the one place a caller's facts are put together: the admitted principal, the box's team mode, the declared origin
// and whether the call is owner-only (it is, whenever it comes from Code Mode).
func NewCaller(p principal.Principal, team bool, origin wire.Origin, runOwnerOnly bool) Caller {
	return Caller{Principal: p, Origin: origin, Team: team, RunOwnerOnly: runOwnerOnly || origin == wire.OriginCodeMode}
}

// Authz is the caller as the rules see it: the account of a member or admin of the box, empty for the service and root (single-user
// behaviour), and the box's team mode.
func (c *Caller) Authz() authz.Caller {
	a := authz.Caller{Team: c.Team}
	if c.Principal.Role == principal.RoleAdmin || c.Principal.Role == principal.RoleMember {
		a.Account = c.Principal.Account
	}
	return a
}

// StepAccount is the account a step or a legacy command runs as: the caller's own, and the service's own call (the kit's job, whose
// account is the service itself) runs as nobody in particular.
func (c *Caller) StepAccount() string {
	if c.Principal.Role == principal.RoleService {
		return ""
	}
	return c.Principal.Account
}

// Box says the call is the box's own: the service account or root, never a person.
func (c *Caller) Box() bool {
	return c.Principal.Role == principal.RoleService || c.Principal.Role == principal.RoleRoot
}

// Person says the call is made by a member or admin of the box, with an account: someone with a Unix account in the users group, never
// the box itself (the service, root). It does not look at Delegated: a delegated call is a person's own call made for them.
func (c *Caller) Person() bool {
	return (c.Principal.Role == principal.RoleMember || c.Principal.Role == principal.RoleAdmin) && c.Principal.Account != ""
}

// Member says the call is made by a member of the box who is not an administrator.
func (c *Caller) Member() bool { return c.Principal.Role == principal.RoleMember }

// Administrator says the call is made by an administrator of the box: root or an admin.
func (c *Caller) Administrator() bool {
	return c.Principal.Role == principal.RoleRoot || c.Principal.Role == principal.RoleAdmin
}

// Enrolls says the call is made by one of the box's people (root, an admin or a member), on their own account and not on behalf
// of another: the callers `_enroll` serves.
func (c *Caller) Enrolls() bool {
	return !c.Principal.Delegated && (c.Principal.Role == principal.RoleRoot || c.Principal.Role == principal.RoleAdmin || c.Principal.Role == principal.RoleMember)
}

// Reaches reports whether the caller may act on a session whose recorded owner is owner: the box itself reaches every session, a
// session with no owner belongs to whoever reaches it, and any other is its owner's alone. It is the rule of the device's own session
// (the tap); Owns is the stricter rule of a run's records, where a team member must own what they touch.
func (c *Caller) Reaches(owner model.Owner) bool {
	return owner == "" || c.Box() || owner == model.Owner(c.Principal.Account)
}

// Owns reports whether the caller may act as the owner of a run whose recorded owner is owner. A run the caller owns is theirs. A run
// with no recorded owner belongs to a box with a single user: the admin, root and the service account use it, but a member of a team
// box must own what they touch.
func (c *Caller) Owns(owner model.Owner) bool {
	if c.Principal.Account == "" || owner == model.Owner(c.Principal.Account) {
		return true
	}
	// An allow-list, so a role added later fails closed.
	switch c.Principal.Role {
	case principal.RoleAdmin, principal.RoleRoot, principal.RoleService:
		return owner == ""
	case principal.RoleMember:
		return false
	}
	return false
}

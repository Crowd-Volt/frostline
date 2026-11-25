package main

import (
	"frostline/api/local"
	"frostline/domain/model"
)

// ownsDevice reports whether the caller may act as the owner of a run in the
// observation verbs that take the owner's authority (refs that authorize input,
// and owner-only calls). A run the caller owns is theirs. A run with no recorded
// owner belongs to a box with a single user: the admin, root and the service
// account use it, but a member of a team box must own what they touch. The
// service's own authorization has already decided who may reach the device.
func ownsDevice(principal *local.Principal, owner model.Owner) bool {
	if principal.Account == "" || owner == model.Owner(principal.Account) {
		return true
	}
	// An allow-list, so a role added later fails closed.
	switch principal.Role {
	case local.RoleAdmin, local.RoleRoot, local.RoleService:
		return owner == ""
	case local.RoleMember:
		return false
	}
	return false
}

package main

import (
	"testing"

	"frostline/domain/model"
	"frostline/domain/principal"
)

func TestOwnsDevice(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct {
		role    principal.Role
		account string
		owner   model.Owner
		want    bool
	}{
		"admin owns its run":                   {principal.RoleAdmin, "rowan", "rowan", true},
		"admin on a solo box (no owner)":       {principal.RoleAdmin, "rowan", "", true},
		"root on a solo box":                   {principal.RoleRoot, "root", "", true},
		"the service account on a solo box":    {principal.RoleService, "frostline", "", true},
		"admin on a member's run":              {principal.RoleAdmin, "rowan", "ana", false},
		"member owns its run":                  {principal.RoleMember, "ana", "ana", true},
		"member on an unowned run":             {principal.RoleMember, "ana", "", false},
		"member on another member's run":       {principal.RoleMember, "ana", "bob", false},
		"no account (nothing to compare with)": {principal.RoleService, "", "bob", true},
		"a role that does not exist yet":       {principal.Role("auditor"), "eve", "", false},
	} {
		principal := principal.Principal{Role: tc.role, Account: tc.account}
		if got := ownsDevice(&principal, tc.owner); got != tc.want {
			t.Errorf("%s: owns = %v, want %v", name, got, tc.want)
		}
	}
}

package main

import (
	"testing"

	"frostline/api/local"
	"frostline/domain/model"
)

func TestOwnsDevice(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct {
		role    local.Role
		account string
		owner   model.Owner
		want    bool
	}{
		"admin owns its run":                   {local.RoleAdmin, "rowan", "rowan", true},
		"admin on a solo box (no owner)":       {local.RoleAdmin, "rowan", "", true},
		"root on a solo box":                   {local.RoleRoot, "root", "", true},
		"the service account on a solo box":    {local.RoleService, "frostline", "", true},
		"admin on a member's run":              {local.RoleAdmin, "rowan", "ana", false},
		"member owns its run":                  {local.RoleMember, "ana", "ana", true},
		"member on an unowned run":             {local.RoleMember, "ana", "", false},
		"member on another member's run":       {local.RoleMember, "ana", "bob", false},
		"no account (nothing to compare with)": {local.RoleService, "", "bob", true},
		"a role that does not exist yet":       {local.Role("auditor"), "eve", "", false},
	} {
		principal := local.Principal{Role: tc.role, Account: tc.account}
		if got := ownsDevice(&principal, tc.owner); got != tc.want {
			t.Errorf("%s: owns = %v, want %v", name, got, tc.want)
		}
	}
}

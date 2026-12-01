package service

import (
	"testing"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/principal"
)

func TestACallerOwnsWhatItsRoleAndAccountSay(t *testing.T) {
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
		c := NewCaller(principal.Principal{Role: tc.role, Account: tc.account}, true, wire.OriginCLI, false)
		if got := c.Owns(tc.owner); got != tc.want {
			t.Errorf("%s: owns = %v, want %v", name, got, tc.want)
		}
	}
}

// The caller is made once, from the principal: its rules view, the account a step runs as, the box's own calls and Code Mode's
// owner-only custody follow from it and from nothing else.
func TestACallerIsMadeOnceFromThePrincipal(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct {
		origin  wire.Origin
		account string // Authz().Account
		step    string // StepAccount()
		p       principal.Principal
		team    bool
		box     bool
		owner   bool // RunOwnerOnly
	}{
		"a member on a team box":     {wire.OriginCLI, "ana", "ana", principal.Principal{Role: principal.RoleMember, Account: "ana"}, true, false, false},
		"an admin on a solo box":     {wire.OriginCLI, "sam", "sam", principal.Principal{Role: principal.RoleAdmin, Account: "sam"}, false, false, false},
		"the service":                {wire.OriginCLI, "", "", principal.Principal{Role: principal.RoleService, Account: "frostline"}, true, true, false},
		"root":                       {wire.OriginCLI, "", "root", principal.Principal{Role: principal.RoleRoot, Account: "root"}, true, true, false},
		"a member in Code Mode":      {wire.OriginCodeMode, "ana", "ana", principal.Principal{Role: principal.RoleMember, Account: "ana"}, true, false, true},
		"the service for an account": {wire.OriginCLI, "ana", "ana", principal.Principal{Role: principal.RoleMember, Account: "ana", Delegated: true}, true, false, false},
	} {
		c := NewCaller(tc.p, tc.team, tc.origin, false)
		a := c.Authz()
		if a.Account != tc.account || a.Team != tc.team || c.StepAccount() != tc.step || c.Box() != tc.box || c.RunOwnerOnly != tc.owner {
			t.Errorf("%s: authz %+v step %q box %v owner-only %v", name, a, c.StepAccount(), c.Box(), c.RunOwnerOnly)
		}
	}
}

func TestACallersRoleQuestionsAreAnsweredInOnePlace(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct {
		name                                        string
		who                                         principal.Principal
		person, administrator, enrolls, member, box bool
	}{
		{"a member", principal.Principal{Account: "alice", Role: principal.RoleMember}, true, false, true, true, false},
		{"an admin", principal.Principal{Account: "root2", Role: principal.RoleAdmin}, true, true, true, false, false},
		{"root", principal.Principal{Role: principal.RoleRoot}, false, true, true, false, true},
		{"the service", principal.Principal{Account: "svc", Role: principal.RoleService}, false, false, false, false, true},
		{"a delegated member", principal.Principal{Account: "alice", Role: principal.RoleMember, Delegated: true}, true, false, false, true, false},
		{"a member with no account", principal.Principal{Role: principal.RoleMember}, false, false, true, true, false},
	} {
		c := &Caller{Principal: tc.who}
		if c.Person() != tc.person || c.Administrator() != tc.administrator || c.Enrolls() != tc.enrolls || c.Member() != tc.member || c.Box() != tc.box {
			t.Errorf("%s: person %v administrator %v enrolls %v member %v box %v", tc.name, c.Person(), c.Administrator(), c.Enrolls(), c.Member(), c.Box())
		}
	}
	member, root := &Caller{Principal: principal.Principal{Account: "alice", Role: principal.RoleMember}}, &Caller{Principal: principal.Principal{Role: principal.RoleRoot}}
	for _, tc := range []struct {
		who   *Caller
		owner model.Owner
		want  bool
	}{{member, "", true}, {member, "alice", true}, {member, "bob", false}, {root, "bob", true}} {
		if got := tc.who.Reaches(tc.owner); got != tc.want {
			t.Errorf("%+v reaches %q: %v, want %v", tc.who.Principal, tc.owner, got, tc.want)
		}
	}
}

package main

// REVIEW-1807 N1: `_enroll` refuses the service principal ("for the box's people, not the service"). A service-uid connection
// that names acting_for=<admin or member> is the service account too, so it is refused the same way: it must never mint for
// a member or revoke an invite on someone's behalf.
import (
	"context"
	"testing"

	"frostline/api/local"
	"frostline/api/wire"
	"frostline/domain/principal"
)

type delegationAccounts struct{}

func (delegationAccounts) Name(uid uint32) (string, error) {
	return map[uint32]string{999: "frostline", 1000: "admin", 1002: "alice", 1003: "bob"}[uid], nil
}

func (delegationAccounts) UID(name string) (uint32, error) {
	return map[string]uint32{"frostline": 999, "admin": 1000, "alice": 1002, "bob": 1003}[name], nil
}

func (delegationAccounts) GroupIDs(uid uint32) ([]uint32, error) { return []uint32{uid, 5000}, nil }

func TestEnrollRefusesTheServiceAccountActingForAPerson(t *testing.T) {
	admin, users := uint32(1000), uint32(5000)
	pol := local.Policy{SvcUID: 999, AdminUID: &admin, UsersGID: &users}
	svc := principal.Principal{UID: 999, Account: "frostline", Role: principal.RoleService, PID: 4242}
	for _, tc := range []struct {
		name string
		who  principal.Principal
	}{{"the service itself", svc}, {"acting for the admin", mustDelegate(t, pol, svc, "admin")}, {"acting for a member", mustDelegate(t, pol, svc, "alice")}} {
		for _, action := range []string{"mint", "check", "redeem", "revoke", "manifest"} {
			t.Run(tc.name+"/"+action, func(t *testing.T) {
				r := enrollServe(context.Background(), nil, nil, nil, asCaller(tc.who, wire.Origin("")), action, "alice")
				if r.Err == nil || r.Err.Code != wire.CodeDenied {
					t.Fatalf("%s passed _enroll's role check: %+v", tc.name, r.Err)
				}
			})
		}
	}
}

func mustDelegate(t *testing.T, pol local.Policy, svc principal.Principal, name string) principal.Principal {
	t.Helper()
	as, err := pol.Delegate(svc, name, delegationAccounts{})
	if err != nil || !as.Delegated {
		t.Fatalf("delegate %s: %+v %v", name, as, err)
	}
	return as
}

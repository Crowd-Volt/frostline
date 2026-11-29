package service

import (
	"errors"
	"testing"

	"frostline/api/local"
	"frostline/api/wire"
)

// teamAccounts is reviewFacts' box as the account database: alice and bob are members, carol the admin, frostline the service.
type teamAccounts struct{}

func teamUIDs() map[string]uint32 {
	return map[string]uint32{"frostline": 990, "alice": 1001, "bob": 1002, "carol": 1003}
}

func (teamAccounts) Name(uid uint32) (string, error) {
	for name, id := range teamUIDs() {
		if id == uid {
			return name, nil
		}
	}
	return "", errors.New("no such user")
}

func (teamAccounts) UID(name string) (uint32, error) {
	if id, ok := teamUIDs()[name]; ok {
		return id, nil
	}
	return 0, errors.New("no such user")
}

func (teamAccounts) GroupIDs(uid uint32) ([]uint32, error) {
	if uid == 1001 || uid == 1002 {
		return []uint32{uid, 500}, nil
	}
	return []uint32{uid}, nil
}

func teamPolicy() local.Policy {
	admin, users := uint32(1003), uint32(500)
	return local.Policy{AdminUID: &admin, UsersGID: &users, SvcUID: 990}
}

func serviceCall() local.Principal {
	return local.Principal{UID: 990, Role: local.RoleService, Account: "frostline", PID: 5}
}

// REVIEW-1799b P1: the service-side CLI relays a member's verb through the installed front, so the core met the service
// principal, which no owner rule binds. A call that says whom it is made for is decided under that account's rules.
func TestAServiceCallMadeForAMemberIsDecidedAsTheMembersOwn(t *testing.T) {
	t.Parallel()
	server := reviewServer(t, map[string]string{"alice": "alice", "bob": "bob"}, &scopeSessions{})
	server.cfg.Accounts = teamAccounts{}
	pol := teamPolicy()
	verb := &Verb{Name: "tap", Impl: ImplGo}
	onBobs := &wire.Call{Verb: "tap", Device: "bob"}

	if err := server.reauthorize(pol, serviceCall(), verb, onBobs, noArgs{}); err != nil {
		t.Fatalf("the kit's own call on any device: %v", err)
	}
	for name, who := range map[string]string{"alice": "alice", "the admin": "carol"} {
		got, err := server.actingAs(pol, serviceCall(), &wire.Call{ActingFor: who})
		if err != nil || got.Account != who || !got.Delegated || got.UID != 990 {
			t.Fatalf("%s: %+v %v", name, got, err)
		}
	}
	alice, err := server.actingAs(pol, serviceCall(), &wire.Call{ActingFor: "alice"})
	if err != nil {
		t.Fatal(err)
	}
	if err := server.reauthorize(pol, alice, verb, onBobs, noArgs{}); err == nil {
		t.Fatal("a call made for alice reached bob's device with the service's authority")
	}
	own := &wire.Call{Verb: "tap", Device: "alice"}
	if err := server.reauthorize(pol, alice, verb, own, noArgs{}); err != nil {
		t.Fatalf("a call made for alice on her own device: %v", err)
	}
}

// The service never answers a call made for an account the box does not admit as its own: it refuses.
func TestAServiceCallMadeForAnAccountTheBoxRefusesIsRefused(t *testing.T) {
	t.Parallel()
	server := reviewServer(t, nil, &scopeSessions{})
	server.cfg.Accounts = teamAccounts{}
	for _, who := range []string{"mallory", "alice\n", "../bob", "bob/../alice"} {
		if _, err := server.actingAs(teamPolicy(), serviceCall(), &wire.Call{ActingFor: who}); err == nil {
			t.Errorf("a call made for %q was served", who)
		}
	}
}

// A member's front can say anything it likes about whom it speaks for: it stays that member.
func TestAMembersOwnCallCannotSpeakForAnother(t *testing.T) {
	t.Parallel()
	server := reviewServer(t, nil, &scopeSessions{})
	server.cfg.Accounts = teamAccounts{}
	alice := local.Principal{UID: 1001, Role: local.RoleMember, Account: "alice"}
	for _, who := range []string{"carol", "bob", "frostline", "root"} {
		got, err := server.actingAs(teamPolicy(), alice, &wire.Call{ActingFor: who})
		if err != nil || got.Account != "alice" || got.Role != local.RoleMember || got.Delegated {
			t.Errorf("naming %s: %+v %v", who, got, err)
		}
	}
}

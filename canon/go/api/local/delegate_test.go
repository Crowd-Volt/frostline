package local

import (
	"errors"
	"os"
	"reflect"
	"testing"

	"frostline/domain/principal"
)

// book is a box's account database for the delegation tests: names to uids, and each uid's groups.
type book struct {
	uids   map[string]uint32
	groups map[uint32][]uint32
	dupes  map[string]bool
}

func (b book) Name(uid uint32) (string, error) {
	for name, id := range b.uids {
		if id == uid {
			return name, nil
		}
	}
	return "", errors.New("no such user")
}

func (b book) UID(name string) (uint32, error) {
	if id, ok := b.uids[name]; ok && !b.dupes[name] {
		return id, nil
	}
	return 0, errors.New("no such user")
}

func (b book) GroupIDs(uid uint32) ([]uint32, error) {
	if _, err := b.Name(uid); err != nil {
		return nil, err
	}
	return append([]uint32{uid}, b.groups[uid]...), nil
}

const (
	svcUID, adminUID, aliceUID, bobUID, strangerUID uint32 = 990, 1000, 1001, 1002, 1003
	usersGID                                        uint32 = 500
)

func teamBox() (Policy, book) {
	admin, users := adminUID, usersGID
	return Policy{AdminUID: &admin, UsersGID: &users, SvcUID: svcUID}, book{
		uids:   map[string]uint32{"frostline": svcUID, "rowan": adminUID, "alice": aliceUID, "bob": bobUID, "stranger": strangerUID, "root": 0},
		groups: map[uint32][]uint32{aliceUID: {usersGID}, bobUID: {usersGID}},
		dupes:  map[string]bool{},
	}
}

var theService = principal.Principal{UID: svcUID, GID: svcUID, PID: 77, Account: "frostline", Role: principal.RoleService}

// A call the service account makes for an account is decided as that account's, with the service's own uid: the rules of
// the account it serves, never the service's.
func TestAServiceCallMadeForAnAccountIsThatAccountsCall(t *testing.T) {
	pol, accounts := teamBox()
	for name, tc := range map[string]struct {
		who  string
		role principal.Role
	}{"a member": {"alice", principal.RoleMember}, "the admin": {"rowan", principal.RoleAdmin}} {
		got, err := pol.Delegate(theService, tc.who, accounts)
		if err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		if got.Account != tc.who || got.Role != tc.role || got.UID != svcUID || got.PID != 77 || !got.Delegated {
			t.Errorf("%s: %+v", name, got)
		}
	}
}

// What names nobody, or the service's own working identity, stays the service's: the kit's own jobs.
func TestACallForNobodyIsTheKitsOwn(t *testing.T) {
	pol, accounts := teamBox()
	for _, who := range []string{"", "root", "frostline"} {
		got, err := pol.Delegate(theService, who, accounts)
		if err != nil || !reflect.DeepEqual(got, theService) {
			t.Errorf("%q: %+v %v", who, got, err)
		}
	}
	solo := Policy{SvcUID: svcUID} // a box with no team: one person's, whose authority is the service's
	if got, err := solo.Delegate(theService, "alice", accounts); err != nil || !reflect.DeepEqual(got, theService) {
		t.Errorf("no team: %+v %v", got, err)
	}
}

// An account that may not use Frostline is refused, not served as the service: a call made for it must not widen into
// the service's authority.
func TestACallForAnAccountTheBoxDoesNotAdmitIsRefused(t *testing.T) {
	pol, accounts := teamBox()
	accounts.dupes["bob"] = true // two passwd lines, one name: not one account
	for name, who := range map[string]string{
		"no such account":      "nobody-at-all",
		"not in the group":     "stranger",
		"a name that is two":   "bob",
		"outside the grammar":  "bad name",
		"a path":               "../alice",
		"a trailing newline":   "alice\n",
		"empty after spaces":   " ",
		"upper case differs":   "Alice",
		"a long name":          string(make([]byte, 65)),
		"the group database":   "alice\x00",
		"the admin by another": "rowan ",
	} {
		got, err := pol.Delegate(theService, who, accounts)
		var refusal *Refusal
		if !errors.As(err, &refusal) {
			t.Errorf("%s: %+v %v", name, got, err)
		}
	}
}

// Only the service account speaks for another. Anyone else's statement is void: their own authority, never another's.
func TestOnlyTheServiceAccountMaySpeakForAnother(t *testing.T) {
	pol, accounts := teamBox()
	for name, peer := range map[string]principal.Principal{
		"a member":   {UID: aliceUID, Account: "alice", Role: principal.RoleMember},
		"the admin":  {UID: adminUID, Account: "rowan", Role: principal.RoleAdmin},
		"root":       {UID: 0, Account: "root", Role: principal.RoleRoot},
		"a stranger": {UID: bobUID, Account: "bob", Role: principal.RoleMember},
	} {
		for _, who := range []string{"rowan", "bob", "alice", "frostline"} {
			got, err := pol.Delegate(peer, who, accounts)
			if err != nil || !reflect.DeepEqual(got, peer) {
				t.Errorf("%s naming %s: %+v %v", name, who, got, err)
			}
		}
	}
}

// A removal from the group takes effect at once, as it does at admission.
func TestACallForAMemberRemovedFromTheGroupIsRefused(t *testing.T) {
	pol, accounts := teamBox()
	delete(accounts.groups, aliceUID)
	if _, err := pol.Delegate(theService, "alice", accounts); err == nil {
		t.Fatal("a member removed from frostline-users was still served")
	}
}

// The box's own database answers a name with the uid its passwd line holds, and refuses a name two lines hold.
func TestFileAccountsFindAnAccountByName(t *testing.T) {
	dir := t.TempDir()
	passwd, group := dir+"/passwd", dir+"/group"
	writeFile(t, passwd, "root:x:0:0::/root:/bin/sh\nalice:x:1001:1001::/home/alice:/bin/sh\ntwin:x:1005:1005::/h:/bin/sh\ntwin:x:1006:1006::/h2:/bin/sh\n")
	writeFile(t, group, "frostline-users:x:500:alice\n")
	accounts := &FileAccounts{Passwd: passwd, Group: group}
	if uid, err := accounts.UID("alice"); err != nil || uid != 1001 {
		t.Fatalf("alice: %d %v", uid, err)
	}
	if _, err := accounts.UID("twin"); !errors.Is(err, ErrAmbiguousAccount) {
		t.Fatalf("a name two lines hold: %v", err)
	}
	if _, err := accounts.UID("nobody"); err == nil {
		t.Fatal("an absent name has a uid")
	}
	writeFile(t, passwd, "root:x:0:0::/root:/bin/sh\nalice:x:1001:1001::/home/alice:/bin/sh\nbob:x:1002:1002::/h:/bin/sh\n")
	if uid, err := accounts.UID("bob"); err != nil || uid != 1002 {
		t.Fatalf("a new account is seen at the next call: %d %v", uid, err)
	}
}

func writeFile(t *testing.T, path, text string) {
	t.Helper()
	if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
}

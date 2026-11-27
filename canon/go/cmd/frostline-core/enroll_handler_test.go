package main

import (
	"encoding/json"
	"frostline/api/wire"
	"os"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/api/local"
	"frostline/service"
)

func enrollBox(t *testing.T) (*box, string) {
	t.Helper()
	b := newBoxWith(t, true, time.Second, nil)
	uid, _, name := me(t)
	b2 := newBoxWith(t, true, time.Second, map[string]service.Handler{
		"_enroll": enrollHandler(b.owners, func(n string) (uint32, error) {
			switch n {
			case name:
				return uid, nil
			case "alice":
				return 5001, nil
			}
			return 0, errEnrollTarget
		}, nil)})
	return b2, name
}

func enrollCall(t *testing.T, b *box, args string) (int, map[string]any) {
	t.Helper()
	c := call("_enroll", "", args, nil)
	c.Reply = "typed"
	r := roundTrip(t, b.sock, c)
	if r.exit == nil {
		t.Fatalf("%s: no exit: %+v", args, r)
	}
	if r.exit.Code != 0 {
		t.Logf("%s: %s %s", args, r.errText, r.out)
	}
	var out map[string]any
	if len(r.exit.Result) > 0 {
		must(t, json.Unmarshal(r.exit.Result, &out))
	}
	return r.exit.Code, out
}

// A member mints a code for itself over the core socket (authz lets _enroll through to the handler), redeems it once as
// itself, and a second redeem fails: a code is single use.
func TestMemberEnrollsItself(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root is not a member")
	}
	b, name := enrollBox(t)
	code, out := enrollCall(t, b, `{"action":"mint","value":"`+name+`"}`)
	if code != 0 || out["name"] != name {
		t.Fatalf("mint: %d %v", code, out)
	}
	secret, _ := out["code"].(string)
	if len(secret) != 22 {
		t.Fatalf("code %q", secret)
	}
	if exp, _ := out["expires"].(float64); time.Until(time.Unix(int64(exp), 0)) < 23*time.Hour {
		t.Fatalf("expires %v", out["expires"])
	}
	if code, out = enrollCall(t, b, `{"action":"redeem","value":"`+secret+`"}`); code != 0 || out["account"] != name {
		t.Fatalf("redeem: %d %v", code, out)
	}
	if code, _ = enrollCall(t, b, `{"action":"redeem","value":"`+secret+`"}`); code == 0 {
		t.Fatal("a code redeemed twice")
	}
}

// A member cannot mint for another account; shapes that are not an account or a code are refused without a store call.
func TestEnrollRefusals(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root is not a member")
	}
	b, name := enrollBox(t)
	for _, args := range []string{
		`{"action":"mint","value":"alice"}`,
		`{"action":"mint","value":"nobody"}`,
		`{"action":"redeem","value":"short"}`,
		`{"action":"mint"}`,
		`{"action":"drop","value":"` + name + `"}`,
	} {
		if code, _ := enrollCall(t, b, args); code == 0 {
			t.Fatalf("%s was served", args)
		}
	}
}

// An admin mints for another member; the code is then bound to THAT member's uid: another account redeeming it is refused
// and does not burn it, the member redeems it once. The service account does neither.
func TestEnrollCodeIsBoundToItsUID(t *testing.T) {
	store := testOwners(t)
	member := func(string) (uint32, error) { return 1001, nil }
	run := func(who local.Principal, args string) (service.Outcome, map[string]any) {
		var in struct{ Action, Value string }
		must(t, json.Unmarshal([]byte(args), &in))
		out := enrollServe(t.Context(), store, member, nil, who, wire.OriginCLI, in.Action, in.Value)
		var m map[string]any
		if len(out.Result) > 0 {
			must(t, json.Unmarshal(out.Result, &m))
		}
		return out, m
	}
	admin := local.Principal{Account: "boss", Role: local.RoleAdmin, UID: 1000}
	out, m := run(admin, `{"action":"mint","value":"alice"}`)
	if out.Code != 0 || m["name"] != "alice" {
		t.Fatalf("admin mint: %+v", out)
	}
	code, _ := m["code"].(string)
	redeem := `{"action":"redeem","value":"` + code + `"}`
	if out, _ = run(local.Principal{Account: "bob", Role: local.RoleMember, UID: 1002}, redeem); out.Code == 0 {
		t.Fatal("another uid redeemed it")
	}
	if out, _ = run(admin, redeem); out.Code == 0 {
		t.Fatal("the admin redeemed a code minted for a member")
	}
	if out, _ = run(local.Principal{Account: "svc", Role: local.RoleService, UID: 1001}, redeem); out.Code == 0 {
		t.Fatal("the service redeemed it")
	}
	if out, m = run(local.Principal{Account: "alice", Role: local.RoleMember, UID: 1001}, redeem); out.Code != 0 || m["account"] != "alice" {
		t.Fatalf("the right uid after wrong tries: %+v", out)
	}
	if out, _ = run(local.Principal{Account: "alice", Role: local.RoleMember, UID: 1001}, redeem); out.Code == 0 {
		t.Fatal("redeemed twice")
	}
	for i := 0; i < 8; i++ { // the live-invite cap per uid (8, one is already spent)
		if out, _ = run(admin, `{"action":"mint","value":"alice"}`); out.Code != 0 {
			t.Fatalf("mint %d: %+v", i, out)
		}
	}
	if out, _ = run(admin, `{"action":"mint","value":"alice"}`); out.Code == 0 {
		t.Fatal("a ninth live invite was minted")
	}
}

// An administrator withdraws an unused code by the id its mint printed; the id does not reveal the code, a member cannot
// withdraw, a malformed id is a usage error, and a withdrawn code no longer redeems.
func TestEnrollRevoke(t *testing.T) {
	store := testOwners(t)
	member := func(string) (uint32, error) { return 1001, nil }
	admin := local.Principal{Account: "boss", Role: local.RoleAdmin, UID: 1000}
	alice := local.Principal{Account: "alice", Role: local.RoleMember, UID: 1001}
	out := enrollServe(t.Context(), store, member, nil, admin, wire.OriginCLI, "mint", "alice")
	var minted struct{ Code, ID string }
	must(t, json.Unmarshal(out.Result, &minted))
	if out.Code != 0 || len(minted.ID) != 12 || strings.Contains(minted.Code, minted.ID) {
		t.Fatalf("mint: %+v %+v", out, minted)
	}
	if out = enrollServe(t.Context(), store, member, nil, alice, wire.OriginCLI, "revoke", minted.ID); out.Code == 0 {
		t.Fatal("a member withdrew an invite")
	}
	if out = enrollServe(t.Context(), store, member, nil, admin, wire.OriginCLI, "revoke", "not-an-id"); out.Code == 0 {
		t.Fatal("a malformed id was accepted")
	}
	if out = enrollServe(t.Context(), store, member, nil, admin, wire.OriginCLI, "revoke", minted.ID); out.Code != 0 || !strings.Contains(string(out.Result), `"revoked":1`) {
		t.Fatalf("revoke: %+v %s", out, out.Result)
	}
	if out = enrollServe(t.Context(), store, member, nil, alice, wire.OriginServe, "redeem", minted.Code); out.Code == 0 {
		t.Fatal("a withdrawn code redeemed")
	}
	if out = enrollServe(t.Context(), store, member, nil, admin, wire.OriginCLI, "revoke", minted.ID); out.Code != 0 || !strings.Contains(string(out.Result), `"revoked":0`) {
		t.Fatalf("a second revoke: %+v %s", out, out.Result)
	}
	// serve itself may redeem but never mint
	if out = enrollServe(t.Context(), store, member, nil, admin, wire.OriginServe, "mint", "alice"); out.Code == 0 {
		t.Fatal("serve minted")
	}
}

// boxMember accepts the recorded admin and a live users_gid member, and refuses root, a stranger and a bad name.
func TestBoxMemberResolves(t *testing.T) {
	uid, gid, name := me(t)
	if uid == 0 {
		t.Skip("root")
	}
	accounts := local.SystemAccounts()
	check := func(pol local.Policy, who string) error {
		_, err := boxMember(local.StaticPolicy(pol), accounts)(who)
		return err
	}
	if err := check(local.Policy{SvcUID: 1, AdminUID: &uid}, name); err != nil {
		t.Fatalf("admin: %v", err)
	}
	if err := check(local.Policy{SvcUID: 1, UsersGID: &gid}, name); err != nil {
		t.Fatalf("member by primary group: %v", err)
	}
	other := gid + 7777
	if err := check(local.Policy{SvcUID: 1, UsersGID: &other}, name); err == nil {
		t.Fatal("a non-member resolved")
	}
	if err := check(local.Policy{SvcUID: 1, AdminUID: &uid}, "root"); err == nil {
		t.Fatal("root resolved")
	}
	for _, bad := range []string{"", "../x", "a b", "u" + strconv.Itoa(1<<30) + "nosuchaccount"} {
		if err := check(local.Policy{SvcUID: 1, AdminUID: &uid}, bad); err == nil {
			t.Fatalf("%q resolved", bad)
		}
	}
}

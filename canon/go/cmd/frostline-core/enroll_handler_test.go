package main

import (
	"context"
	"encoding/json"
	"os"
	"strings"
	"testing"
	"time"

	"frostline/adapters/sqlite"
	"frostline/api/invitecode"
	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/service"
)

func enrollBox(t *testing.T) (*box, string) {
	t.Helper()
	b := newBoxWith(t, time.Second, nil)
	uid, name := me(t)
	b2 := newBoxWith(t, time.Second, map[string]service.Handler{
		"_enroll": enrollHandler(b.owners, func(n string) (uint32, error) {
			if n == name {
				return uid, nil
			}
			return 0, errEnrollTarget
		}, nil)})
	b2.owners = b.owners // the store the handler uses, for tests that seed it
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
	if !invitecode.Valid(secret) {
		t.Fatalf("code %q", secret)
	}
	if exp, _ := out["expires"].(float64); time.Until(time.Unix(int64(exp), 0)) < 23*time.Hour {
		t.Fatalf("expires %v", out["expires"])
	}
	// check says the code would redeem and spends nothing, however often it is asked
	for range 2 {
		if code, out = enrollCall(t, b, `{"action":"check","value":"`+secret+`"}`); code != 0 || out["account"] != name {
			t.Fatalf("check: %d %v", code, out)
		}
	}
	if code, out = enrollCall(t, b, `{"action":"redeem","value":"`+secret+`"}`); code != 0 || out["account"] != name {
		t.Fatalf("redeem: %d %v", code, out)
	}
	if code, _ = enrollCall(t, b, `{"action":"check","value":"`+secret+`"}`); code == 0 {
		t.Fatal("a used code still checks")
	}
	if code, _ = enrollCall(t, b, `{"action":"redeem","value":"`+secret+`"}`); code == 0 {
		t.Fatal("a code redeemed twice")
	}
}

// The core mints only for its own account; shapes that are not an account or a code are refused without a store call.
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

// The code is bound to its account's uid: another uid redeeming it is refused and does not burn it, the account redeems it once.
func TestEnrollCodeIsBoundToItsUID(t *testing.T) {
	store := testOwners(t)
	member := func(string) (uint32, error) { return 1001, nil }
	run := func(who principal.Principal, args string) (service.Reply, map[string]any) {
		var in struct{ Action, Value string }
		must(t, json.Unmarshal([]byte(args), &in))
		out := enrollServe(t.Context(), store, member, nil, asCaller(who, wire.OriginCLI), in.Action, in.Value)
		var m map[string]any
		if len(out.Result) > 0 {
			must(t, json.Unmarshal(out.Result, &m))
		}
		return out, m
	}
	alice := principal.Principal{Account: "alice", UID: 1001}
	out, m := run(alice, `{"action":"mint","value":"alice"}`)
	if out.Code != 0 || m["name"] != "alice" {
		t.Fatalf("mint: %+v", out)
	}
	code, _ := m["code"].(string)
	redeem := `{"action":"redeem","value":"` + code + `"}`
	check := strings.Replace(redeem, `"redeem"`, `"check"`, 1)
	if out, _ = run(principal.Principal{Account: "bob", UID: 1002}, check); out.Code == 0 {
		t.Fatal("another uid checked it")
	}
	if out, _ = run(principal.Principal{Account: "bob", UID: 1002}, redeem); out.Code == 0 {
		t.Fatal("another uid redeemed it")
	}
	if out, m = run(alice, redeem); out.Code != 0 || m["account"] != "alice" {
		t.Fatalf("the right uid after a wrong try: %+v", out)
	}
	if out, _ = run(alice, redeem); out.Code == 0 {
		t.Fatal("redeemed twice")
	}
	for i := 0; i < 8; i++ { // the live-invite cap per uid (8, one is already spent)
		if out, _ = run(alice, `{"action":"mint","value":"alice"}`); out.Code != 0 {
			t.Fatalf("mint %d: %+v", i, out)
		}
	}
	if out, _ = run(alice, `{"action":"mint","value":"alice"}`); out.Code == 0 {
		t.Fatal("a ninth live invite was minted")
	}
}

// The account withdraws an unused code by the id its mint printed; the id does not reveal the code, a malformed id is a usage error, and a withdrawn code no longer redeems.
func TestEnrollRevoke(t *testing.T) {
	store := testOwners(t)
	member := func(string) (uint32, error) { return 1001, nil }
	admin := principal.Principal{Account: "boss", UID: 1000}
	alice := principal.Principal{Account: "alice", UID: 1001}
	out := enrollServe(t.Context(), store, member, nil, asCaller(admin, wire.OriginCLI), "mint", "alice")
	var minted struct{ Code, ID string }
	must(t, json.Unmarshal(out.Result, &minted))
	if out.Code != 0 || len(minted.ID) != 12 || strings.Contains(minted.Code, minted.ID) {
		t.Fatalf("mint: %+v %+v", out, minted)
	}
	if out = enrollServe(t.Context(), store, member, nil, asCaller(admin, wire.OriginCLI), "revoke", "not-an-id"); out.Code == 0 {
		t.Fatal("a malformed id was accepted")
	}
	if out = enrollServe(t.Context(), store, member, nil, asCaller(admin, wire.OriginCLI), "revoke", minted.ID); out.Code != 0 || !strings.Contains(string(out.Result), `"revoked":1`) {
		t.Fatalf("revoke: %+v %s", out, out.Result)
	}
	if out = enrollServe(t.Context(), store, member, nil, asCaller(alice, wire.OriginServe), "redeem", minted.Code); out.Code == 0 {
		t.Fatal("a withdrawn code redeemed")
	}
	if out = enrollServe(t.Context(), store, member, nil, asCaller(admin, wire.OriginCLI), "revoke", minted.ID); out.Code != 0 || !strings.Contains(string(out.Result), `"revoked":0`) {
		t.Fatalf("a second revoke: %+v %s", out, out.Result)
	}
	// a member's unused invites all at once: the ninth mint, which the cap refused, goes through again
	for range sqlite.MaxLiveEnrollCodes {
		if out = enrollServe(t.Context(), store, member, nil, asCaller(admin, wire.OriginCLI), "mint", "alice"); out.Code != 0 {
			t.Fatalf("mint: %+v", out)
		}
	}
	if out = enrollServe(t.Context(), store, member, nil, asCaller(admin, wire.OriginCLI), "mint", "alice"); out.Code == 0 {
		t.Fatal("a mint past the cap")
	}
	if out = enrollServe(t.Context(), store, member, nil, asCaller(admin, wire.OriginCLI), "revoke", "all"); out.Code != 0 || !strings.Contains(string(out.Result), `"revoked":8`) {
		t.Fatalf("revoke all: %+v %s", out, out.Result)
	}
	if out = enrollServe(t.Context(), store, member, nil, asCaller(admin, wire.OriginCLI), "mint", "alice"); out.Code != 0 {
		t.Fatalf("mint after revoke all: %+v", out)
	}
	// serve itself may redeem but never mint
	if out = enrollServe(t.Context(), store, member, nil, asCaller(admin, wire.OriginServe), "mint", "alice"); out.Code == 0 {
		t.Fatal("serve minted")
	}
}

// A restricted origin (serve, a forced-command key, an MCP, Code Mode or extension child) never mints a code or withdraws a live
// one: the code still redeems after it tried.
func TestEnrollNeedsADirectShell(t *testing.T) {
	store := testOwners(t)
	member := func(string) (uint32, error) { return 1001, nil }
	admin := principal.Principal{Account: "boss", UID: 1000}
	alice := principal.Principal{Account: "alice", UID: 1001}
	out := enrollServe(t.Context(), store, member, nil, asCaller(admin, wire.OriginCLI), "mint", "alice")
	var minted struct{ Code, ID string }
	must(t, json.Unmarshal(out.Result, &minted))
	for _, o := range []wire.Origin{wire.OriginServe, wire.OriginCodeMode, wire.OriginSSHForced, wire.OriginMCP, wire.OriginExtension} {
		for _, action := range []string{"revoke", "mint"} {
			value := map[string]string{"revoke": minted.ID, "mint": "alice"}[action]
			if out = enrollServe(t.Context(), store, member, nil, asCaller(admin, o), action, value); out.Code == 0 || out.Err == nil || out.Err.Code != wire.CodeDenied {
				t.Fatalf("origin %s %s: %+v %s", o, action, out, out.Result)
			}
		}
	}
	if out = enrollServe(t.Context(), store, member, nil, asCaller(alice, wire.OriginServe), "redeem", minted.Code); out.Code != 0 {
		t.Fatalf("the code no longer redeems after a refused revoke: %+v", out)
	}
}

// ownAccount accepts the core's own account and nobody else.
func TestOwnAccountResolves(t *testing.T) {
	uid, name := me(t)
	resolve := ownAccount(name, uid)
	if got, err := resolve(name); err != nil || got != uid {
		t.Fatalf("the core's own account: %d %v", got, err)
	}
	for _, other := range []string{"", "root", "alice", "../x", "a b", name + "x"} {
		if _, err := resolve(other); err == nil {
			t.Fatalf("%q resolved", other)
		}
	}
}

// takenStore refuses the first mints as a code that is live already, the way the store answers a draw equal to a live code.
type takenStore struct {
	enrollStore
	codes []string
	taken int
}

func (s *takenStore) MintEnrollCode(ctx context.Context, uid uint32, code string, ttl time.Duration) (string, time.Time, error) {
	s.codes = append(s.codes, code)
	if s.taken > 0 {
		s.taken--
		return "", time.Time{}, sqlite.ErrEnrollTaken
	}
	return s.enrollStore.MintEnrollCode(ctx, uid, code, ttl)
}

// A draw equal to a live code is drawn again, a bounded number of times; the code answered is the one stored.
func TestEnrollMintDrawsAgainOnATakenCode(t *testing.T) {
	member := func(string) (uint32, error) { return 1001, nil }
	admin := principal.Principal{Account: "boss", UID: 1000}
	store := &takenStore{enrollStore: testOwners(t), taken: enrollDraws - 1}
	out := enrollServe(t.Context(), store, member, nil, asCaller(admin, wire.OriginCLI), "mint", "alice")
	var minted struct{ Code string }
	if out.Code != 0 || json.Unmarshal(out.Result, &minted) != nil || len(store.codes) != enrollDraws || minted.Code != store.codes[enrollDraws-1] || !invitecode.Valid(minted.Code) {
		t.Fatalf("mint after %d taken draws: %+v %v", enrollDraws-1, out, store.codes)
	}
	store.taken = enrollDraws
	if out = enrollServe(t.Context(), store, member, nil, asCaller(admin, wire.OriginCLI), "mint", "alice"); out.Code == 0 {
		t.Fatal("a mint whose every draw was taken answered a code")
	}
}

package main

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"
	"time"

	"frostline/adapters/sqlite"
	"frostline/api/local"
	"frostline/api/signedmanifest"
	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/service"
)

// pinEnrollStore is an enrollStore whose every answer is a field, so a refusal's text is the one the store gave.
type pinEnrollStore struct {
	mintErr, revokeErr, checkErr, redeemErr error
	revoked                                 int
}

func (s pinEnrollStore) MintEnrollCode(context.Context, uint32, string, time.Duration) (time.Time, error) {
	return time.Unix(1_900_000_000, 0), s.mintErr
}
func (s pinEnrollStore) RevokeEnrollCode(context.Context, string) (int, error) {
	return s.revoked, s.revokeErr
}
func (s pinEnrollStore) CheckEnrollCode(context.Context, uint32, string) error  { return s.checkErr }
func (s pinEnrollStore) RedeemEnrollCode(context.Context, uint32, string) error { return s.redeemErr }

// pinSigner is a manifestSigner whose answers are fields.
type pinSigner struct{ fingerprintErr, signedErr error }

func (s pinSigner) Fingerprint() (string, error) { return "fp", s.fingerprintErr }
func (s pinSigner) Signed() (signedmanifest.Manifest, error) {
	return signedmanifest.Manifest{}, s.signedErr
}

// TestEnrollRefusalsPinned lists every refusal of the _enroll verb with the exact exit code, wire code and message the
// handler gives today. The existing enroll tests assert only that a refused call exits non-zero (TestEnrollRefusals,
// TestEnrollCodeIsBoundToItsUID, TestEnrollRevoke), so every row here is newly pinned. Each row names the line of
// enroll_handler.go that refuses. Exit 2 is every refusal but device_failure, which is exit 20 (ownerRefusal).
func TestEnrollRefusalsPinned(t *testing.T) {
	const validCode = "AAAAAAAAAAAAAAAAAAAAAA" // 22 characters of the code alphabet
	const usage = "usage: _enroll mint NAME | _enroll check CODE | _enroll redeem CODE | _enroll revoke ID | _enroll manifest client"
	const notService = "_enroll is for the box's people, not the service"
	const direct = "invites require a direct shell as your Unix account"
	const notMember = "that account is not a member of this box"
	const badCode = "sqlite: the invite code is not valid for this account"
	const tooMany = "sqlite: too many unredeemed invites for this account"
	root := principal.Principal{Account: "root", Role: principal.RoleRoot, UID: 0}
	boss := principal.Principal{Account: "boss", Role: principal.RoleAdmin, UID: 1000}
	alice := principal.Principal{Account: "alice", Role: principal.RoleMember, UID: 1001}
	svc := principal.Principal{Account: "frostline", Role: principal.RoleService, UID: 999}
	noRole := principal.Principal{Account: "ghost", UID: 1002}
	known := func(string) (uint32, error) { return 1001, nil }
	unknown := func(string) (uint32, error) { return 0, errEnrollTarget }
	broken := func(string) (uint32, error) { return 0, errors.New("passwd unreadable") }
	boom := errors.New("disk is gone")
	for _, tc := range []struct {
		store   enrollStore
		sign    manifestSigner
		member  enrollAccount
		name    string
		args    string // the verb's JSON arguments
		message string
		code    wire.Code
		origin  wire.Origin
		who     principal.Principal
		exit    int
	}{
		// enroll_handler.go:114 the arguments are not a complete action and value
		{name: "usage: no arguments", args: `{}`, who: boss, origin: wire.OriginCLI, exit: 2, code: wire.CodeUsage, message: usage},
		{name: "usage: no value", args: `{"action":"mint"}`, who: boss, origin: wire.OriginCLI, exit: 2, code: wire.CodeUsage, message: usage},
		{name: "usage: no action", args: `{"value":"alice"}`, who: boss, origin: wire.OriginCLI, exit: 2, code: wire.CodeUsage, message: usage},
		// :141 only the box's people use it
		{name: "service mints", args: `{"action":"mint","value":"alice"}`, who: svc, origin: wire.OriginCLI, exit: 2, code: wire.CodeDenied, message: notService},
		{name: "service redeems", args: `{"action":"redeem","value":"` + validCode + `"}`, who: svc, origin: wire.OriginCLI, exit: 2, code: wire.CodeDenied, message: notService},
		{name: "service asks for the manifest", args: `{"action":"manifest","value":"client"}`, who: svc, origin: wire.OriginCLI, exit: 2, code: wire.CodeDenied, message: notService},
		{name: "no role checks", args: `{"action":"check","value":"` + validCode + `"}`, who: noRole, origin: wire.OriginCLI, exit: 2, code: wire.CodeDenied, message: notService},
		// :144 an unknown action is usage, reached after the role check
		{name: "unknown action", args: `{"action":"drop","value":"alice"}`, who: boss, origin: wire.OriginCLI, exit: 2, code: wire.CodeUsage, message: usage},
		// :148 minting is a direct-shell act: every restricted origin is refused
		{name: "mint through serve", args: `{"action":"mint","value":"alice"}`, who: boss, origin: wire.OriginServe, exit: 2, code: wire.CodeDenied, message: direct},
		{name: "mint through MCP", args: `{"action":"mint","value":"alice"}`, who: boss, origin: wire.OriginMCP, exit: 2, code: wire.CodeDenied, message: direct},
		{name: "mint through Code Mode", args: `{"action":"mint","value":"alice"}`, who: boss, origin: wire.OriginCodeMode, exit: 2, code: wire.CodeDenied, message: direct},
		{name: "mint through a forced SSH key", args: `{"action":"mint","value":"alice"}`, who: boss, origin: wire.OriginSSHForced, exit: 2, code: wire.CodeDenied, message: direct},
		{name: "mint through a gated origin", args: `{"action":"mint","value":"alice"}`, who: boss, origin: wire.OriginGated, exit: 2, code: wire.CodeDenied, message: direct},
		{name: "member mints through serve", args: `{"action":"mint","value":"alice"}`, who: alice, origin: wire.OriginServe, exit: 2, code: wire.CodeDenied, message: direct},
		// :179 a member invites only itself (the origin is direct, so the origin check passes first)
		{name: "member mints for another", args: `{"action":"mint","value":"bob"}`, who: alice, origin: wire.OriginCLI, exit: 2, code: wire.CodeDenied,
			message: "a member may invite only itself; an admin invites others"},
		// :184 the account is not a member of this box
		{name: "mint for a stranger", member: unknown, args: `{"action":"mint","value":"nobody"}`, who: boss, origin: wire.OriginCLI, exit: 2, code: wire.CodeUsage, message: notMember},
		// :187 the account lookup failed for another reason
		{name: "mint, account lookup breaks", member: broken, args: `{"action":"mint","value":"alice"}`, who: boss, origin: wire.OriginCLI, exit: 20, code: wire.CodeDeviceFailure, message: "passwd unreadable"},
		// :193 and :197 a core that cannot sign mints no code
		{name: "mint, fingerprint fails", sign: pinSigner{fingerprintErr: errors.New("no signing key")}, args: `{"action":"mint","value":"alice"}`, who: boss, origin: wire.OriginCLI,
			exit: 20, code: wire.CodeDeviceFailure, message: "no signing key"},
		{name: "mint, manifest fails", sign: pinSigner{signedErr: errors.New("manifest unsigned")}, args: `{"action":"mint","value":"alice"}`, who: boss, origin: wire.OriginCLI,
			exit: 20, code: wire.CodeDeviceFailure, message: "manifest unsigned"},
		// :206 the live-invite cap of the uid
		{name: "mint over the live-invite cap", store: pinEnrollStore{mintErr: sqlite.ErrEnrollLimit}, args: `{"action":"mint","value":"alice"}`, who: boss, origin: wire.OriginCLI,
			exit: 2, code: wire.CodeDenied, message: tooMany},
		{name: "mint over the live-invite cap, wrapped", store: pinEnrollStore{mintErr: errors.Join(errors.New("insert"), sqlite.ErrEnrollLimit)}, args: `{"action":"mint","value":"alice"}`, who: boss,
			origin: wire.OriginCLI, exit: 2, code: wire.CodeDenied, message: "insert\n" + tooMany},
		// :209 the store failed
		{name: "mint, store fails", store: pinEnrollStore{mintErr: boom}, args: `{"action":"mint","value":"alice"}`, who: boss, origin: wire.OriginCLI,
			exit: 20, code: wire.CodeDeviceFailure, message: "disk is gone"},
		// :129 the manifest verb, which any admitted person may ask from any origin
		{name: "manifest, core signs nothing", args: `{"action":"manifest","value":"client"}`, who: alice, origin: wire.OriginServe, exit: 20, code: wire.CodeDeviceFailure,
			message: "this core signs no client manifest"},
		{name: "manifest, signing fails", sign: pinSigner{signedErr: errors.New("manifest unsigned")}, args: `{"action":"manifest","value":"client"}`, who: boss, origin: wire.OriginCLI,
			exit: 20, code: wire.CodeDeviceFailure, message: "manifest unsigned"},
		// :159 a code that is not shaped like a code is refused before any store call
		{name: "check a short code", args: `{"action":"check","value":"short"}`, who: alice, origin: wire.OriginServe, exit: 2, code: wire.CodeDenied, message: badCode},
		{name: "redeem a short code", args: `{"action":"redeem","value":"short"}`, who: alice, origin: wire.OriginServe, exit: 2, code: wire.CodeDenied, message: badCode},
		{name: "redeem a code with a space", args: `{"action":"redeem","value":"AAAAAAAAAAAAAAAAAAAAA "}`, who: alice, origin: wire.OriginServe, exit: 2, code: wire.CodeDenied, message: badCode},
		{name: "redeem a 65-character code", args: `{"action":"redeem","value":"` + strings.Repeat("A", 65) + `"}`, who: alice, origin: wire.OriginServe, exit: 2, code: wire.CodeDenied, message: badCode},
		{name: "check an empty code", args: `{"action":"check","value":""}`, who: alice, origin: wire.OriginServe, exit: 2, code: wire.CodeDenied, message: badCode},
		// :167 unknown, used, expired and another account's code are one answer; the store's error is passed through
		{name: "check a code the store refuses", store: pinEnrollStore{checkErr: sqlite.ErrEnrollCode}, args: `{"action":"check","value":"` + validCode + `"}`, who: alice,
			origin: wire.OriginServe, exit: 2, code: wire.CodeDenied, message: badCode},
		{name: "redeem a code the store refuses", store: pinEnrollStore{redeemErr: sqlite.ErrEnrollCode}, args: `{"action":"redeem","value":"` + validCode + `"}`, who: alice,
			origin: wire.OriginServe, exit: 2, code: wire.CodeDenied, message: badCode},
		// :170 the store failed on check or redeem
		{name: "check, store fails", store: pinEnrollStore{checkErr: boom}, args: `{"action":"check","value":"` + validCode + `"}`, who: alice, origin: wire.OriginServe,
			exit: 20, code: wire.CodeDeviceFailure, message: "disk is gone"},
		{name: "redeem, store fails", store: pinEnrollStore{redeemErr: boom}, args: `{"action":"redeem","value":"` + validCode + `"}`, who: alice, origin: wire.OriginServe,
			exit: 20, code: wire.CodeDeviceFailure, message: "disk is gone"},
		// :219 only an administrator withdraws an invite (root too)
		{name: "member revokes", args: `{"action":"revoke","value":"0123456789ab"}`, who: alice, origin: wire.OriginCLI, exit: 2, code: wire.CodeDenied,
			message: "only an administrator withdraws an invite"},
		// :222 a malformed id is usage (the role check comes first, so root and the admin reach it)
		{name: "revoke a malformed id", args: `{"action":"revoke","value":"not-an-id"}`, who: boss, origin: wire.OriginCLI, exit: 2, code: wire.CodeUsage, message: usage},
		{name: "root revokes a malformed id", args: `{"action":"revoke","value":"0123456789ABCDEF"}`, who: root, origin: wire.OriginCLI, exit: 2, code: wire.CodeUsage, message: usage},
		// :226 the store failed on revoke
		{name: "revoke, store fails", store: pinEnrollStore{revokeErr: boom}, args: `{"action":"revoke","value":"0123456789ab"}`, who: boss, origin: wire.OriginCLI,
			exit: 20, code: wire.CodeDeviceFailure, message: "disk is gone"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var store enrollStore = pinEnrollStore{}
			if tc.store != nil {
				store = tc.store
			}
			member := known
			if tc.member != nil {
				member = tc.member
			}
			h := enrollHandler(store, member, tc.sign)
			args, err := decoders(map[string]service.Handler{"_enroll": h})["_enroll"](json.RawMessage(tc.args))
			must(t, err)
			out, _ := h(t.Context(), &service.Request{Caller: service.Caller{Principal: tc.who, Origin: tc.origin}, Args: args})
			if out.Code != tc.exit || out.Err == nil || out.Err.Code != tc.code || out.Err.Message != tc.message {
				t.Fatalf("%s: got exit %d err %+v, want exit %d %s %q", tc.args, out.Code, out.Err, tc.exit, tc.code, tc.message)
			}
			if out.Err.Effect != wire.EffectNone || out.Err.Data != nil || out.Result != nil || out.Started {
				t.Fatalf("%s: a refusal carried effect %q data %s result %s started %v", tc.args, out.Err.Effect, out.Err.Data, out.Result, out.Started)
			}
		})
	}
}

// TestEnrollHandlerWithoutDecodedArguments pins enroll_handler.go:114 for a call whose arguments never went through the
// schema decoder: usage, never a panic.
func TestEnrollHandlerWithoutDecodedArguments(t *testing.T) {
	out, _ := enrollHandler(pinEnrollStore{}, func(string) (uint32, error) { return 1001, nil }, nil)(t.Context(),
		&service.Request{Caller: service.Caller{Principal: principal.Principal{Account: "boss", Role: principal.RoleAdmin, UID: 1000}, Origin: wire.OriginCLI}})
	if out.Code != 2 || out.Err == nil || out.Err.Code != wire.CodeUsage || !strings.HasPrefix(out.Err.Message, "usage: _enroll mint NAME") {
		t.Fatalf("got %+v", out)
	}
}

// pinPolicy is a PolicySource whose read fails; pinAccounts answers GroupIDs from a field.
type pinPolicy struct{ err error }

func (p pinPolicy) Current() (local.Policy, error) { return local.Policy{}, p.err }

type pinAccounts struct {
	err error
	ids []uint32
}

func (pinAccounts) Name(uint32) (string, error)         { return "", errors.New("unused") }
func (pinAccounts) UID(string) (uint32, error)          { return 0, errors.New("unused") }
func (a pinAccounts) GroupIDs(uint32) ([]uint32, error) { return a.ids, a.err }

// TestBoxMemberRefusalsPinned lists every refusal of boxMember (enroll_handler.go:47) with its exact error. The existing
// TestBoxMemberResolves asserts only that these resolve to an error; the policy-read failure (the one answer that is not
// "not a member") and the group-database failure are not covered at all.
func TestBoxMemberRefusalsPinned(t *testing.T) {
	uid, gid, name := me(t)
	if uid == 0 {
		t.Skip("root")
	}
	other := gid + 7777
	for _, tc := range []struct {
		policies local.PolicySource
		accounts local.Accounts
		name     string
		who      string
		message  string
		isTarget bool // errors.Is(err, errEnrollTarget): the handler turns it into usage, anything else into device_failure
	}{
		// :49 a name that is not a plain account name
		{name: "empty name", policies: local.StaticPolicy{AdminUID: &uid}, who: "", message: "that account is not a member of this box", isTarget: true},
		{name: "path in the name", policies: local.StaticPolicy{AdminUID: &uid}, who: "../x", message: "that account is not a member of this box", isTarget: true},
		{name: "space in the name", policies: local.StaticPolicy{AdminUID: &uid}, who: "a b", message: "that account is not a member of this box", isTarget: true},
		{name: "name over 64 characters", policies: local.StaticPolicy{AdminUID: &uid}, who: strings.Repeat("a", 65), message: "that account is not a member of this box", isTarget: true},
		// :53 no such account in passwd
		{name: "unknown account", policies: local.StaticPolicy{AdminUID: &uid}, who: "nosuchaccount-pin", message: "that account is not a member of this box", isTarget: true},
		// :58 uid 0 is never a member
		{name: "root", policies: local.StaticPolicy{AdminUID: &uid}, who: "root", message: "that account is not a member of this box", isTarget: true},
		// :63 the caller policy cannot be read: not a "not a member" answer
		{name: "policy unreadable", policies: pinPolicy{err: errors.New("policy file corrupt")}, who: name, message: "caller policy: policy file corrupt"},
		// :69 no users group recorded and the account is not the admin
		{name: "no users group, not the admin", policies: local.StaticPolicy{AdminUID: &other}, who: name, message: "that account is not a member of this box", isTarget: true},
		// :73 the group database cannot be read
		{name: "group database unreadable", policies: local.StaticPolicy{UsersGID: &gid}, accounts: pinAccounts{err: errors.New("group file")}, who: name,
			message: "that account is not a member of this box", isTarget: true},
		// :80 the account is in no group the policy names
		{name: "not in the users group", policies: local.StaticPolicy{UsersGID: &other}, accounts: pinAccounts{ids: []uint32{gid}}, who: name,
			message: "that account is not a member of this box", isTarget: true},
		{name: "in no group at all", policies: local.StaticPolicy{UsersGID: &gid}, accounts: pinAccounts{}, who: name,
			message: "that account is not a member of this box", isTarget: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			accounts := tc.accounts
			if accounts == nil {
				accounts = local.SystemAccounts()
			}
			got, err := boxMember(tc.policies, accounts)(tc.who)
			if err == nil || got != 0 || err.Error() != tc.message || errors.Is(err, errEnrollTarget) != tc.isTarget {
				t.Fatalf("%q: uid %d err %v, want %q (target %v)", tc.who, got, err, tc.message, tc.isTarget)
			}
		})
	}
}

package main

import (
	"encoding/json"
	"errors"
	"reflect"
	"strings"
	"testing"

	"frostline/adapters/sqlite"
	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/service"
)

// TestOwnerRefusalsPinned lists every refusal of the _owner verb with the exact exit code, wire code and message the
// handler gives today, and checks that no refusal changes the store. owner_store_test.go already asserts the MESSAGE of
// each person's refusal (TestOwnerHandlerRoles, TestOwnerAdminSetNeverTakesOver) but never the exit code, the wire code
// or the effect, and nothing asserts the usage and store refusals below; the rows say which. Each row names the line of
// owner_store.go that refuses. The store holds run r1 owned by alice before every call.
func TestOwnerRefusalsPinned(t *testing.T) {
	const caller = "_owner is for the Frostline service and frostline-admin only"
	const self = "_owner: an admin may only get, list, or set their own account as owner"
	const runsOnly = "_owner: an admin may set the owner of a run only, never of a device"
	const taken = "_owner: owned by another account"
	const usage = "usage: _owner get|set|clear|list KIND [NAME [OWNER]]"
	svc := principal.Principal{Account: "frostline", Role: principal.RoleService}
	root := principal.Principal{Account: "root", Role: principal.RoleRoot}
	adminAda := principal.Principal{Account: "ada", Role: principal.RoleAdmin}
	memberAda := principal.Principal{Account: "ada", Role: principal.RoleMember}
	mallory := principal.Principal{Account: "mallory", Role: principal.RoleMember}
	groupAdmins := fixedAdmins{in: []string{"ada"}}
	for _, tc := range []struct {
		facts   fixedAdmins
		name    string
		args    string
		message string
		code    wire.Code
		origin  wire.Origin
		who     principal.Principal
		exit    int
		inner   bool // a Code Mode inner call (RunOwnerOnly)
		noArgs  bool // the call carries no decoded arguments
	}{
		// :250 the caller may not use _owner at all (directAdmin, :223, says no)
		{name: "member outside the group", who: mallory, facts: groupAdmins, args: `{"action":"get","kind":"run","name":"r1"}`, exit: 2, code: wire.CodeDenied, message: caller},
		{name: "role none", who: principal.Principal{Account: "ada"}, facts: groupAdmins, args: `{"action":"list","kind":"run"}`, exit: 2, code: wire.CodeDenied, message: caller},
		{name: "admin with no account", who: principal.Principal{Role: principal.RoleAdmin}, facts: fixedAdmins{in: []string{""}}, args: `{"action":"list","kind":"run"}`, exit: 2, code: wire.CodeDenied, message: caller},
		{name: "admin through MCP", who: adminAda, facts: groupAdmins, origin: wire.OriginMCP, args: `{"action":"get","kind":"run","name":"r1"}`, exit: 2, code: wire.CodeDenied, message: caller},
		{name: "admin through serve", who: adminAda, facts: groupAdmins, origin: wire.OriginServe, args: `{"action":"get","kind":"run","name":"r1"}`, exit: 2, code: wire.CodeDenied, message: caller},
		{name: "admin through a forced SSH key", who: adminAda, facts: groupAdmins, origin: wire.OriginSSHForced, args: `{"action":"get","kind":"run","name":"r1"}`, exit: 2, code: wire.CodeDenied, message: caller},
		{name: "admin through Code Mode origin", who: adminAda, facts: groupAdmins, origin: wire.OriginCodeMode, args: `{"action":"get","kind":"run","name":"r1"}`, exit: 2, code: wire.CodeDenied, message: caller},
		{name: "admin's Code Mode inner call", who: adminAda, facts: groupAdmins, inner: true, args: `{"action":"get","kind":"run","name":"r1"}`, exit: 2, code: wire.CodeDenied, message: caller},
		{name: "group database unreadable", who: adminAda, facts: fixedAdmins{in: []string{"ada"}, err: errors.New("unreadable")}, args: `{"action":"get","kind":"run","name":"r1"}`, exit: 2, code: wire.CodeDenied, message: caller},
		{name: "no arguments, not the box", who: mallory, facts: groupAdmins, noArgs: true, exit: 2, code: wire.CodeDenied, message: caller}, // the caller check runs before the arguments are read
		// :255 the arguments are not an action and a kind
		{name: "service, no arguments", who: svc, noArgs: true, exit: 2, code: wire.CodeUsage, message: usage},
		{name: "service, empty object", who: svc, args: `{}`, exit: 2, code: wire.CodeUsage, message: usage},
		{name: "service, no kind", who: svc, args: `{"action":"list"}`, exit: 2, code: wire.CodeUsage, message: usage},
		{name: "root, no action", who: root, args: `{"kind":"run"}`, exit: 2, code: wire.CodeUsage, message: usage},
		{name: "admin, no kind", who: adminAda, facts: groupAdmins, origin: wire.OriginCLI, args: `{"action":"get"}`, exit: 2, code: wire.CodeUsage, message: usage},
		// :260 an admin's write that is not a set of their own account
		{name: "admin clears", who: adminAda, facts: groupAdmins, args: `{"action":"clear","kind":"run","name":"r1"}`, exit: 2, code: wire.CodeDenied, message: self},
		{name: "admin sets for someone else", who: adminAda, facts: groupAdmins, args: `{"action":"set","kind":"run","name":"r1","owner":"mallory"}`, exit: 2, code: wire.CodeDenied, message: self},
		{name: "admin sets without an owner", who: adminAda, facts: groupAdmins, args: `{"action":"set","kind":"run","name":"r1"}`, exit: 2, code: wire.CodeDenied, message: self},
		{name: "admin names an unknown action", who: adminAda, facts: groupAdmins, args: `{"action":"drop","kind":"run","name":"r1"}`, exit: 2, code: wire.CodeDenied, message: self},
		{name: "second admin (member role) clears", who: memberAda, facts: groupAdmins, origin: wire.OriginCLI, args: `{"action":"clear","kind":"run","name":"r1"}`, exit: 2, code: wire.CodeDenied, message: self},
		// :263 an admin never records a device's owner, whatever the name or the kind's spelling
		{name: "admin sets a device", who: adminAda, facts: groupAdmins, args: `{"action":"set","kind":"device","name":"d9","owner":"ada"}`, exit: 2, code: wire.CodeDenied, message: runsOnly},
		{name: "admin sets an unknown kind", who: adminAda, facts: groupAdmins, args: `{"action":"set","kind":"gadget","name":"d9","owner":"ada"}`, exit: 2, code: wire.CodeDenied, message: runsOnly},
		// :284 an admin's set never replaces another account's record
		{name: "admin sets a run owned by alice", who: adminAda, facts: groupAdmins, args: `{"action":"set","kind":"run","name":"r1","owner":"ada"}`, exit: 2, code: wire.CodeDenied, message: taken},
		// :298 the store refuses the record's shape: usage, for an admin's read and for the box alike
		{name: "admin gets an unknown kind", who: adminAda, facts: groupAdmins, args: `{"action":"get","kind":"gadget","name":"r1"}`, exit: 2, code: wire.CodeUsage, message: "sqlite: invalid owner record: kind \"gadget\""},
		{name: "admin lists an unknown kind", who: adminAda, facts: groupAdmins, args: `{"action":"list","kind":"gadget"}`, exit: 2, code: wire.CodeUsage, message: "sqlite: invalid owner record: kind \"gadget\""},
		{name: "admin gets a malformed run id", who: adminAda, facts: groupAdmins, args: `{"action":"get","kind":"run","name":"../x"}`, exit: 2, code: wire.CodeUsage, message: "sqlite: invalid owner record: run id \"../x\""},
		{name: "admin gets with no name", who: adminAda, facts: groupAdmins, args: `{"action":"get","kind":"run"}`, exit: 2, code: wire.CodeUsage, message: "sqlite: invalid owner record: run id \"\""},
		{name: "service gets a malformed device name", who: svc, args: `{"action":"get","kind":"device","name":"x_y"}`, exit: 2, code: wire.CodeUsage, message: "sqlite: invalid owner record: device name \"x_y\""},
		{name: "service clears a malformed run id", who: svc, args: `{"action":"clear","kind":"run","name":"a..b/c"}`, exit: 2, code: wire.CodeUsage, message: "sqlite: invalid owner record: run id \"a..b/c\""},
		{name: "service sets with no owner", who: svc, args: `{"action":"set","kind":"run","name":"r1"}`, exit: 2, code: wire.CodeUsage, message: "sqlite: invalid owner record: empty owner"},
		{name: "service sets a malformed owner", who: svc, args: `{"action":"set","kind":"run","name":"r1","owner":"bad owner"}`, exit: 2, code: wire.CodeUsage, message: "sqlite: invalid owner record: owner \"bad owner\""},
		{name: "root lists an unknown kind", who: root, args: `{"action":"list","kind":"gadget"}`, exit: 2, code: wire.CodeUsage, message: "sqlite: invalid owner record: kind \"gadget\""},
		// :295 an unknown action is usage for the box (a person's meets :260 first)
		{name: "service names an unknown action", who: svc, args: `{"action":"drop","kind":"run","name":"r1"}`, exit: 2, code: wire.CodeUsage, message: "sqlite: invalid owner record: action \"drop\""},
	} {
		t.Run(tc.name, func(t *testing.T) {
			owners := testOwners(t)
			must(t, owners.SetOwner(t.Context(), sqlite.OwnerRun, "r1", "alice"))
			h := ownerHandler(owners, tc.facts)
			var args service.Args
			if !tc.noArgs {
				var err error
				args, err = decoders(map[string]service.Handler{"_owner": h})["_owner"](json.RawMessage(tc.args))
				must(t, err)
			}
			out, _ := h(t.Context(), &service.Request{Caller: service.Caller{Principal: tc.who, Origin: tc.origin, RunOwnerOnly: tc.inner}, Args: args})
			if out.Code != tc.exit || out.Err == nil || out.Err.Code != tc.code || out.Err.Message != tc.message {
				t.Fatalf("%s: got exit %d err %+v, want exit %d %s %q", tc.args, out.Code, out.Err, tc.exit, tc.code, tc.message)
			}
			if out.Err.Effect != wire.EffectNone || out.Err.Data != nil || out.Result != nil || out.Started {
				t.Fatalf("%s: a refusal carried effect %q data %s result %s started %v", tc.args, out.Err.Effect, out.Err.Data, out.Result, out.Started)
			}
			runs, err := owners.Owners(t.Context(), sqlite.OwnerRun)
			must(t, err)
			devices, err := owners.Owners(t.Context(), sqlite.OwnerDevice)
			must(t, err)
			if !reflect.DeepEqual(runs, map[string]string{"r1": "alice"}) || len(devices) != 0 {
				t.Fatalf("%s: refused, but the store is now %v %v", tc.args, runs, devices)
			}
		})
	}
}

// TestOwnerStoreFailureIsADeviceFailure pins owner_store.go:301: a store that cannot answer is exit 20 and device_failure
// for every action and every caller allowed to ask (TestOwnerReadsFailClosed asserts only a non-zero exit, for an
// admin's get and list). The message is the store's own, so it is checked to carry the closed-database text, and not to be
// mistaken for a usage refusal.
func TestOwnerStoreFailureIsADeviceFailure(t *testing.T) {
	svc := principal.Principal{Account: "frostline", Role: principal.RoleService}
	adminAda := principal.Principal{Account: "ada", Role: principal.RoleAdmin}
	for _, tc := range []struct {
		name string
		args string
		who  principal.Principal
	}{
		{name: "service gets", who: svc, args: `{"action":"get","kind":"run","name":"r1"}`},
		{name: "service lists", who: svc, args: `{"action":"list","kind":"run"}`},
		{name: "service sets", who: svc, args: `{"action":"set","kind":"run","name":"r1","owner":"alice"}`},
		{name: "service clears", who: svc, args: `{"action":"clear","kind":"run","name":"r1"}`},
		{name: "admin gets", who: adminAda, args: `{"action":"get","kind":"run","name":"r1"}`},
		{name: "admin lists", who: adminAda, args: `{"action":"list","kind":"device"}`},
		{name: "admin claims a run", who: adminAda, args: `{"action":"set","kind":"run","name":"r1","owner":"ada"}`},
	} {
		t.Run(tc.name, func(t *testing.T) {
			owners := testOwners(t)
			must(t, owners.Close())
			h := ownerHandler(owners, fixedAdmins{in: []string{"ada"}})
			args, err := decoders(map[string]service.Handler{"_owner": h})["_owner"](json.RawMessage(tc.args))
			must(t, err)
			out, _ := h(t.Context(), &service.Request{Caller: service.Caller{Principal: tc.who, Origin: wire.OriginCLI}, Args: args})
			if out.Code != 20 || out.Err == nil || out.Err.Code != wire.CodeDeviceFailure || out.Err.Effect != wire.EffectNone ||
				!strings.Contains(out.Err.Message, "sql: database is closed") || out.Result != nil || out.Started {
				t.Fatalf("%s: %+v", tc.args, out)
			}
		})
	}
}

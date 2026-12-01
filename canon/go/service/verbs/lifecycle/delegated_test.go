package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"testing"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/principal"
	"frostline/schema"
	"frostline/service"
)

// REVIEW-1799b P1. A call the service account makes for a member (the service-side CLI relaying her verb through the front)
// reaches these handlers as that member: UID and PID are the service's, Account and Role hers. Their owner rules bind it.
var aliceViaTheService = principal.Principal{Role: principal.RoleMember, Account: "alice", UID: 990, Delegated: true} //nolint:gochecknoglobals // a fixed test principal

func TestARemoveMadeForAMemberCannotTakeAnotherMembersApp(t *testing.T) {
	for _, target := range []string{"bob/Probe", "Probe", "/state/apps/bob/Probe.app"} {
		reg := newRegistry()
		reply, out, _ := runRemove(t, removeHandler(t, reg, nil), aliceViaTheService, `{"target":"`+target+`"}`, wire.OutputJSON)
		if len(reg.removed) != 0 && reg.removed[0] == "bob/Probe" {
			t.Fatalf("remove %s made for alice took bob's private app: exit %d %s", target, reply.Code, out)
		}
	}
	reg := newRegistry()
	if reply, out, _ := runRemove(t, removeHandler(t, reg, nil), aliceViaTheService, `{"target":"bob/Probe"}`, wire.OutputJSON); reply.Code == 0 || len(reg.removed) != 0 {
		t.Fatalf("exit %d: %s", reply.Code, out)
	}
	if reply, out, _ := runRemove(t, removeHandler(t, reg, nil), aliceViaTheService, `{"target":"alice/Probe"}`, wire.OutputJSON); reply.Code != 0 || len(reg.removed) != 1 || reg.removed[0] != "alice/Probe" {
		t.Fatalf("her own app: exit %d: %s", reply.Code, out)
	}
}

// The kit's own call, which names nobody, is the service principal's: it removes what it is told to (an operator or the
// cache build's own cleanup), as before. A call a person makes through the service-side CLI never arrives as it.
func TestARemoveThatNamesNobodyIsTheKitsOwn(t *testing.T) {
	reg := newRegistry()
	if reply, _, _ := runRemove(t, removeHandler(t, reg, nil), principal.Principal{Role: principal.RoleService, Account: "frostline", UID: 990}, `{"target":"bob/Probe"}`, wire.OutputJSON); reply.Code != 0 || len(reg.removed) != 1 {
		t.Fatalf("exit %d, removed %v", reply.Code, reg.removed)
	}
}

// `apps` for a member asks the registry for her apps, never for every account's.
func TestAppsMadeForAMemberAsksForHerOwn(t *testing.T) {
	var asked []string
	reads := psReads(t, nil)
	reads.Facts = teamFacts{}
	reads.AppsDir = "/state/apps"
	reads.Apps = func(account string) ([]lifecycle.App, error) { asked = append(asked, account); return nil, nil }
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.NativeDecoders(&cat)["apps"](json.RawMessage(`{}`))
	if err != nil {
		t.Fatal(err)
	}
	for _, p := range []principal.Principal{aliceViaTheService, {Role: principal.RoleService, UID: 990}} {
		var out bytes.Buffer
		if _, err := (&Apps{reads}).Handle(context.Background(), &service.Request{Caller: service.Caller{Principal: p, Team: true}, Stdout: &out, Stderr: &bytes.Buffer{}, Output: wire.OutputJSON, Args: args}); err != nil {
			t.Fatal(err)
		}
	}
	if len(asked) != 2 || asked[0] != "alice" || asked[1] != "" {
		t.Fatalf("the registry was asked for %q", asked)
	}
}

// `add` made for a member files under her own name, never at the top level, where everyone's `up` would find it.
func TestAddMadeForAMemberIsPrivateToHer(t *testing.T) {
	h := &addHarness{store: &fakeStore{}}
	if reply, out, _ := h.call(t, aliceViaTheService, `{"source":"/x/Probe.app","no_warm":true}`, wire.OutputJSON); reply.Code != 0 || decode(t, out)["name"] != "alice/Probe" || h.store.plan.Owner != "alice" {
		t.Fatalf("exit %d: %s", reply.Code, out)
	}
	for name, raw := range map[string]string{"shared": `{"source":"/x/Probe.app","name":"Probe","shared":true}`,
		"into bob's namespace": `{"source":"/x/Probe.app","name":"bob/Probe"}`} {
		h := &addHarness{store: &fakeStore{}}
		reply, out, _ := h.call(t, aliceViaTheService, raw, wire.OutputJSON)
		if reply.Code != 2 || decode(t, out)["error"] != "permission" || h.store.plan != nil {
			t.Fatalf("%s: exit %d: %s", name, reply.Code, out)
		}
	}
}

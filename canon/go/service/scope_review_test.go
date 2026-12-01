package service

import (
	"encoding/json"
	"io"
	"log/slog"
	"testing"

	"frostline/api/local"
	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/service/authz"
)

// reviewFacts is a team box with the member alice, the member bob and the admin carol.
type reviewFacts struct{ owners map[string]string }

func (f reviewFacts) Owner(device string) (string, bool, error) {
	owner, found := f.owners[device]
	return owner, found, nil
}
func (reviewFacts) InGroup(account, group string) (bool, error) {
	return account == "carol" && group == authz.AdminGroup, nil
}
func (reviewFacts) MemberList() ([]string, error) { return []string{"alice", "bob", "carol"}, nil }
func (reviewFacts) UID(account string) (uint32, bool, error) {
	uid := map[string]uint32{"alice": 1001, "bob": 1002, "carol": 1003}[account]
	return uid, uid != 0, nil
}

type forceArgs struct{ noArgs }

func (forceArgs) Force() bool { return true }

func reviewServer(t *testing.T, owners map[string]string, sessions *scopeSessions) *Server {
	t.Helper()
	route := func(_ Args, granted bool, _ map[string]string) (Impl, error) { //nolint:unparam // the route signature
		if !granted {
			return ImplLegacy, nil
		}
		return ImplGo, nil
	}
	return &Server{cfg: Config{Facts: reviewFacts{owners}, Log: slog.New(slog.NewTextHandler(io.Discard, nil)), Sessions: sessions,
		Natives: liveNatives(t, route)}}
}

// An admin's --force reaches another member's device from a plain call, never from Code Mode, even on a run the admin owns.
func TestCodeModeForceDoesNotReachAnotherMembersDevice(t *testing.T) {
	t.Parallel()
	owners := map[string]string{"alice": "alice", "bob": "bob", "carol": "carol"}
	server := reviewServer(t, owners, &scopeSessions{runs: map[string]string{"bob": "carol"}})
	admin := authz.Caller{Account: "carol", Team: true}

	code := &wire.Call{Verb: "tap", Device: "bob", RunOwnerOnly: true}
	if _, _, denial, refusal := server.permit(admin, &Verb{Name: "tap", Impl: ImplGo}, code, forceArgs{}); denial == nil || refusal != nil {
		t.Fatalf("Code Mode tap --force on bob's device: denial %v refusal %v", denial, refusal)
	}
	plain := &wire.Call{Verb: "tap", Device: "bob"}
	verb := &Verb{Name: "tap", Impl: ImplGo}
	if grant, _, denial, refusal := server.permit(admin, verb, plain, forceArgs{}); !grant.Valid() || denial != nil || refusal != nil || verb.Impl != ImplGo {
		t.Fatalf("plain tap --force on bob's device: grant %v denial %v refusal %v impl %s", grant.Valid(), denial, refusal, verb.Impl)
	}
	own := &wire.Call{Verb: "tap", Device: "carol", RunOwnerOnly: true}
	server = reviewServer(t, owners, &scopeSessions{runs: map[string]string{"carol": "carol"}})
	verb = &Verb{Name: "tap", Impl: ImplGo}
	if grant, _, denial, refusal := server.permit(admin, verb, own, forceArgs{}); !grant.Valid() || denial != nil || refusal != nil || verb.Impl != ImplGo {
		t.Fatalf("Code Mode tap on the admin's own device and run: grant %v denial %v refusal %v", grant.Valid(), denial, refusal)
	}
}

// A no-device tap resolved to alice's device at admission; the device changes hands before the commit check.
func TestCommitRefusesAResolvedDefaultDeviceThatChangedHands(t *testing.T) {
	t.Parallel()
	owners := map[string]string{"alice": "alice"}
	server := reviewServer(t, owners, &scopeSessions{live: map[string][]string{"alice": {"alice"}}})
	verb := &Verb{Name: "tap", Impl: ImplGo}
	call := &wire.Call{Verb: "tap"}
	caller := authz.Caller{Account: "alice", Team: true}
	if grant, _, denial, refusal := server.permit(caller, verb, call, noArgs{}); !grant.Valid() || denial != nil || refusal != nil || call.Device != "alice" {
		t.Fatalf("admission: grant %v denial %v refusal %v device %q", grant.Valid(), denial, refusal, call.Device)
	}
	owners["alice"] = "bob"
	group := uint32(1)
	member := principal.Principal{Account: "alice", Role: principal.RoleMember}
	if err := server.reauthorize(admitterOf(local.Policy{UsersGID: &group}), member, verb, call, noArgs{}); err == nil {
		t.Fatal("the commit check passed after the resolved default device changed hands")
	}
}

// The refusal for a call that names no device while several are up carries the next command as a JSON object.
func TestSeveralDevicesRefusalNamesEveryDeviceAndTheNextCommand(t *testing.T) {
	t.Parallel()
	server := reviewServer(t, map[string]string{"alice": "alice", "alice-2": "alice"},
		&scopeSessions{live: map[string][]string{"alice": {"alice", "alice-2"}}})
	_, _, denial, refusal := server.permit(authz.Caller{Account: "alice", Team: true}, &Verb{Name: "look", Impl: ImplGo}, &wire.Call{Verb: "look"}, noArgs{})
	if denial != nil || refusal == nil {
		t.Fatalf("denial %v refusal %v", denial, refusal)
	}
	var got struct {
		Cmd     string   `json:"cmd"`
		Error   string   `json:"error"`
		Message string   `json:"message"`
		Next    string   `json:"next"`
		Devices []string `json:"devices"`
		OK      bool     `json:"ok"`
	}
	if err := json.Unmarshal(refusal.Printed("look"), &got); err != nil {
		t.Fatal(err)
	}
	const next = "frostline --device alice look   (or export FROSTLINE_DEVICE=NAME once for this shell)"
	if got.OK || got.Cmd != "look" || got.Error != "usage" || len(got.Devices) != 2 || got.Devices[1] != "alice-2" || got.Message != refusal.Message || got.Next != next {
		t.Fatalf("refusal data %s", refusal.Printed("look"))
	}
}

package main

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/adapters/hostfacts"
	"frostline/domain/principal"
	"frostline/service"
)

type oracleCase struct {
	Denial    *string `json:"denial"`
	Caller    string  `json:"caller"`
	Named     string  `json:"named"`
	Device    string  `json:"device"`
	RunOwner  string  `json:"run_owner"`
	Service   bool    `json:"service"`
	OwnerOnly bool    `json:"owner_only"`
	Session   bool    `json:"session"`
}

type oracleFacts struct {
	owners  map[string]string
	uids    map[string]uint32
	admins  map[string]bool
	members []string
}

func (f oracleFacts) InGroup(a, _ string) (bool, error) { return f.admins[a], nil }
func (f oracleFacts) MemberList() ([]string, error)     { return f.members, nil }
func (f oracleFacts) UID(a string) (uint32, bool, error) {
	u, ok := f.uids[a]
	return u, ok, nil
}
func (f oracleFacts) Owner(d string) (string, bool, error) {
	o, ok := f.owners[d]
	return o, ok, nil
}

// The reviewer of #1447 (REVIEW-1447-r3) wrote a second oracle for the read gate: members, an admin, the service and root,
// every device shape, no device named, and every session shape. Each answer of the real Python gate is run through the
// real readGated wrapper with the principal's real role: the verdict, the words and, for a named account, the device the
// handler reads must all agree. Both verbs go through the same wrapper.
func TestReadGatedMatchesTheReviewersOracle(t *testing.T) {
	t.Parallel()
	raw, err := os.ReadFile(filepath.Join("..", "..", "service", "authz", "testdata", "read_oracle_cases.json"))
	if err != nil {
		t.Fatal(err)
	}
	var fx struct {
		Owners  map[string]string `json:"owners"`
		UIDs    map[string]uint32 `json:"uids"`
		Members []string          `json:"members"`
		Admins  []string          `json:"admins"`
		Cases   []oracleCase      `json:"cases"`
	}
	if err = json.Unmarshal(raw, &fx); err != nil {
		t.Fatal(err)
	}
	if len(fx.Cases) < 900 {
		t.Fatalf("%d cases", len(fx.Cases))
	}
	admins := map[string]bool{}
	for _, a := range fx.Admins {
		admins[a] = true
	}
	facts := oracleFacts{owners: fx.Owners, uids: fx.UIDs, members: fx.Members, admins: admins}
	var allowed, denied int
	for _, c := range fx.Cases {
		role, account := principal.RoleMember, c.Caller
		switch {
		case c.Caller == "root":
			role, account = principal.RoleRoot, ""
		case c.Service:
			role, account = principal.RoleService, ""
		case admins[c.Caller]:
			role = principal.RoleAdmin
		}
		probe := newGateProbe(fx.Owners, &hostfacts.StatusSession{}, nil)
		probe.deps.facts = facts
		probe.deps.session = func(_ context.Context, device, asked string) (hostfacts.StatusSession, error) {
			// ReadStatusSession for a named caller: the run's owner is returned only when it is the caller's.
			switch {
			case !c.Session:
				return hostfacts.StatusSession{}, os.ErrNotExist
			case c.RunOwner == "" || asked != "" && c.RunOwner != asked:
				return hostfacts.StatusSession{}, hostfacts.ErrStatusOwner
			}
			return hostfacts.StatusSession{ID: "r", Owner: c.RunOwner}, nil
		}
		for _, verb := range []string{"look", "screenshot"} {
			ranDevice, ran := "", false
			next := func(_ context.Context, call *service.Request) (service.Reply, error) {
				ran, ranDevice = true, string(call.Device)
				return service.Reply{Started: true}, nil
			}
			call := statusCall(t, account, true, c.Named)
			call.Principal.Role = role
			call.RunOwnerOnly = c.OwnerOnly
			var out, errOut statusOut
			call.Stdout, call.Stderr = &out, &errOut
			outcome, _ := readGated(probe.deps, verb, next)(t.Context(), call)
			if c.Denial == nil {
				allowed++
				if !ran || outcome.Err != nil {
					t.Errorf("%s %+v: Go refused (%+v), Python allows", verb, c, outcome.Err)
				} else if account != "" && ranDevice != c.Device {
					t.Errorf("%s %+v: handler read %q, Python reads %q", verb, c, ranDevice, c.Device)
				}
				continue
			}
			denied++
			if ran || outcome.Err == nil || outcome.Err.Message != *c.Denial || !strings.Contains(out.String()+errOut.String(), *c.Denial) {
				t.Errorf("%s %+v: ran %v, outcome %+v, Python refuses with %q", verb, c, ran, outcome.Err, *c.Denial)
			}
		}
	}
	if allowed == 0 || denied == 0 {
		t.Fatalf("allowed %d denied %d", allowed, denied)
	}
}

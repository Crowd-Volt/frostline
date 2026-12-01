package main

import (
	"context"
	"encoding/json"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/service"
)

// A late-gated read handler runs on the read gate's deferral (an unowned device): it applies the gate itself.
func TestTheStatusLateHandlerRunsOnTheReadDeferral(t *testing.T) {
	t.Parallel()
	var mu sync.Mutex
	var got *service.Request
	b := newBoxLate(t, true, time.Second, nil, map[string]service.Handler{
		"status": func(_ context.Context, c *service.Request) (service.Reply, error) {
			mu.Lock()
			got = c
			mu.Unlock()
			return service.Reply{Code: 0, Started: true}, nil
		},
	})
	r := roundTrip(t, b.sock, call("status", "free1", `{}`, nil))
	mu.Lock()
	defer mu.Unlock()
	if got == nil || r.exit == nil || r.exit.Code != 0 {
		t.Fatalf("handler call %+v, reply %+v", got, r)
	}
	if !got.Team {
		t.Fatal("the handler was not told the connection is a team connection")
	}
}

// The effect-time recheck applies the same late-read rule as dispatch: a registered late handler that commits on the
// read gate's deferral is still authorized at commit (REVIEW-1573-r1 N1).
func TestALateReadHandlerCommitsOnTheDeferral(t *testing.T) {
	t.Parallel()
	var mu sync.Mutex
	var commitErr error
	committed := false
	b := newBoxLate(t, true, time.Second, nil, map[string]service.Handler{
		"status": func(_ context.Context, c *service.Request) (service.Reply, error) {
			err := c.Commit()
			mu.Lock()
			commitErr, committed = err, true
			mu.Unlock()
			if err != nil {
				return service.Reply{Code: 2, Err: &wire.Error{Code: wire.CodeDenied, Message: err.Error(), Effect: wire.EffectNone}}, nil //nolint:nilerr // the failure is the reply
			}
			return service.Reply{Code: 0, Started: true}, nil
		},
	})
	r := roundTrip(t, b.sock, call("status", "free1", `{}`, nil))
	mu.Lock()
	defer mu.Unlock()
	if !committed || commitErr != nil || r.exit == nil || r.exit.Code != 0 {
		t.Fatalf("committed %v err %v reply %+v", committed, commitErr, r)
	}
}

type statusFacts struct {
	owners  map[string]string
	members []string
}

func (f statusFacts) InGroup(string, string) (bool, error) { return false, nil }
func (f statusFacts) MemberList() ([]string, error)        { return f.members, nil }
func (f statusFacts) UID(a string) (uint32, bool, error) {
	return map[string]uint32{"alice": 5001, "bob": 5002}[a], true, nil
}
func (f statusFacts) Owner(d string) (string, bool, error) {
	o, ok := f.owners[d]
	return o, ok, nil
}

func statusCall(t *testing.T, account string, team bool, device string) *service.Request {
	t.Helper()
	args, err := service.SchemaDecoder(catalog(), "status")(json.RawMessage(`{}`))
	if err != nil {
		t.Fatal(err)
	}
	role := principal.RoleMember
	if account == "" {
		role = principal.RoleService
	}
	return &service.Request{
		Caller: service.Caller{Principal: principal.Principal{Account: account, Role: role}, Team: team},
		Args:   args,
		Device: wire.DeviceID(device),
		Output: wire.OutputJSON,
		Reply:  wire.ReplyText,
	}
}

type statusOut struct {
	strings.Builder
}

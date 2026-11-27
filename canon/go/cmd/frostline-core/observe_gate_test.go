package main

import (
	"context"
	"os"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/adapters/hostfacts"
	"frostline/api/wire"
	"frostline/service"
	"frostline/service/authz"
)

type gateProbe struct {
	deps         statusDeps
	askedDevice  string
	askedAccount string
	asked        int
}

func newGateProbe(owners map[string]string, sess *hostfacts.StatusSession, sessErr error) *gateProbe {
	p := &gateProbe{}
	p.deps = statusDeps{
		session: func(_ context.Context, device, account string) (hostfacts.StatusSession, error) {
			p.asked++
			p.askedDevice, p.askedAccount = device, account
			return *sess, sessErr
		},
		facts: statusFacts{owners: owners, members: []string{"alice", "bob"}},
		now:   time.Now,
	}
	return p
}

// review of #1447 B1: a member's look and screenshot run on her default device, or on a device nothing owns yet, and are
// refused on another member's, exactly where Python's read gate (frostline_users.code_read_denial) refuses them.
func TestReadGatedAppliesTheReadGateAndResolvesTheDefaultDevice(t *testing.T) {
	t.Parallel()
	owners := map[string]string{"alice": "alice", "bob": "bob"}
	live := hostfacts.StatusSession{ID: "s1", Owner: "alice"}
	for _, tc := range []struct {
		sessErr    error
		name       string
		account    string
		device     string
		wantDevice string
		wantDenied string
		sess       hostfacts.StatusSession
		team       bool
		owner      bool
		wantRun    bool
	}{
		{name: "no device runs on her default device", account: "alice", team: true, sessErr: os.ErrNotExist, wantRun: true, wantDevice: "alice"},
		{name: "no device with her own live session", account: "alice", team: true, sess: live, wantRun: true, wantDevice: "alice"},
		{name: "her own unowned default device, named", account: "bob", team: true, device: "bob", sessErr: os.ErrNotExist, wantRun: true, wantDevice: "bob"},
		{name: "her own device", account: "alice", team: true, device: "alice", sess: live, wantRun: true, wantDevice: "alice"},
		{name: "another member's device", account: "bob", team: true, device: "alice", sessErr: os.ErrNotExist,
			wantDenied: "Device alice is private to its owner."},
		{name: "another member's live run", account: "bob", team: true, device: "alice", sessErr: hostfacts.ErrStatusOwner,
			wantDenied: "Device alice is private to its owner."},
		{name: "a free device that is not her default", account: "alice", team: true, device: "free1", sessErr: os.ErrNotExist,
			wantDenied: "Device free1 is private to its owner."},
		{name: "her default device with a run that has no owner record", account: "bob", team: true, device: "bob",
			sessErr: hostfacts.ErrStatusOwner, wantDenied: "Device bob is private to its owner."},
		{name: "a code-mode run on another device", account: "alice", team: true, device: "alice", owner: true, sess: hostfacts.StatusSession{ID: "s2", Owner: "bob"},
			wantDenied: "A code-mode run reads only the selected device and its own run records."},
		{name: "a code-mode run on her own run", account: "alice", team: true, device: "alice", owner: true, sess: live, wantRun: true, wantDevice: "alice"},
		{name: "root or the service", device: "alice", team: true, wantRun: true, wantDevice: "alice"},
		{name: "a single-user box", account: "bob", device: "alice", wantRun: true, wantDevice: "alice"},
		{name: "a single-user box with no device", account: "bob", wantRun: true, wantDevice: ""},
	} {
		t.Run(tc.name, func(t *testing.T) {
			probe := newGateProbe(owners, &tc.sess, tc.sessErr)
			ran, ranDevice := false, ""
			next := func(_ context.Context, c *service.Call) service.Outcome {
				ran, ranDevice = true, string(c.Device)
				return service.Outcome{Started: true}
			}
			c := statusCall(t, tc.account, tc.team, tc.device)
			c.RunOwnerOnly = tc.owner
			var out, errOut statusOut
			c.Stdout, c.Stderr = &out, &errOut
			o := readGated(probe.deps, "look", next)(t.Context(), c)
			if tc.wantRun != ran || ranDevice != tc.wantDevice && tc.wantRun {
				t.Fatalf("ran %v on %q, want run %v on %q (outcome %+v)", ran, ranDevice, tc.wantRun, tc.wantDevice, o)
			}
			if tc.wantDenied != "" {
				if o.Err == nil || o.Err.Code != wire.CodeDenied || o.Err.Message != tc.wantDenied || !strings.Contains(errOut.String(), tc.wantDenied) ||
					!strings.Contains(string(o.Err.Data), `"cmd": "look"`) || !strings.Contains(string(o.Err.Data), `"error": "permission"`) {
					t.Fatalf("outcome %+v stderr %q", o, errOut.String())
				}
				return
			}
			if o.Err != nil {
				t.Fatalf("outcome %+v", o)
			}
			if !tc.team || tc.account == "" {
				if probe.asked != 0 {
					t.Fatalf("a caller the gate does not apply to read the session record (%d reads)", probe.asked)
				}
				return
			}
			if probe.askedDevice != tc.wantDevice || probe.askedAccount != tc.account {
				t.Fatalf("read %q as %q", probe.askedDevice, probe.askedAccount)
			}
		})
	}
}

func TestReadGatedFailsClosedOnAnUnreadableSessionRecord(t *testing.T) {
	t.Parallel()
	probe := newGateProbe(map[string]string{"alice": "alice"}, &hostfacts.StatusSession{}, os.ErrPermission)
	ran := false
	c := statusCall(t, "alice", true, "alice")
	c.Stdout, c.Stderr = &statusOut{}, &statusOut{}
	o := readGated(probe.deps, "screenshot", func(context.Context, *service.Call) service.Outcome { ran = true; return service.Outcome{} })(t.Context(), c)
	if ran || o.Err == nil || o.Err.Code != wire.CodeDeviceFailure {
		t.Fatalf("ran %v outcome %+v", ran, o)
	}
}

// The whole route: look and screenshot reach their handlers on the read gate's deferral, as a member on her default
// device (nothing says "needs a check Frostline cannot make yet"), and the handler's gate refuses another member's device.
func TestLookAndScreenshotReachTheirHandlersForAMemberOnATeamBox(t *testing.T) {
	t.Parallel()
	_, _, name := me(t)
	owners := map[string]string{"alice": "alice"}
	for _, verb := range []string{"look", "screenshot"} {
		var mu sync.Mutex
		var devices []string
		probe := newGateProbe(owners, &hostfacts.StatusSession{}, os.ErrNotExist)
		probe.deps.facts = statusFacts{owners: owners, members: []string{"alice", name}}
		fake := func(_ context.Context, c *service.Call) service.Outcome {
			mu.Lock()
			devices = append(devices, string(c.Device))
			mu.Unlock()
			return service.Outcome{Code: 0, Started: true}
		}
		b := newBoxLate(t, true, time.Second, nil, map[string]service.Handler{verb: readGated(probe.deps, verb, fake)})
		own := authz.DefaultDevice(name, probe.deps.facts)
		for _, device := range []string{"", own} {
			r := roundTrip(t, b.sock, call(verb, device, `{}`, nil))
			if r.exit == nil || r.exit.Code != 0 {
				t.Fatalf("%s on %q as a member: %+v", verb, device, r)
			}
		}
		r := roundTrip(t, b.sock, call(verb, "alice", `{}`, nil))
		if r.exit == nil || r.exit.Code != 2 || r.exit.Error == nil || r.exit.Error.Message != "Device alice is private to its owner." {
			t.Fatalf("%s on another member's device: %+v", verb, r)
		}
		mu.Lock()
		if len(devices) != 2 || devices[0] != own || devices[1] != own {
			t.Fatalf("%s handler devices %v, want the default device %q twice", verb, devices, own)
		}
		mu.Unlock()
	}
}

// review of #1447 r3: the production pair of registries goes through NewServer, which refuses a verb in both maps or a late
// handler that is not a late-gated read. A verb added to both coreHandlers and lateReadHandlers fails here.
func TestTheProductionHandlerRegistriesPassNewServer(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	bridge := &legacyBridge{}
	native := coreHandlers(state, bridge, testOwners(t), hostfacts.Host{State: state})
	late := lateReadHandlers(t.TempDir(), state, hostfacts.Host{State: state}, bridge)
	for verb := range late {
		if native[verb] != nil {
			t.Errorf("%s is in both registries", verb)
		}
	}
	for _, verb := range []string{"status", "look", "screenshot"} {
		if late[verb] == nil {
			t.Errorf("%s has no late read handler", verb)
		}
	}
	if _, err := service.NewServer(&service.Config{Handlers: native, LateReadHandlers: late}); err != nil {
		t.Fatalf("the production registries: %v", err)
	}
}

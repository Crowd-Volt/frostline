package service

import (
	"context"
	"io"
	"log/slog"
	"testing"

	"frostline/api/wire"
	"frostline/service/authz"
)

// TestScopeMeansTheCallersDefaultDeviceForALaunch is REVIEW-1799 B1: a plain `frostline up APP` on a team box lands on the
// caller's own default device, as stock did (frostline_core: _DEV_ARG = USERS.default_device(CALLER)), whatever else they have up
// and whoever they are: it is never the solo session, which a member is refused and an admin would take for the whole box.
// `relaunch` is a live-device verb: it follows the one device the caller has up.
func TestScopeMeansTheCallersDefaultDeviceForALaunch(t *testing.T) {
	t.Parallel()
	idle := func(context.Context, *Request) (Reply, error) { return Reply{}, nil }
	natives, err := NewNatives(
		Native{Name: "up", Handle: idle, Repeat: Converges, Gate: LateWrite, Concurrent: true, OwnDevice: true},
		Native{Name: "relaunch", Handle: idle, Repeat: Converges, Gate: LateWrite, Concurrent: true, OnLiveDevice: true},
	)
	if err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct { //nolint:govet // the fields read in the order of the case
		name, verb, device string
		caller             authz.Caller
		live               []string
		wantDevice         string
		wantRefusal        bool
	}{
		{name: "a member's plain up", verb: "up", caller: authz.Caller{Account: "alice", Team: true}, wantDevice: "alice"},
		{name: "a member's plain up with another of her devices up", verb: "up", caller: authz.Caller{Account: "alice", Team: true},
			live: []string{"alice-2"}, wantDevice: "alice"},
		{name: "a member's plain up with two devices up is not refused", verb: "up", caller: authz.Caller{Account: "alice", Team: true},
			live: []string{"alice", "alice-2"}, wantDevice: "alice"},
		{name: "an admin's plain up is their own device, not the whole box", verb: "up", caller: authz.Caller{Account: "bob", Team: true},
			wantDevice: "bob"},
		{name: "a named device is the call's", verb: "up", device: "alice-2", caller: authz.Caller{Account: "alice", Team: true},
			wantDevice: "alice-2"},
		{name: "the service's own up names none", verb: "up", caller: authz.Caller{Team: true}},
		{name: "a box with no accounts has the one session", verb: "up", caller: authz.Caller{Account: "alice"}},
		{name: "a member's plain relaunch with nothing up", verb: "relaunch", caller: authz.Caller{Account: "alice", Team: true}, wantDevice: "alice"},
		{name: "a member's plain relaunch takes the one device up", verb: "relaunch", caller: authz.Caller{Account: "alice", Team: true},
			live: []string{"alice-2"}, wantDevice: "alice-2"},
		{name: "a member's plain relaunch with two up is refused", verb: "relaunch", caller: authz.Caller{Account: "alice", Team: true},
			live: []string{"alice", "alice-2"}, wantRefusal: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			server := &Server{cfg: Config{Facts: scopeFacts{map[string]string{}}, Log: slog.New(slog.NewTextHandler(io.Discard, nil)),
				Sessions: &scopeSessions{live: map[string][]string{"alice": tc.live}}, Natives: natives}}
			device, refusal := server.defaultScope(t.Context(), tc.caller, &Verb{Name: tc.verb, Impl: ImplGo}, &wire.Call{Device: wire.DeviceID(tc.device)}, noArgs{})
			if (refusal != nil) != tc.wantRefusal {
				t.Fatalf("refusal %v, want %v", refusal, tc.wantRefusal)
			}
			if tc.device != "" {
				tc.wantDevice = "" // a call that names its device is not resolved: the call's own stands
			}
			if device != tc.wantDevice {
				t.Fatalf("device %q, want %q", device, tc.wantDevice)
			}
		})
	}
}

// A plain up's permit is decided on the device the scope resolved, and the call carries it on to the handler.
func TestPermitDecidesAPlainUpOnTheCallersDefaultDevice(t *testing.T) {
	t.Parallel()
	idle := func(context.Context, *Request) (Reply, error) { return Reply{}, nil }
	natives, err := NewNatives(Native{Name: "up", Handle: idle, Repeat: Converges, Gate: LateWrite, Concurrent: true, OwnDevice: true})
	if err != nil {
		t.Fatal(err)
	}
	server := &Server{cfg: Config{Facts: scopeFacts{map[string]string{"alice": "alice"}}, Log: slog.New(slog.NewTextHandler(io.Discard, nil)),
		Sessions: &scopeSessions{live: map[string][]string{"alice": {"alice-2"}}}, Natives: natives}}
	call := &wire.Call{Verb: "up"}
	grant, deferred, denial, refusal := server.permit(authz.Caller{Account: "alice", Team: true}, &Verb{Name: "up", Impl: ImplGo}, call, noArgs{})
	if denial != nil || refusal != nil || (!grant.Valid() && !deferred.Valid()) {
		t.Fatalf("grant %v deferred %v denial %v refusal %v", grant, deferred, denial, refusal)
	}
	if call.Device != "alice" {
		t.Fatalf("a plain up is on device %q, want her default device alice", call.Device)
	}
}

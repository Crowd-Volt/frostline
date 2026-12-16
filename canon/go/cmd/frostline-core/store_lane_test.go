package main

import (
	"context"
	"strconv"
	"sync"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/service"
)

// The CLI's tools read the session and ownership stores through the core while the call they serve runs on the account's
// default lane. A store call is never refused because the account's own calls fill that lane or its call slots
// (11-29 canary check 5c: `stats` and `run list` met "device -997 already has its limit of calls queued").
func TestStoreCallsAreNotRefusedWhileTheAccountsCallsFillItsLane(t *testing.T) {
	t.Parallel()
	uid, _ := me(t)
	if uid == 0 {
		t.Skip("root is exempt from the per-account call limit")
	}
	owners := testOwners(t)
	release := make(chan struct{})
	defer close(release)
	b := newBoxWith(t, time.Second, map[string]service.Handler{
		"_session": sessionVerb(owners, t.TempDir(), nil).Handle,
		"look": func(ctx context.Context, _ *service.Request) (service.Reply, error) {
			select {
			case <-release:
			case <-ctx.Done():
			}
			return service.Reply{}, nil
		},
	})
	// every call this account may hold: its whole share of its default lane (no device named), then two devices more
	for i := range service.MaxPerUID {
		device := ""
		if i >= service.MaxPerUIDPerDevice {
			device = "d" + strconv.Itoa(i)
		}
		w := dial(t, b.sock)
		must(t, w.Send(call("look", device, `{}`, nil)))
		frame, fds, err := w.Recv()
		must(t, err)
		for _, fd := range fds {
			_ = fd.Close()
		}
		if _, ok := frame.(wire.Accepted); !ok {
			t.Fatalf("call %d was not accepted: %+v", i, frame)
		}
	}
	var wg sync.WaitGroup
	replies := make([]reply, service.MaxStoreConns)
	for i := range replies {
		wg.Add(1)
		go func() {
			defer wg.Done()
			replies[i] = roundTrip(t, b.sock, call("_session", "", `{"action":"list"}`, nil))
		}()
	}
	wg.Wait()
	for i, r := range replies {
		if r.exit == nil || r.exit.Code != 0 {
			t.Fatalf("store call %d: %+v %+v", i, r, r.exit)
		}
	}
	// the account's ordinary calls keep their own limit
	if r := roundTrip(t, b.sock, call("look", "dx", `{}`, nil)); r.exit == nil || r.exit.Error == nil || r.exit.Error.Code != wire.CodeBusy {
		t.Fatalf("the account's %dth call was not refused: %+v", service.MaxPerUID+1, r)
	}
}

// `doctor` is what a user runs to learn why the box is busy: an account that holds its whole share of calls can still run it, within
// its own small share (12-01 canary check 5: `doctor --host` answered "this account already has 8 Frostline calls open" while the
// registry check ran four devices).
func TestDoctorIsNotRefusedWhileTheAccountHoldsItsCallShare(t *testing.T) {
	t.Parallel()
	uid, _ := me(t)
	if uid == 0 {
		t.Skip("root is exempt from the per-account call limit")
	}
	release := make(chan struct{})
	defer close(release)
	hold := func(ctx context.Context, _ *service.Request) (service.Reply, error) {
		select {
		case <-release:
		case <-ctx.Done():
		}
		return service.Reply{}, nil
	}
	b := newBoxWith(t, time.Second, map[string]service.Handler{"look": hold}) // doctor and ps stay legacy verbs here: the fake CLI answers
	for i := range service.MaxPerUID {
		w := dial(t, b.sock)
		must(t, w.Send(call("look", "d"+strconv.Itoa(i), `{}`, nil)))
		frame, fds, err := w.Recv()
		must(t, err)
		for _, fd := range fds {
			_ = fd.Close()
		}
		if _, ok := frame.(wire.Accepted); !ok {
			t.Fatalf("call %d was not accepted: %+v", i, frame)
		}
	}
	// the account's ordinary calls are at their limit
	if r := roundTrip(t, b.sock, call("look", "dx", `{}`, nil)); r.exit == nil || r.exit.Error == nil || r.exit.Error.Code != wire.CodeBusy {
		t.Fatalf("the account's %dth call was not refused: %+v", service.MaxPerUID+1, r)
	}
	// the process query, which the tools of those calls make, is answered (12-02: the 8-device typing proof)
	if r := roundTrip(t, b.sock, call("_ps", "dp", `{}`, nil)); r.exit == nil || r.exit.Error != nil {
		t.Fatalf("_ps was refused while the account held %d calls: %+v", service.MaxPerUID, r)
	}
	// doctor is admitted, up to its own share, and no further
	for i := range service.MaxDiagCalls {
		w := dial(t, b.sock)
		must(t, w.Send(call("doctor", "sleep"+strconv.Itoa(i), `{}`, nil))) // one device queue takes fewer than the share
		frame, fds, err := w.Recv()
		must(t, err)
		for _, fd := range fds {
			_ = fd.Close()
		}
		if _, ok := frame.(wire.Accepted); !ok {
			t.Fatalf("doctor %d was refused while the account held %d calls: %+v", i, service.MaxPerUID, frame)
		}
	}
	if r := roundTrip(t, b.sock, call("doctor", "sleep-more", `{}`, nil)); r.exit == nil || r.exit.Error == nil || r.exit.Error.Code != wire.CodeBusy {
		t.Fatalf("doctor %d was not refused: %+v", service.MaxDiagCalls+1, r)
	}
}

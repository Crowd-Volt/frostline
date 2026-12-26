package main

import (
	"context"
	"strconv"
	"strings"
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

// `device list` is what a person runs to see who holds the machine, and what a page asks again and again: it is answered while viewers hold
// the account's whole share, beside every process query of its running calls and a crowd of `doctor`s. Once its own lane is full it is
// refused at once, with the reason, not after the wait for a place.
func TestDeviceListIsAnsweredWhileTheAccountHoldsItsCallShare(t *testing.T) {
	t.Parallel()
	uid, _ := me(t)
	if uid == 0 {
		t.Skip("root is exempt from the per-account call limit")
	}
	release := make(chan struct{})
	defer close(release)
	held := heldUntil(release, nil)
	b := newBoxWith(t, time.Second, map[string]service.Handler{"look": held, "_ps": held, "doctor": held,
		"device list": func(context.Context, *service.Request) (service.Reply, error) { return service.Reply{}, nil }})
	hold := func(verb string, from, to int) {
		for i := range to - from {
			w := dial(t, b.sock)
			must(t, w.Send(call(verb, "d"+strconv.Itoa(from+i), `{}`, nil)))
			if frame, ok := firstFrame(t, w).(wire.Accepted); !ok {
				t.Fatalf("%s %d not accepted: %+v", verb, from+i+1, frame)
			}
		}
	}
	list := func() (*wire.Error, time.Duration) {
		began := time.Now()
		r := roundTrip(t, b.sock, call("device list", "", `{}`, nil))
		if r.exit == nil {
			t.Fatalf("no answer: %+v", r)
		}
		return r.exit.Error, time.Since(began)
	}
	hold("look", 0, service.MaxPerUID)
	hold("_ps", 0, service.MaxStoreConns)
	hold("doctor", 0, service.MaxDiagCalls-1)
	for range 5 {
		if refused, took := list(); refused != nil || took > service.ShareWait/2 {
			t.Fatalf("device list after %s: %+v", took, refused)
		}
	}
	hold("doctor", service.MaxDiagCalls-1, service.MaxDiagCalls)
	refused, took := list()
	if refused == nil || refused.Code != wire.CodeBusy || !strings.Contains(refused.Message, "doctor and device list calls open") || took > service.ShareWait/2 {
		t.Fatalf("device list with its lane full, after %s: %+v", took, refused)
	}
}

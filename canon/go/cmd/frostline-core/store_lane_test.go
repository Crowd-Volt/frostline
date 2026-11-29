package main

import (
	"context"
	"path/filepath"
	"strconv"
	"sync"
	"testing"
	"time"

	"frostline/adapters/hostfacts"
	"frostline/api/wire"
	"frostline/service"
)

// The CLI's tools read the session and ownership stores through the core while the call they serve runs on the account's
// default lane. A store call is never refused because the account's own calls fill that lane or its call slots
// (11-29 canary check 5c: `stats` and `run list` met "device -997 already has its limit of calls queued").
func TestStoreCallsAreNotRefusedWhileTheAccountsCallsFillItsLane(t *testing.T) {
	t.Parallel()
	uid, _, _ := me(t)
	if uid == 0 {
		t.Skip("root is exempt from the per-account call limit")
	}
	owners := testOwners(t)
	dir := t.TempDir()
	h := hostfacts.Host{State: filepath.Join(dir, "state"), GroupFile: filepath.Join(dir, "group"), PasswdFile: filepath.Join(dir, "passwd"),
		Owners: owners}
	release := make(chan struct{})
	defer close(release)
	b := newBoxWith(t, false, time.Second, map[string]service.Handler{
		"_owner": ownerHandler(owners, h),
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
			replies[i] = roundTrip(t, b.sock, call("_owner", "", `{"action":"list","kind":"run"}`, nil))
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

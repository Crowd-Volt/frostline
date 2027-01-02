package main

import (
	"context"
	"os"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/service"
)

// Ten agents on one box ask who is up at the same moment. `device list` is about no device, and was queued on one: the account's seventh call
// was refused with "device -1001 already has its limit of calls queued" (01-02: 6 of 12 at once, in every round). They wait for each
// other instead, and never more of them run at once than one account may.
func TestReadsAboutNoDeviceWaitForEachOtherAndAreNotRefused(t *testing.T) {
	t.Parallel()
	var running, most atomic.Int32
	list := func(context.Context, *service.Request) (service.Reply, error) {
		n := running.Add(1)
		defer running.Add(-1)
		for was := most.Load(); n > was && !most.CompareAndSwap(was, n); was = most.Load() {
		}
		time.Sleep(20 * time.Millisecond)
		return service.Reply{}, nil
	}
	b := newBoxWith(t, time.Second, map[string]service.Handler{"device list": list})
	replies := make([]reply, 48)
	var wg sync.WaitGroup
	for i := range replies {
		wg.Add(1)
		go func() {
			defer wg.Done()
			replies[i] = roundTrip(t, b.sock, call("device list", "", `{}`, nil))
		}()
	}
	wg.Wait()
	for i, r := range replies {
		if r.exit == nil || r.exit.Error != nil {
			t.Fatalf("device list %d of %d at once: %+v", i+1, len(replies), r.exit)
		}
	}
	if got := most.Load(); got > service.ReadsAtOnce || got < 2 {
		t.Fatalf("%d ran at once, want 2 to %d", got, service.ReadsAtOnce)
	}
}

// What keeps a device busy, or has it wedged, says nothing about who is up: `device list` is answered.
func TestAReadAboutNoDeviceDoesNotWaitForOne(t *testing.T) {
	t.Parallel()
	if os.Getuid() == 0 {
		t.Skip("root is exempt from the per-account call limit")
	}
	release := make(chan struct{})
	defer close(release)
	answer := func(context.Context, *service.Request) (service.Reply, error) { return service.Reply{}, nil }
	b := newBoxWith(t, time.Second, map[string]service.Handler{"look": heldUntil(release, nil), "device list": answer})
	for i := range service.MaxPerUIDPerDevice {
		w := dial(t, b.sock)
		must(t, w.Send(call("look", "", `{}`, nil)))
		if _, ok := firstFrame(t, w).(wire.Accepted); !ok {
			t.Fatalf("look %d was not accepted", i+1)
		}
	}
	// the device itself keeps its bound
	if r := roundTrip(t, b.sock, call("look", "", `{}`, nil)); r.exit == nil || r.exit.Error == nil || r.exit.Error.Code != wire.CodeBusy {
		t.Fatalf("look %d on one device was not refused: %+v", service.MaxPerUIDPerDevice+1, r.exit)
	}
	if r := roundTrip(t, b.sock, call("device list", "", `{}`, nil)); r.exit == nil || r.exit.Error != nil {
		t.Errorf("device list while the default device is full: %+v", r.exit)
	}
}

// A flood is still bounded: what runs, what waits behind it, and how long. A read that gets no place in its time says which limit held it.
func TestAReadThatFindsNoPlaceSaysSoAfterItsTime(t *testing.T) {
	t.Parallel()
	if os.Getuid() == 0 {
		t.Skip("root is exempt from the per-account call limit")
	}
	release := make(chan struct{})
	b := newBoxWith(t, time.Second, map[string]service.Handler{"device list": heldUntil(release, nil)})
	for i := range service.ReadsAtOnce {
		w := dial(t, b.sock)
		must(t, w.Send(call("device list", "", `{}`, nil)))
		if _, ok := firstFrame(t, w).(wire.Accepted); !ok {
			t.Fatalf("device list %d was not accepted", i+1)
		}
	}
	short := call("device list", "", `{}`, nil)
	short.DeadlineMS = 200
	r := roundTrip(t, b.sock, short)
	if r.exit == nil || r.exit.Error == nil || !strings.Contains(r.exit.Error.Message, "nothing was sent") {
		t.Fatalf("a read past the line's time: %+v", r.exit)
	}
	waits := dial(t, b.sock)
	must(t, waits.Send(call("device list", "", `{}`, nil)))
	release <- struct{}{} // one ends: the one that waits runs
	if frame, ok := firstFrame(t, waits).(wire.Accepted); !ok {
		t.Fatalf("the read in line was not accepted: %+v", frame)
	}
	close(release)
}

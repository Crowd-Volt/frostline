package main

// Regression tests from REVIEW-2131.

import (
	"context"
	"os"
	"strconv"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/service"
)

// heldUntil is a handler that holds its call until release or the call's end, noting whether device ghost's ran.
func heldUntil(release chan struct{}, ghostRan *atomic.Bool) service.Handler {
	return func(ctx context.Context, r *service.Request) (service.Reply, error) {
		if ghostRan != nil && string(r.Device) == "ghost" {
			ghostRan.Store(true)
		}
		select {
		case <-release:
		case <-ctx.Done():
		}
		return service.Reply{}, nil
	}
}

func firstFrame(t *testing.T, w *wire.Conn) wire.Frame {
	t.Helper()
	frame, fds, err := w.Recv()
	must(t, err)
	for _, fd := range fds {
		_ = fd.Close()
	}
	return frame
}

func exitFrame(t *testing.T, w *wire.Conn) *wire.Exit {
	t.Helper()
	for {
		frame, fds, err := w.Recv()
		must(t, err)
		for _, fd := range fds {
			_ = fd.Close()
		}
		if e, ok := frame.(wire.Exit); ok {
			return &e
		}
	}
}

func untilTrue(t *testing.T, what string, cond func() bool) {
	t.Helper()
	for deadline := time.Now().Add(10 * time.Second); !cond(); time.Sleep(time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatalf("timed out waiting until %s", what)
		}
	}
}

func holdShare(t *testing.T, b *box, n int) {
	t.Helper()
	for i := range n {
		w := dial(t, b.sock)
		must(t, w.Send(call("look", "d"+strconv.Itoa(i), `{}`, nil)))
		if _, ok := firstFrame(t, w).(wire.Accepted); !ok {
			t.Fatalf("call %d not accepted", i+1)
		}
	}
}

// F1: a line is bounded by its lane's ceiling (held and waiting together), so a flood past it is refused at once and never takes
// the connections the diagnostic and store lanes were promised: `_ps` is answered while the line is full.
func TestALongLineNeverCrowdsOutTheOtherLanes(t *testing.T) {
	release := make(chan struct{})
	defer close(release)
	b := newBoxWith(t, time.Second, map[string]service.Handler{"look": heldUntil(release, nil)})
	uid := uint32(os.Getuid()) //nolint:gosec // G115: a uid
	holdShare(t, b, service.MaxPerUID)
	flood := service.MaxConnsPerUID - service.MaxPerUID
	for i := range flood {
		w := dial(t, b.sock)
		must(t, w.Send(call("look", "w"+strconv.Itoa(i), `{}`, nil)))
	}
	untilTrue(t, "the line is full and the rest refused", func() bool {
		return b.srv.Waiting(uid) == 2*service.MaxCallShare-service.MaxPerUID && b.srv.Slots(uid) <= 2*service.MaxCallShare
	})
	r := roundTrip(t, b.sock, call("_ps", "dp", `{}`, nil))
	if r.exit != nil && r.exit.Error != nil {
		t.Fatalf("_ps refused while the line is full: %s", r.exit.Error.Message)
	}
}

// F3: every waiter judges the share by the account's devices, not by none: the third in line is refused with the share that holds
// it (5 devices up: 10), not 8.
func TestAWaiterIsRefusedWithItsAccountsShare(t *testing.T) {
	release := make(chan struct{})
	b := newBoxPark(t, time.Second, map[string]service.Handler{"look": heldUntil(release, nil)}, nil, nil, nil,
		func(cfg *service.Config, _ string) { cfg.Sessions = devicesUp(5) })
	uid := uint32(os.Getuid()) //nolint:gosec // G115: a uid
	holdShare(t, b, 10)
	send := func(dev string, ms int64, waiting int) *wire.Conn {
		w := dial(t, b.sock)
		c := call("look", dev, `{}`, nil)
		c.DeadlineMS = ms
		must(t, w.Send(c))
		untilTrue(t, dev+" waits", func() bool { return b.srv.Waiting(uid) == waiting })
		return w
	}
	w1 := send("w1", 0, 1)
	send("w2", 0, 2)
	w3 := send("w3", 1500, 3)
	release <- struct{}{}
	if _, ok := firstFrame(t, w1).(wire.Accepted); !ok {
		t.Fatal("the first in line was not accepted")
	}
	e := exitFrame(t, w3)
	close(release)
	if e.Error == nil || !strings.Contains(e.Error.Message, "already has 10 ") {
		t.Fatalf("the third in line was not refused with its share of 10: %+v", e.Error)
	}
}

// A caller that hangs up while it waits is never run: when it reaches the head its slot goes to the next in line.
func TestADeadWaiterIsNeverRun(t *testing.T) {
	release := make(chan struct{})
	var ghostRan atomic.Bool
	b := newBoxWith(t, time.Second, map[string]service.Handler{"look": heldUntil(release, &ghostRan)})
	uid := uint32(os.Getuid()) //nolint:gosec // G115: a uid
	holdShare(t, b, service.MaxPerUID)
	ghost := dial(t, b.sock)
	must(t, ghost.Send(call("look", "ghost", `{}`, nil)))
	untilTrue(t, "the ghost waits", func() bool { return b.srv.Waiting(uid) == 1 })
	_ = ghost.Close()
	live := dial(t, b.sock)
	must(t, live.Send(call("look", "live", `{}`, nil)))
	untilTrue(t, "the live call waits", func() bool { return b.srv.Waiting(uid) == 2 })
	release <- struct{}{}
	if _, ok := firstFrame(t, live).(wire.Accepted); !ok {
		t.Fatal("the live call behind the ghost was not accepted")
	}
	close(release)
	if ghostRan.Load() {
		t.Fatal("the hung-up waiter's handler ran")
	}
}

// F2: an `up` whose own start grows the share takes at once, ahead of a look that cannot fit, and the look then fits too.
func TestAnUpThatGrowsTheShareSkipsTheLine(t *testing.T) {
	release := make(chan struct{})
	defer close(release)
	b := newBoxPark(t, time.Second, map[string]service.Handler{"look": heldUntil(release, nil), "up": heldUntil(release, nil)},
		nil, nil, nil, func(cfg *service.Config, _ string) { cfg.Sessions = devicesUp(4) }) // share 8
	uid := uint32(os.Getuid()) //nolint:gosec // G115: a uid
	holdShare(t, b, 8)
	l := call("look", "L", `{}`, nil)
	l.DeadlineMS = 3000
	wl := dial(t, b.sock)
	must(t, wl.Send(l))
	untilTrue(t, "the look waits", func() bool { return b.srv.Waiting(uid) == 1 })
	u := call("up", "U", `{}`, nil)
	u.DeadlineMS = 1000
	wu := dial(t, b.sock)
	must(t, wu.Send(u))
	if f, ok := firstFrame(t, wu).(wire.Accepted); !ok {
		t.Fatalf("an up that grows the share was refused behind a waiting look: %+v", f)
	}
	if f, ok := firstFrame(t, wl).(wire.Accepted); !ok {
		t.Fatalf("the look did not take the room the up made: %+v", f)
	}
}

// F4: a call refused for what it is (arguments its verb does not take) is refused at once, not after a wait in line.
func TestAMalformedCallDoesNotWaitInLine(t *testing.T) {
	release := make(chan struct{})
	defer close(release)
	b := newBoxWith(t, time.Second, map[string]service.Handler{"look": heldUntil(release, nil)})
	holdShare(t, b, service.MaxPerUID)
	began := time.Now()
	r := roundTrip(t, b.sock, call("look", "dx", `{"no_such_flag": true}`, nil))
	if r.exit == nil || r.exit.Error == nil || r.exit.Error.Code != wire.CodeUsage {
		t.Fatalf("arguments the verb does not take were not a usage error: %+v", r.exit)
	}
	if took := time.Since(began); took > 2*time.Second {
		t.Fatalf("a malformed call waited %v in line before its refusal", took)
	}
}

package main

import (
	"context"
	"os"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/service"
)

type devicesUp int

func (devicesUp) TimeScale(context.Context, string) (model.TimeScale, error) { return 1, nil }
func (n devicesUp) LiveDevices(context.Context) (int, error)                 { return int(n), nil }
func (devicesUp) Current(context.Context, string) (string, bool)             { return "", false }
func (devicesUp) PlainDevice(context.Context) (string, error)                { return "", nil }

// An account holds two calls for each device it has up, at least 8 and at most 64. It stopped at 24, 12 devices' worth, when a box
// admitted 12: with 20 up every device had one call and a little, and the rest of the account's calls waited or were refused.
func TestTheCallShareGrowsWithTheDevicesUp(t *testing.T) {
	for up, want := range map[int]int{0: 8, 2: 8, 6: 12, 12: 24, 13: 26, 20: 40, 32: 64, 40: 64} {
		t.Run(strconv.Itoa(up), func(t *testing.T) {
			release := make(chan struct{})
			defer close(release)
			b := newBoxPark(t, time.Second, map[string]service.Handler{
				"look": func(ctx context.Context, _ *service.Request) (service.Reply, error) {
					select {
					case <-release:
					case <-ctx.Done():
					}
					return service.Reply{}, nil
				},
			}, nil, nil, nil, func(cfg *service.Config, _ string) { cfg.Sessions = devicesUp(up) })
			for i := range want {
				w := dial(t, b.sock)
				must(t, w.Send(call("look", "d"+strconv.Itoa(i), `{}`, nil)))
				frame, fds, err := w.Recv()
				must(t, err)
				for _, fd := range fds {
					_ = fd.Close()
				}
				if _, ok := frame.(wire.Accepted); !ok {
					t.Fatalf("call %d of %d was not accepted: %+v", i+1, want, frame)
				}
			}
			over := call("look", "dx", `{}`, nil)
			over.DeadlineMS = 200 // it waits that long for one of the calls to end, then is refused
			r := roundTrip(t, b.sock, over)
			if r.exit == nil || r.exit.Error == nil || r.exit.Error.Code != wire.CodeBusy {
				t.Fatalf("call %d was not refused: %+v", want+1, r)
			}
			for _, said := range []string{"already has " + strconv.Itoa(want) + " Frostline calls open", "for one to end"} {
				if !strings.Contains(r.exit.Error.Message, said) {
					t.Errorf("%q does not say %q", r.exit.Error.Message, said)
				}
			}
		})
	}
}

// An `up` in flight counts as a device: sixteen at once from no device up are all accepted (half were refused, 12-04),
// 64 are the ceiling, and once they end the account is back at 8.
func TestUpsInFlightCountTowardTheCallShare(t *testing.T) {
	ups, looks := make(chan struct{}), make(chan struct{})
	defer close(looks)
	held := func(release <-chan struct{}) service.Handler {
		return func(ctx context.Context, _ *service.Request) (service.Reply, error) {
			select {
			case <-release:
			case <-ctx.Done():
			}
			return service.Reply{}, nil
		}
	}
	b := newBoxPark(t, time.Second, map[string]service.Handler{"up": held(ups), "look": held(looks)}, nil, nil, nil,
		func(cfg *service.Config, _ string) { cfg.Sessions = devicesUp(0) })
	accepted := func(verb, device string, waitMS int64) bool {
		w := dial(t, b.sock)
		c := call(verb, device, `{}`, nil)
		c.DeadlineMS = waitMS // 0: none; a call over the share waits this long before it is refused
		must(t, w.Send(c))
		frame, fds, err := w.Recv()
		must(t, err)
		for _, fd := range fds {
			_ = fd.Close()
		}
		_, ok := frame.(wire.Accepted)
		return ok
	}
	for i := range service.MaxCallShare {
		if !accepted("up", "d"+strconv.Itoa(i), 0) {
			t.Fatalf("up %d was not accepted", i+1)
		}
	}
	if accepted("up", "dx", 200) {
		t.Fatal("a call past the ceiling was accepted")
	}
	close(ups)
	uid := uint32(os.Getuid()) //nolint:gosec // G115: a uid
	for deadline := time.Now().Add(5 * time.Second); b.srv.Slots(uid) > 0 && time.Now().Before(deadline); {
		time.Sleep(time.Millisecond)
	}
	for i := range service.MaxPerUID {
		if !accepted("look", "l"+strconv.Itoa(i), 0) {
			t.Fatalf("look %d was not accepted", i+1)
		}
	}
	if accepted("look", "lx", 200) {
		t.Fatal("the ended ups still count")
	}
}

// A call over its account's share waits in line instead of failing (founder 12-04): when one of the account's calls ends, the
// first in line is accepted, and the next waits on.
func TestACallOverItsShareWaitsInLine(t *testing.T) {
	release := make(chan struct{})
	b := newBoxPark(t, time.Second, map[string]service.Handler{
		"look": func(ctx context.Context, _ *service.Request) (service.Reply, error) {
			select {
			case <-release:
			case <-ctx.Done():
			}
			return service.Reply{}, nil
		},
	}, nil, nil, nil, func(cfg *service.Config, _ string) { cfg.Sessions = devicesUp(0) })
	uid := uint32(os.Getuid()) //nolint:gosec // G115: a uid
	waitFor := func(what string, done func() bool) {
		t.Helper()
		for deadline := time.Now().Add(5 * time.Second); !done(); time.Sleep(time.Millisecond) {
			if time.Now().After(deadline) {
				t.Fatalf("timed out waiting until %s", what)
			}
		}
	}
	send := func(device string) *wire.Conn {
		w := dial(t, b.sock)
		must(t, w.Send(call("look", device, `{}`, nil)))
		return w
	}
	first := func(w *wire.Conn) wire.Frame {
		frame, fds, err := w.Recv()
		must(t, err)
		for _, fd := range fds {
			_ = fd.Close()
		}
		return frame
	}
	for i := range service.MaxPerUID {
		if frame := first(send("d" + strconv.Itoa(i))); frame == nil {
			t.Fatal("no frame")
		} else if _, ok := frame.(wire.Accepted); !ok {
			t.Fatalf("call %d was not accepted: %+v", i+1, frame)
		}
	}
	a := send("wa")
	waitFor("the first waits", func() bool { return b.srv.Waiting(uid) == 1 })
	z := send("wz")
	waitFor("the second waits", func() bool { return b.srv.Waiting(uid) == 2 })
	release <- struct{}{} // one call ends: the first in line is accepted, the second waits on
	if frame, ok := first(a).(wire.Accepted); !ok {
		t.Fatalf("the first in line was not accepted: %+v", frame)
	}
	if got := b.srv.Waiting(uid); got != 1 {
		t.Fatalf("%d wait, want the second still in line", got)
	}
	release <- struct{}{}
	if frame, ok := first(z).(wire.Accepted); !ok {
		t.Fatalf("the second in line was not accepted: %+v", frame)
	}
	close(release)
}

// A call reads its account's share as the server holds calls to it (what `device list` reports as limits): every device up
// counts, even below MaxPerUID held, and so does an `up` in flight; used is the calls held, this one among them.
func TestACallReadsItsAccountsCallShare(t *testing.T) {
	release, seen := make(chan struct{}), make(chan service.Limit, 1)
	defer close(release)
	held := func(ctx context.Context, _ *service.Request) (service.Reply, error) {
		select {
		case <-release:
		case <-ctx.Done():
		}
		return service.Reply{}, nil
	}
	b := newBoxPark(t, time.Second, map[string]service.Handler{"up": held, "look": held,
		"status": func(_ context.Context, c *service.Request) (service.Reply, error) {
			share, _ := c.CallShare()
			seen <- share
			return service.Reply{}, nil
		}}, nil, nil, nil, func(cfg *service.Config, _ string) { cfg.Sessions = devicesUp(6) })
	for i, verb := range []string{"look", "look", "look", "up"} {
		w := dial(t, b.sock)
		must(t, w.Send(call(verb, "d"+strconv.Itoa(i), `{}`, nil)))
		frame, fds, err := w.Recv()
		must(t, err)
		for _, fd := range fds {
			_ = fd.Close()
		}
		if _, ok := frame.(wire.Accepted); !ok {
			t.Fatalf("%s %d was not accepted: %+v", verb, i, frame)
		}
	}
	roundTrip(t, b.sock, call("status", "dx", `{}`, nil))
	if got, want := <-seen, (service.Limit{Name: "calls", Scope: "account", Value: service.CallShare(7), Used: 5}); got != want {
		t.Fatalf("share = %+v, want %+v", got, want)
	}
}

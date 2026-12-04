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

// An account holds two calls for each device it has up, at least 8 and at most 24.
func TestTheCallShareGrowsWithTheDevicesUp(t *testing.T) {
	for up, want := range map[int]int{0: 8, 2: 8, 6: 12, 12: 24, 40: 24} {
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
			r := roundTrip(t, b.sock, call("look", "dx", `{}`, nil))
			if r.exit == nil || r.exit.Error == nil || r.exit.Error.Code != wire.CodeBusy {
				t.Fatalf("call %d was not refused: %+v", want+1, r)
			}
			if said := "already has " + strconv.Itoa(want) + " Frostline calls open"; !strings.Contains(r.exit.Error.Message, said) {
				t.Errorf("%q does not say %q", r.exit.Error.Message, said)
			}
		})
	}
}

// An `up` in flight counts as a device: sixteen at once from no device up are all accepted (half were refused, 12-04),
// 24 are the ceiling, and once they end the account is back at 8.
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
	accepted := func(verb, device string) bool {
		w := dial(t, b.sock)
		must(t, w.Send(call(verb, device, `{}`, nil)))
		frame, fds, err := w.Recv()
		must(t, err)
		for _, fd := range fds {
			_ = fd.Close()
		}
		_, ok := frame.(wire.Accepted)
		return ok
	}
	for i := range service.MaxCallShare {
		if !accepted("up", "d"+strconv.Itoa(i)) {
			t.Fatalf("up %d was not accepted", i+1)
		}
	}
	if accepted("up", "dx") {
		t.Fatal("a call past the ceiling was accepted")
	}
	close(ups)
	uid := uint32(os.Getuid()) //nolint:gosec // G115: a uid
	for deadline := time.Now().Add(5 * time.Second); b.srv.Slots(uid) > 0 && time.Now().Before(deadline); {
		time.Sleep(time.Millisecond)
	}
	for i := range service.MaxPerUID {
		if !accepted("look", "l"+strconv.Itoa(i)) {
			t.Fatalf("look %d was not accepted", i+1)
		}
	}
	if accepted("look", "lx") {
		t.Fatal("the ended ups still count")
	}
}

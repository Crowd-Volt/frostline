package main

import (
	"context"
	"testing"
	"time"

	"frostline/service"
)

// A call can ask the core whether an `up` for its device is being answered. `up APP &` and then `wait --for ready` is one step of a script, and the
// wait may reach the core first: it runs then, and the `up` beside it, for as long as the app takes to be staged.
func TestACallHearsOfAnUpForItsDevice(t *testing.T) {
	release, up, answers := make(chan struct{}), make(chan struct{}), make(chan bool, 1)
	b := newBoxWith(t, time.Second, map[string]service.Handler{
		"up": func(ctx context.Context, r *service.Request) (service.Reply, error) {
			close(up)
			return heldUntil(release, nil)(ctx, r)
		},
		"device list": func(_ context.Context, r *service.Request) (service.Reply, error) {
			answers <- r.UpUnderWay(r.Device)
			return service.Reply{}, nil
		},
	})
	asked := func(device string) bool {
		roundTrip(t, b.sock, call("device list", device, `{}`, nil))
		return <-answers
	}
	first := dial(t, b.sock)
	must(t, first.Send(call("up", "d1", `{"target":"Hello"}`, nil)))
	<-up
	if !asked("d1") || asked("d2") {
		t.Error("the `up` for d1 is under way, and none for d2")
	}
	close(release)
	exitFrame(t, first)
	untilTrue(t, "the `up` has answered", func() bool { return !asked("d1") })
}

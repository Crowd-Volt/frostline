package main

import (
	"context"
	"sync"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/service"
)

// A late-gated read handler runs on the read gate's deferral (an unowned device): it applies the gate itself.
func TestTheStatusLateHandlerRunsOnTheReadDeferral(t *testing.T) {
	t.Parallel()
	var mu sync.Mutex
	var got *service.Request
	b := newBoxLate(t, time.Second, nil, map[string]service.Handler{
		"status": func(_ context.Context, c *service.Request) (service.Reply, error) {
			mu.Lock()
			got = c
			mu.Unlock()
			return service.Reply{Code: 0, Started: true}, nil
		},
	})
	r := roundTrip(t, b.sock, call("status", "free1", `{}`, nil))
	mu.Lock()
	defer mu.Unlock()
	if got == nil || r.exit == nil || r.exit.Code != 0 {
		t.Fatalf("handler call %+v, reply %+v", got, r)
	}
}

// The effect-time recheck applies the same late-read rule as dispatch: a registered late handler that commits on the
// read gate's deferral is still authorized at commit (REVIEW-1573-r1 N1).
func TestALateReadHandlerCommitsOnTheDeferral(t *testing.T) {
	t.Parallel()
	var mu sync.Mutex
	var commitErr error
	committed := false
	b := newBoxLate(t, time.Second, nil, map[string]service.Handler{
		"status": func(_ context.Context, c *service.Request) (service.Reply, error) {
			err := c.Commit()
			mu.Lock()
			commitErr, committed = err, true
			mu.Unlock()
			if err != nil {
				return service.Reply{Code: 2, Err: &wire.Error{Code: wire.CodeDenied, Message: err.Error(), Effect: wire.EffectNone}}, nil //nolint:nilerr // the failure is the reply
			}
			return service.Reply{Code: 0, Started: true}, nil
		},
	})
	r := roundTrip(t, b.sock, call("status", "free1", `{}`, nil))
	mu.Lock()
	defer mu.Unlock()
	if !committed || commitErr != nil || r.exit == nil || r.exit.Code != 0 {
		t.Fatalf("committed %v err %v reply %+v", committed, commitErr, r)
	}
}


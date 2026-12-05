package service

import (
	"context"
	"fmt"
	"time"

	"frostline/api/wire"
	"frostline/domain/model"
)

// Sessions is the live state the server reads for a wait's deadline.
type Sessions interface {
	// TimeScale is how many times slower than the host's the clock of device's session runs (the solo session's for "").
	TimeScale(ctx context.Context, device string) (model.TimeScale, error)
	// LiveDevices is how many devices of the account are up (the runtime's own background devices are not counted).
	LiveDevices(ctx context.Context) (int, error)
	// Current is the run device runs now (its record's session id) and whether that run is live: what holds a started device's
	// claim (session.Store.WithCurrent).
	Current(ctx context.Context, device string) (run string, live bool)
}

// scopeReadLimit bounds the host reads of one scope decision.
const scopeReadLimit = 5 * time.Second

// CallShare is how many calls an account with devicesUp devices may hold at once (root is exempt): two for each device,
// at least MaxPerUID and at most MaxCallShare. A device an `up` in flight is starting counts as one (takeCall).
func CallShare(devicesUp int) int { return min(max(MaxPerUID, 2*devicesUp), MaxCallShare) }

// callShareRefusal is the refusal of a call over the account's share (limit calls held), or over its store or diagnostic lane,
// after it waited (0: it did not): which limit, how long it waited, how to go on, and how the share grows.
func callShareRefusal(limit int, store, diag bool, waited time.Duration) *Failure {
	waitedMS, after := int(waited.Milliseconds()), ""
	if waited > 0 {
		after = fmt.Sprintf("; waited %s for one to end", waited.Round(100*time.Millisecond))
	}
	switch {
	case store:
		return limitRefusal("connections", fmt.Sprintf("this account already has %d Frostline store calls open%s; retry when one ends", limit, after),
			Limit{Name: "store-calls", Scope: "account", Value: limit, Used: limit, WaitedMS: waitedMS}, "retry when one of your calls ends", "")
	case diag:
		return limitRefusal("connections", fmt.Sprintf("this account already has %d Frostline doctor and ps calls open%s; retry when one ends", limit, after),
			Limit{Name: "diagnostic-calls", Scope: "account", Value: limit, Used: limit, WaitedMS: waitedMS}, "retry when one of your calls ends", "")
	}
	raise := fmt.Sprintf("each device you have up adds 2 calls, from %d up to %d", MaxPerUID, MaxCallShare)
	if limit >= MaxCallShare {
		raise = fmt.Sprintf("none: %d is the most one account holds", MaxCallShare)
	}
	return limitRefusal("connections",
		fmt.Sprintf("this account already has %d Frostline calls open (2 for each device up, %d to %d)%s; retry when one ends", limit, MaxPerUID, MaxCallShare, after),
		Limit{Name: "calls", Scope: "account", Value: limit, Used: limit, WaitedMS: waitedMS},
		"retry when one of your calls ends, or send fewer at once (d.all runs 4 member calls at a time)", raise)
}

// devicesUp is how many devices count toward the account's share now. They are counted only when the account already holds
// MaxPerUID calls; before that, and when the count cannot be read, none are.
func (s *Server) devicesUp(uid uint32) int {
	if s.heldCalls(uid) < MaxPerUID {
		return 0
	}
	up, _ := s.liveDevices(context.Background(), uid)
	return up
}

// liveDevices is how many devices of the account are up, read within ctx and scopeReadLimit; false when it could not be read.
func (s *Server) liveDevices(parent context.Context, uid uint32) (int, bool) {
	if s.cfg.Sessions == nil {
		return 0, false
	}
	ctx, cancel := context.WithTimeout(parent, scopeReadLimit)
	defer cancel()
	up, err := s.cfg.Sessions.LiveDevices(ctx)
	if err != nil {
		if parent.Err() == nil {
			s.cfg.Log.Warn("count the live devices", "uid", uid, "err", err)
		}
		return 0, false
	}
	return up, true
}

// timeScale is device's time scale, and 1 when no session record says one: the wait is then not scaled.
func (s *Server) timeScale(device string) model.TimeScale {
	if s.cfg.Sessions == nil {
		return 1
	}
	ctx, cancel := context.WithTimeout(context.Background(), scopeReadLimit)
	defer cancel()
	scale, err := s.cfg.Sessions.TimeScale(ctx, device)
	if err != nil {
		s.cfg.Log.Warn("time scale not read; the wait is not scaled", "device", device, "why", err)
		return 1
	}
	return max(scale, 1)
}

// route decides, for a verb whose manifest says go, which implementation serves one call (Native.Route); it sets verb.Impl to the
// route's answer. An error refuses the call as a usage error.
func (s *Server) route(verb *Verb, w *wire.Call, args Args) *Failure {
	native, _ := s.cfg.Natives.Lookup(verb.Name)
	if native.Route == nil || verb.Impl != ImplGo {
		return nil
	}
	impl, err := native.Route(args, w.Env)
	if err != nil {
		return usage(err.Error())
	}
	verb.Impl = impl
	return nil
}

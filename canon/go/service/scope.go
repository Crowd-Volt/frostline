package service

import (
	"context"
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
}

// scopeReadLimit bounds the host reads of one scope decision.
const scopeReadLimit = 5 * time.Second

// CallShare is how many calls an account with devicesUp devices may hold at once (root is exempt): two for each device,
// at least MaxPerUID and at most MaxCallShare.
func CallShare(devicesUp int) int { return min(max(MaxPerUID, 2*devicesUp), MaxCallShare) }

// callShare is the account's share now. The devices are counted only when the account already holds MaxPerUID calls; a
// count that cannot be read leaves that.
func (s *Server) callShare(uid uint32) int {
	if s.cfg.Sessions == nil || s.heldCalls(uid) < MaxPerUID {
		return MaxPerUID
	}
	ctx, cancel := context.WithTimeout(context.Background(), scopeReadLimit)
	defer cancel()
	up, err := s.cfg.Sessions.LiveDevices(ctx)
	if err != nil {
		s.cfg.Log.Warn("count the live devices", "uid", uid, "err", err)
		return MaxPerUID
	}
	return CallShare(up)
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

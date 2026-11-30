package service

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/service/authz"
)

// Sessions is the live state the scope stage reads. Only Go verbs are scoped: the Python CLI resolves and rechecks for
// the calls it serves.
type Sessions interface {
	// OwnLive lists, sorted, the devices account owns that have a live session (frostline_core.own_live_devices).
	OwnLive(ctx context.Context, account string) ([]string, error)
	// RunOwned reports whether device has a session whose run account owns.
	RunOwned(ctx context.Context, device, account string) (bool, error)
	// Started reports whether the host has any session record for device.
	Started(ctx context.Context, device string) (bool, error)
	// TimeScale is how many times slower than the host's the clock of device's session runs (the solo session's for "").
	TimeScale(ctx context.Context, device string) (model.TimeScale, error)
}

// scopeReadLimit bounds the host reads of one scope decision.
const scopeReadLimit = 5 * time.Second

// actsOnLiveDevice reports a registered verb frostline_core.ACTS_ON_LIVE_DEVICE names.
func (s *Server) actsOnLiveDevice(verb string) bool {
	native, ok := s.cfg.Natives.Lookup(verb)
	return ok && native.OnLiveDevice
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

// defaultScope is the device a Go verb's call means when it names none, with exactly frostline_core._sessionless_device's
// rule (a verb that is OwnDevice, `up`, means the caller's default device with no look at what they have up, as stock did).
// "" leaves the call as it came: it is not such a call, or the host records could not be read for a call Python serves (the
// call then keeps its deferral, so nothing is allowed on a guess). A refusal ends the call: two or more
// devices are up, or the records could not be read for a read, which never falls back to the default device.
//
// A Code Mode or MCP call that names no device is not resolved: Decide refuses it, as before. A call that means every device
// of the caller (Native.EveryDevice) is not resolved either: however many are up, it does not guess one.
func (s *Server) defaultScope(ctx context.Context, caller authz.Caller, verb *Verb, w *wire.Call, args Args) (device string, refusal *wire.Error) {
	native, ok := s.cfg.Natives.Lookup(verb.Name)
	if !ok || verb.Impl != ImplGo || (!native.OnLiveDevice && !native.OwnDevice) || !caller.Team || caller.Account == "" || w.Device != "" ||
		w.RunOwnerOnly || everyDevice(&native, args) {
		return "", nil
	}
	if !native.OnLiveDevice { // the launch verbs: the caller's own default device, whatever they have up
		return authz.DefaultDevice(caller.Account, s.cfg.Facts), nil
	}
	if s.cfg.Sessions == nil {
		return "", nil
	}
	live, err := s.cfg.Sessions.OwnLive(ctx, caller.Account)
	switch {
	case err != nil:
		s.cfg.Log.Warn("default device not resolved", "verb", verb.Name, "account", caller.Account, "why", err)
		if isRead(verb.Name) {
			return "", unreadDevices(verb.Name)
		}
		return "", nil
	case len(live) >= 2:
		return "", severalDevices(verb.Name, live)
	case len(live) == 1:
		return live[0], nil
	}
	return authz.DefaultDevice(caller.Account, s.cfg.Facts), nil
}

// nothingRunning answers a member's call on their default device when nothing was ever started there, for a verb that says what
// it answers (Native.NothingRunning): the device has no owner yet, so the call has no grant. A verb that says so
// (NothingRunningNamed) is answered for a device the call names as well. ok is false for every other call, which keeps its
// refusal.
func (s *Server) nothingRunning(ctx context.Context, caller authz.Caller, verb *Verb, w *wire.Call, args Args, deferred authz.LegacyOnly) (
	printed []byte, out Reply, ok bool) {
	native, registered := s.cfg.Natives.Lookup(verb.Name)
	if !registered || native.NothingRunning == nil || !deferred.Valid() || s.cfg.Sessions == nil || caller.Account == "" || w.RunOwnerOnly {
		return nil, Reply{}, false
	}
	if string(w.Device) != authz.DefaultDevice(caller.Account, s.cfg.Facts) && (!native.NothingRunningNamed || w.Device == "") {
		return nil, Reply{}, false
	}
	if native.StartScoped && !authz.MayStartDevice(caller, string(w.Device), s.cfg.Facts) {
		return nil, Reply{}, false
	}
	ctx, cancel := context.WithTimeout(ctx, scopeReadLimit)
	defer cancel()
	if started, err := s.cfg.Sessions.Started(ctx, string(w.Device)); err != nil || started {
		return nil, Reply{}, false
	}
	var stdout bytes.Buffer
	out = native.NothingRunning(&Request{Verb: w.Verb, Device: w.Device, RequestID: model.RequestID(w.ID), Reply: w.Reply, Output: w.Output, Stdout: &stdout, Args: args})
	return stdout.Bytes(), out, true
}

// permit runs the permission, scope and route stages of an admitted call. It sets w.Device when the scope stage resolved
// it, and verb.Impl to the route's answer.
//
// A routed verb keeps the resolved device only when the Go handler then serves the call. In every other case the call
// goes on exactly as it came: the Python CLI resolves a call that named no device itself (a listed fallback of
// ruling 11-28 (b), removed with the Python verb by 12-12).
func (s *Server) permit(caller authz.Caller, verb *Verb, w *wire.Call, args Args) (authz.Allowed, authz.LegacyOnly, *authz.Denial, *wire.Error) {
	ctx, cancel := context.WithTimeout(context.Background(), scopeReadLimit)
	defer cancel()
	device, refusal := s.defaultScope(ctx, caller, verb, w, args)
	if refusal != nil {
		return authz.Allowed{}, authz.LegacyOnly{}, nil, refusal
	}
	if device != "" {
		declared, named := verb.Impl, *w
		named.Device = wire.DeviceID(device)
		grant, deferred, denial, refusal := s.routed(ctx, caller, verb, &named, args)
		if native, _ := s.cfg.Natives.Lookup(verb.Name); native.Route == nil || denial == nil && refusal == nil && verb.Impl == ImplGo {
			w.Device = named.Device
			s.cfg.Log.Info("default device resolved", "verb", verb.Name, "device", device, "account", caller.Account)
			return grant, deferred, denial, refusal
		}
		verb.Impl = declared
	}
	return s.routed(ctx, caller, verb, w, args)
}

// routed decides one call and, for a routed verb, which implementation serves it.
func (s *Server) routed(ctx context.Context, caller authz.Caller, verb *Verb, w *wire.Call, args Args) (grant authz.Allowed,
	deferred authz.LegacyOnly, denial *authz.Denial, refusal *wire.Error) {
	switch v := s.decide(ctx, caller, verb, w, args).(type) {
	case authz.Denied:
		return grant, deferred, v.Denial, nil
	case authz.LegacyOnly:
		deferred = v
	case authz.Allowed:
		grant = v
	}
	if native, _ := s.cfg.Natives.Lookup(verb.Name); native.Route != nil && verb.Impl == ImplGo {
		impl, err := native.Route(args, grant.Valid(), w.Env)
		if err != nil {
			return grant, deferred, nil, usage(err.Error())
		}
		verb.Impl = impl
	}
	return grant, deferred, nil, nil
}

// everyDevice reports a call its verb says means every device of the caller.
func everyDevice(native *Native, args Args) bool {
	return native.EveryDevice != nil && native.EveryDevice(args)
}

// severalDevices is the Python CLI's refusal for a call that names no device while two or more are up.
func severalDevices(verb string, live []string) *wire.Error {
	message := fmt.Sprintf("you have %d devices up (%s) and this call names none: no call lands on a device by guessing",
		len(live), strings.Join(live, ", "))
	data, _ := json.Marshal(map[string]any{"ok": false, "cmd": verb, "error": "usage", "devices": live, "message": message,
		"next": fmt.Sprintf("frostline --device %s %s   (or export FROSTLINE_DEVICE=NAME once for this shell)", live[0], verb)})
	failed := usage(message)
	failed.Data = data
	return failed
}

// unreadDevices refuses a read that names no device when the member's devices could not be read: the default device is
// never a guess for a read, so the member names the device.
func unreadDevices(verb string) *wire.Error {
	message := fmt.Sprintf("could not read which devices you have up, so this %s names no device by guessing: name the device", verb)
	data, _ := json.Marshal(map[string]any{"ok": false, "cmd": verb, "error": "usage", "message": message,
		"next": fmt.Sprintf("frostline --device NAME %s   (or export FROSTLINE_DEVICE=NAME once for this shell)", verb)})
	failed := usage(message)
	failed.Data = data
	return failed
}

// decide is the permission and scope stages' verdict, at admission and again in the commit check: authz.Decide, and for
// the Code Mode or MCP call of a Go verb that acts on a live device (not a late-gated read, whose handler rechecks the
// run itself; not an internal verb) the live recheck that gives a member the same positive grant on their own device that a
// plain call gets (authz.RunRecheck).
func (s *Server) decide(ctx context.Context, caller authz.Caller, verb *Verb, w *wire.Call, args Args) authz.Verdict {
	request := &authz.Request{Verb: verb.Name, Sub: args.Sub(), Device: string(w.Device), Force: args.Force(),
		Flags: args.Flags(), Read: isRead(verb.Name), RunOwnerOnly: w.RunOwnerOnly}
	if native, ok := s.cfg.Natives.Lookup(verb.Name); ok && w.Device == "" {
		request.EveryDevice = everyDevice(&native, args)
	}
	verdict := authz.Decide(caller, request, s.cfg.Facts)
	if _, deferred := verdict.(authz.LegacyOnly); !deferred || s.cfg.Sessions == nil || verb.Impl != ImplGo ||
		!w.RunOwnerOnly || !s.actsOnLiveDevice(verb.Name) || authz.LateReadGate(verb.Name) || caller.Account == "" ||
		w.Device == "" {
		return verdict
	}
	owned, err := s.cfg.Sessions.RunOwned(ctx, string(w.Device), caller.Account)
	if err != nil || !owned {
		if err != nil {
			s.cfg.Log.Warn("run owner not read", "verb", verb.Name, "device", string(w.Device), "why", err)
		}
		return verdict
	}
	return authz.RunRecheck(caller, request, s.cfg.Facts)
}

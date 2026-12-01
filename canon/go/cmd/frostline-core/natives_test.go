package main

import (
	"frostline/domain/principal"
	"slices"
	"testing"

	"frostline/adapters/hostfacts"
	"frostline/adapters/workspace"
	"frostline/api/wire"
	"frostline/service"
	"frostline/service/authz"
)

// handlersOf are the handlers of natives by verb name, for the tests that call one directly.
func handlersOf(natives []service.Native) map[string]service.Handler {
	out := make(map[string]service.Handler, len(natives))
	for _, native := range natives {
		out[native.Name] = native.Handle
	}
	return out
}

// observationHandlers are the observation reads before their read gate, without logs (which has its own late handler).
func observationHandlers(state string, bridge *legacyBridge, uid uint32) map[string]service.Handler {
	handlers := handlersOf(observations(bridge, hostfacts.Host{}, "", state, uid).Verbs)
	delete(handlers, "logs")
	return handlers
}

// screenReads are the late reads the read stage refuses before their handler (the Natives of observe and record declare them).
var screenReads = []string{"look", "screenshot", "ui-tree", "wait-for", "wait-stable", "find", "expect", "audio", "record"}

// liveDeviceVerbs are frostline_core.ACTS_ON_LIVE_DEVICE's Go verbs (the scope stage's).
var liveDeviceVerbs = []string{"tap", "swipe", "key", "back", "type", "look", "screenshot", "ui-tree", "logs"}

// registered turns handler maps into a registry for a test server. A verb declares what authz says of it: a late-gated read is
// registered as one, a read is read-only, anything else converges and takes a positive grant. A test that cares about a
// declaration builds its own Native.
func registered(tb testing.TB, handlers ...map[string]service.Handler) *service.Natives {
	tb.Helper()
	var verbs []service.Native
	for _, set := range handlers {
		for name, handle := range set {
			native := service.Native{Name: name, Handle: handle, Repeat: service.Converges, Gate: service.GrantRequired,
				OnLiveDevice: slices.Contains(liveDeviceVerbs, name)}
			if authz.IsRead(name) {
				native.Repeat = service.ReadOnly
			}
			if authz.LateReadGate(name) {
				native.Gate, native.Read = service.LateRead, service.ReadOwn
				if slices.Contains(screenReads, name) {
					native.Read, native.Usage = service.ReadRefused, service.NoUsage
				}
			}
			verbs = append(verbs, native)
		}
	}
	natives, err := service.NewNatives(verbs...)
	if err != nil {
		tb.Fatal(err)
	}
	return natives
}

// asCaller is who a call is made as, for the tests that call a handler's inner function directly.
func asCaller(p principal.Principal, origin wire.Origin) *service.Caller {
	return &service.Caller{Principal: p, Origin: origin}
}

// privateRoot is the core's private root under a state directory, for the tests that look inside it.
func privateRoot(state string) (string, error) { return (&workspace.Space{State: state}).Root() }

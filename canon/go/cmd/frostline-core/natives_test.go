package main

import (
	"frostline/domain/principal"
	"testing"

	"frostline/adapters/workspace"
	"frostline/api/wire"
	"frostline/service"
	"frostline/service/authz"
	lifecycleverbs "frostline/service/verbs/lifecycle"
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
	handlers := handlersOf(observations(bridge, "", state, uid, &lifecycleverbs.Deps{Reads: &lifecycleverbs.Reads{}}).Verbs)
	delete(handlers, "logs")
	return handlers
}

// The core gives the lifecycle verbs what only the observation of a device knows. Without one of these a verb says less and no error:
// `status` calls a phone ready whose display stands, or whose app has ended.
func TestTheLifecycleVerbsAreGivenWhatIsSeenOfADevice(t *testing.T) {
	deps := &lifecycleverbs.Deps{Reads: &lifecycleverbs.Reads{}}
	observations(&legacyBridge{}, "", t.TempDir(), 0, deps)
	for name, missing := range map[string]bool{
		"Capture": deps.Reads.Capture == nil, "Locked": deps.Reads.Locked == nil,
		"AppEnded": deps.Reads.AppEnded == nil, "DisplayHeld": deps.Reads.DisplayHeld == nil,
	} {
		if missing {
			t.Errorf("%s is not given", name)
		}
	}
}

// registered turns handler maps into a registry for a test server. A verb declares what authz says of it: a read is read-only,
// anything else converges. A test that cares about a declaration builds its own Native.
func registered(tb testing.TB, handlers ...map[string]service.Handler) *service.Natives {
	tb.Helper()
	var verbs []service.Native
	for _, set := range handlers {
		for name, handle := range set {
			native := service.Native{Name: name, Handle: handle, Repeat: service.Converges}
			if authz.IsRead(name) {
				native.Repeat = service.ReadOnly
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

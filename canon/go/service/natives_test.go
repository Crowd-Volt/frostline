package service

import (
	"context"
	"testing"
)

// liveNatives registers the verbs the scope stage acts on, each with a handler that does nothing: the scope tests ask what the
// permission and scope stages decide, never what a handler answers. tapRoute is the tap's route (nil: no route).
func liveNatives(tb testing.TB, tapRoute Route) *Natives {
	tb.Helper()
	idle := func(context.Context, *Request) (Reply, error) { return Reply{}, nil }
	verbs := []Native{{Name: "tap", Handle: idle, Route: tapRoute, Repeat: Journaled, Gate: GrantRequired, OnLiveDevice: true}}
	for _, name := range []string{"swipe", "key", "back", "type"} {
		verbs = append(verbs, Native{Name: name, Handle: idle, Repeat: Journaled, Gate: GrantRequired, OnLiveDevice: true,
			NothingRunning: func(call *Request) Reply { // what the input verbs answer, as far as these tests look
				_, _ = call.Stdout.Write([]byte(`{"ok":false,"cmd":"` + string(call.Verb) + `","device":"` + string(call.Device) + `"}` + "\n"))
				return Reply{Code: 3}
			}})
	}
	for _, name := range []string{"look", "screenshot", "ui-tree", "logs"} {
		verbs = append(verbs, Native{Name: name, Handle: idle, Repeat: ReadOnly, Gate: LateRead, Read: ReadOwn, OnLiveDevice: true})
	}
	// the actions of snapshot act on the caller's own device; only the thread snapshot (no action) follows the one device they have up
	verbs = append(verbs, Native{Name: "snapshot", Handle: idle, Repeat: ReadOnly, Gate: LateRead, Read: ReadOwn, OwnDevice: true,
		LiveWhen: func(a Args) bool { return a.Sub() == "" }})
	natives, err := NewNatives(verbs...)
	if err != nil {
		tb.Fatal(err)
	}
	return natives
}

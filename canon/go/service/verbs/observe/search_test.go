package observeverbs

import (
	"context"
	"encoding/json"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/service"
)

func cutScreen(cut *observe.TreeCut, nodes ...observe.Node) ports.Screen {
	screen := screenOf(nodes...)
	screen.Cut, screen.RunMS = cut, 2000
	return screen
}

// aLongScreen is a screen that takes three looks: the first from the top, and two that go on where the one before stopped.
func aLongScreen() []ports.Screen {
	return []ports.Screen{
		cutScreen(&observe.TreeCut{Unfinished: true}, on(1, "9:41", 60, 20), on(2, "Loading", 60, 60)),
		cutScreen(&observe.TreeCut{Unfinished: true, Rest: true}, on(1, "Middle", 60, 400)),
		cutScreen(&observe.TreeCut{Rest: true}, on(1, "Save", 60, 800)),
	}
}

func seek(t *testing.T, o *fakeObserver, q service.SeekQuery) (service.Found, *service.Failure) {
	t.Helper()
	o.clock = &fakeClock{now: time.Unix(1000, 0)}
	return (&Verbs{Clock: o.clock.Clock()}).Seek(t.Context(), &service.Request{Verb: wire.VerbName("tap")}, o, q)
}

// Two looks at a still screen must show the same to whoever compares them, counts in them or wants to know that something is not there.
// Only a search for something that is there may read on where a look stopped.
func TestWhoReadsOnWhereALookStopped(t *testing.T) {
	t.Parallel()
	before := []byte(`{"kind":"tap","salt":"s","before":{"x":1}}`)
	for _, tc := range []struct {
		verb, args string
		searches   bool
	}{
		{"wait-for", `{"label":"Save","timeout":30}`, true},
		{"wait-for", `{"label":"Sav","contains":true,"timeout":30}`, true},
		{"wait-for", `{"label":"Save","gone":true,"timeout":30}`, false},
		{"wait-for", `{"label":"Save","new":true,"timeout":30}`, false},
		{"expect", `{"visible":["Save"],"timeout":30}`, true},
		{"expect", `{"gone":["Save"],"timeout":30}`, false},
		{"expect", `{"visible":["Save"],"gone":["Loading"],"timeout":30}`, false},
		{"expect", `{"visible":["Save"],"navigated":true,"timeout":30}`, false},
	} {
		o := &fakeObserver{screens: aLongScreen(), lastAction: before}
		got := serve(t, o, tc.verb, tc.args)
		if o.reads == 0 || (len(o.searched) == o.reads) != tc.searches || !tc.searches && len(o.searched) != 0 {
			t.Errorf("%s %s: %d of %d reads searched: %s", tc.verb, tc.args, len(o.searched), o.reads, got.stdout)
		}
		if tc.searches && (!got.flag("ok") || o.reads != 3 || o.searched[0] == 0 || o.searched[1] != o.searched[0] || o.searched[2] != o.searched[0]) {
			t.Errorf("%s %s: reads %v: %s", tc.verb, tc.args, o.searched, got.stdout)
		}
	}
	for _, tc := range []struct {
		q        service.SeekQuery
		searches bool
	}{
		{service.SeekQuery{Label: "Save"}, true},
		{service.SeekQuery{Label: "Save", Wait: 30}, true},
		{service.SeekQuery{Label: "Save", Indexed: true}, false},
		{service.SeekQuery{Label: "Save", Unique: true}, false},
	} {
		o := &fakeObserver{screens: aLongScreen()}
		found, failed := seek(t, o, tc.q)
		if failed != nil || (len(o.searched) == o.reads) != tc.searches || !tc.searches && (len(o.searched) != 0 || o.reads != 1) {
			t.Errorf("%+v: %d of %d reads searched, %v", tc.q, len(o.searched), o.reads, failed)
		}
		// the matches are nodes of the look that has them
		if tc.searches && (len(found.Hits) != 1 || found.Screen.Nodes[found.Hits[0]].Label != "Save" || !found.Screen.Cut.IsRest()) {
			t.Errorf("%+v: found %v in %+v", tc.q, found.Hits, found.Screen)
		}
	}
}

// What one look showed and the next one goes on from counts together; after the end of the screen the count begins again.
func TestAnExpectationIsMetInOnePassOverTheScreen(t *testing.T) {
	t.Parallel()
	long := aLongScreen()
	if got := serve(t, &fakeObserver{screens: long}, "expect", `{"visible":["9:41","Middle","Save"],"timeout":30}`); !got.flag("ok") {
		t.Errorf("the labels of three looks: %s", got.stdout)
	}
	// "Loading" was there in one pass and "Late" came in the next: they were never on the screen together
	late := screenOf(on(1, "9:41", 60, 20), on(2, "Late", 60, 60))
	if got := serve(t, &fakeObserver{screens: append(long, late)}, "expect", `{"visible":["Loading","Late"],"timeout":30}`); got.flag("ok") {
		t.Errorf("the labels of two passes: %s", got.stdout)
	}
}

// The rest of a screen is searched and nothing else is said of it: what is visible, what came and what is missing is said of the look
// from the top. A label that no look of a whole pass has is not on the screen; one that a pass had no time to look for may be.
func TestWhatIsSaidAfterASearchInVain(t *testing.T) {
	t.Parallel()
	const unread = "part of the app was not read"
	for name, tc := range map[string]struct {
		screens []ports.Screen
		unread  bool
	}{
		"the whole screen was read":  {aLongScreen(), false},
		"it never came to the end":   {aLongScreen()[:2], true},
		"a part of it was too slow":  {append(aLongScreen()[:2], cutScreen(&observe.TreeCut{Rest: true, Slow: true}, on(1, "Save", 60, 800))), true},
		"the slow part was above it": {append([]ports.Screen{cutScreen(&observe.TreeCut{Unfinished: true, Slow: true}, on(1, "9:41", 60, 20), on(2, "Loading", 60, 60))}, aLongScreen()[1:]...), true},
	} {
		for verb, args := range map[string]string{"wait-for": `{"label":"Nope","timeout":5}`, "expect": `{"visible":["Nope"],"timeout":5}`} {
			got := serve(t, &fakeObserver{screens: tc.screens}, verb, args)
			var visible []string
			_ = json.Unmarshal(got.body["visible"], &visible)
			if got.flag("ok") || strings.Contains(got.str("message"), unread) != tc.unread || len(visible) != 2 || got.body["appeared"] != nil {
				t.Errorf("%s, %s: %s", name, verb, got.stdout)
			}
		}
		found, failed := seek(t, &fakeObserver{screens: tc.screens}, service.SeekQuery{Label: "Nope"})
		if failed != nil || len(found.Hits) != 0 || len(found.Screen.Nodes) != 2 || strings.Contains(found.Screen.Cut.Unread(), unread) != tc.unread {
			t.Errorf("%s: a search found %v, cut %+v, %v", name, found.Hits, found.Screen.Cut, failed)
		}
	}
}

// A look that took two seconds held the app's main thread for as long. The next one leaves the app the same time for itself, whoever
// polls; and an observer that knows no search is not asked over and over for the rest of the screen.
func TestALongLookIsFollowedByARestAsLong(t *testing.T) {
	t.Parallel()
	for verb, args := range map[string]string{
		"wait-for": `{"label":"Nope","timeout":20}`,
		"expect":   `{"gone":["9:41"],"timeout":20}`,
	} {
		o := &fakeObserver{screens: aLongScreen()[:1], readTakes: 2 * time.Second, presents: 16 * time.Millisecond}
		if serve(t, o, verb, args); o.reads != 5 {
			t.Errorf("%s: %d looks of 2 s in 20 s, want 5", verb, o.reads)
		}
	}
	o := &fakeObserver{screens: aLongScreen()[:1], readTakes: 2 * time.Second}
	if _, failed := seek(t, o, service.SeekQuery{Label: "Nope"}); failed != nil || o.reads != 2 {
		t.Errorf("%d reads, %v", o.reads, failed)
	}
	o = &fakeObserver{screens: aLongScreen()[:2], readTakes: 2 * time.Second} // it never comes to the end of its screen
	if _, failed := seek(t, o, service.SeekQuery{Label: "Nope"}); failed != nil || o.reads < 3 || o.clock.now.Sub(time.Unix(1000, 0)) > restTime+5*time.Second {
		t.Errorf("%d reads in %s, %v", o.reads, o.clock.now.Sub(time.Unix(1000, 0)), failed)
	}
}

// failing answers its first read and no other.
type failing struct{ *fakeObserver }

func (o failing) Search(ctx context.Context, reader uint32) (ports.Screen, error) {
	if o.reads > 0 {
		return ports.Screen{}, &ports.ReadError{Kind: ports.ReadStalled}
	}
	return o.fakeObserver.Search(ctx, reader)
}

// The rest of a screen that cannot be read any more leaves the answer of the look from the top.
func TestASearchKeepsWhatItHasReadWhenTheNextLookFails(t *testing.T) {
	t.Parallel()
	clock := &fakeClock{now: time.Unix(1000, 0)}
	o := failing{&fakeObserver{screens: aLongScreen(), clock: clock}}
	found, failed := (&Verbs{Clock: clock.Clock()}).Seek(t.Context(), &service.Request{Verb: wire.VerbName("tap")}, o, service.SeekQuery{Label: "Save"})
	if failed != nil || len(found.Hits) != 0 || len(found.Screen.Nodes) != 2 || !found.Screen.Cut.Unfinished {
		t.Errorf("found %+v, %v", found, failed)
	}
}

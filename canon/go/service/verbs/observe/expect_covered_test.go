package observeverbs

// RN-CORPUS-1207 cause 2 (Joplin, 2/2): `tap "Close side menu" --expect-gone Configuration` failed while the drawer was closed on
// screen. The closed drawer keeps its rows in the tree, visible and centred, under the note list; `look` leaves them out as covered
// (the app's hit test at their centres reaches the list), but the expectation counted them. --expect-gone now uses look's rule.

import (
	"errors"
	"slices"
	"testing"

	"frostline/domain/observe"
	"frostline/ports"
	"frostline/service"
)

// joplinDrawer is the Joplin note list with the side menu's rows still in the tree (the drawer's labels from rn-corpus-1207 f2 step 7).
func joplinDrawer() ports.Screen {
	return screenOf(on(1, "All notes", 120, 160), on(2, "Trash", 120, 520), on(3, "New Notebook", 120, 580), on(4, "Tags", 120, 640),
		on(5, "Configuration", 120, 700), on(6, "Synchronize", 120, 760), on(7, "1. Welcome to Joplin!", 200, 200),
		on(8, "Add new", 350, 800))
}

func covered(by int64) ports.Hit {
	no := false
	return ports.Hit{Hit: &no, By: &by, ByCls: "RCTView"}
}

func reached() ports.Hit {
	yes := true
	return ports.Hit{Hit: &yes}
}

func TestExpectGoneLeavesOutWhatLookCallsCovered(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct {
		hits   map[observe.NodeID]ports.Hit
		hitErr error
		name   string
		met    bool
	}{
		// the drawer closed: the hit test at the row's centre reaches the note list, so look lists it as covered
		{name: "closed drawer", hits: map[observe.NodeID]ports.Hit{5: covered(7)}, met: true},
		// the drawer is still open: the row takes the touch, it is on screen
		{name: "open drawer", hits: map[observe.NodeID]ports.Hit{5: reached()}, met: false},
		// the hit test did not say: unknown is never a guess, the row counts as shown
		{name: "no answer", hits: map[observe.NodeID]ports.Hit{}, met: false},
		{name: "hit test failed", hitErr: errors.New("ask the hit test: timed out"), met: false},
	} {
		o := &fakeObserver{screens: []ports.Screen{joplinDrawer()}, hits: tc.hits, hitErr: tc.hitErr}
		a := newAround(o, "tap")
		expecting, refused := a.verbs.Arm(t.Context(), &a.call, o.clock.now, &service.Conditions{Gone: []string{"Configuration"},
			Timeout: seconds(1)})
		if refused != nil || expecting == nil {
			t.Fatalf("%s: %+v %s", tc.name, refused, a.stdout.String())
		}
		found := expecting.Check(t.Context(), &service.InputDone{})
		if met := found.Failed == nil; met != tc.met {
			t.Fatalf("%s: met %v, want %v: %s", tc.name, met, tc.met, a.stdout.String())
		}
		// only the rows that still match are asked about, never the whole tree
		for _, ids := range o.asked {
			if !slices.Equal(ids, []observe.NodeID{5}) {
				t.Fatalf("%s: the hit test was asked about %v", tc.name, ids)
			}
		}
		if len(o.asked) == 0 {
			t.Fatalf("%s: the hit test was never asked", tc.name)
		}
	}
}

// Two rows carry the label, one covered and one on screen: the label has not gone (review of #2361).
func TestExpectGoneHoldsOnlyWhenEveryMatchIsCovered(t *testing.T) {
	t.Parallel()
	screen := joplinDrawer()
	screen.Nodes = append(screen.Nodes, on(9, "Configuration", 200, 400))
	o := &fakeObserver{screens: []ports.Screen{screen}, hits: map[observe.NodeID]ports.Hit{5: covered(7), 9: reached()}}
	a := newAround(o, "tap")
	expecting, refused := a.verbs.Arm(t.Context(), &a.call, o.clock.now, &service.Conditions{Gone: []string{"Configuration"},
		Timeout: seconds(1)})
	if refused != nil || expecting == nil {
		t.Fatal(a.stdout.String())
	}
	if found := expecting.Check(t.Context(), &service.InputDone{}); found.Failed == nil {
		t.Fatalf("met with one match on screen: %s", found.Met)
	}
	if len(o.asked) == 0 || !slices.Equal(o.asked[0], []observe.NodeID{5, 9}) {
		t.Fatalf("asked %v", o.asked)
	}
}

func TestExpectGoneAsksNothingWhenTheLabelIsGone(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{screens: []ports.Screen{screenOf(on(7, "1. Welcome to Joplin!", 200, 200))}}
	a := newAround(o, "tap")
	expecting, refused := a.verbs.Arm(t.Context(), &a.call, o.clock.now, &service.Conditions{Gone: []string{"Configuration"},
		Timeout: seconds(1)})
	if refused != nil || expecting == nil {
		t.Fatal(a.stdout.String())
	}
	if found := expecting.Check(t.Context(), &service.InputDone{}); found.Failed != nil || len(o.asked) != 0 {
		t.Fatalf("failed %v, asked %v: %s", found.Failed != nil, o.asked, a.stdout.String())
	}
}

// look's rule is one function: a node the hit test did not reach is covered, except a synthetic node and the status bar's.
func TestCoveredIsLooksRule(t *testing.T) {
	t.Parallel()
	no, yes := false, true
	for _, tc := range []struct {
		node observe.Node
		want bool
	}{
		{observe.Node{Class: "UILabel", Hit: &no}, true},
		{observe.Node{Class: "UILabel", Hit: &yes}, false},
		{observe.Node{Class: "UILabel"}, false},
		{observe.Node{Class: "UILabel", Hit: &no, Synthetic: "alert"}, false},
		{observe.Node{Class: "UIStatusBarStringView", Hit: &no}, false},
	} {
		if got := observe.Covered(&tc.node); got != tc.want {
			t.Fatalf("%+v: covered %v, want %v", tc.node, got, tc.want)
		}
	}
}

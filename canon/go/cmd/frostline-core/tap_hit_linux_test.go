package main

import (
	"context"
	"testing"

	"frostline/adapters/hostfacts"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/service/tap"

	"frostline/adapters/guest/validated"
)

const (
	hitTarget = `{"i":0,"p":-1,"cls":"UIButton","label":"Target","vis":true,"c":[201,300],"f":[101,270,200,60],"button":true}`
	hitGear   = `{"i":1,"p":-1,"cls":"UIButton","label":"Gear","vis":true,"c":[201,300],"f":[169,262,64,76],"button":true}`
	hitFar    = `{"i":2,"p":-1,"cls":"UIButton","label":"Far","vis":true,"c":[300,700],"f":[280,680,40,40],"button":true}`
)

func hitEvidence(t *testing.T, asked *[][]observe.NodeID) *tapEvidence {
	t.Helper()
	e := &tapEvidence{displayPoints: true, session: hostfacts.ControlSession{Geometry: model.Geometry{Width: 402, Height: 874, Orientation: model.Portrait}}}
	e.treeOf = func(context.Context) (validated.Tree, error) {
		return targetTree(t, hitTarget+","+hitGear+","+hitFar), nil
	}
	e.hitsOf = func(_ context.Context, ids []observe.NodeID) (map[observe.NodeID]ports.Hit, error) {
		*asked = append(*asked, ids)
		no, yes, by := false, true, int64(1)
		return map[observe.NodeID]ports.Hit{0: {Hit: &no, By: &by}, 1: {Hit: &yes}}, nil
	}
	return e
}

func coveredOf(screen *tap.Screen, x, y float64) (bool, string) {
	for _, element := range screen.Elements {
		if element.Name == "Target" {
			return element.CoveredAtPoint(x, y), element.CoveredBy
		}
	}
	return false, ""
}

// The tap's tree is read without the hit pass over every node; the hit test is asked only about the nodes under the point the tap aims at,
// and the effect then says what covers it as before (REVIEW-1810 N6).
func TestTheTapsHitTestIsAskedOnlyAboutTheNodesUnderItsPoint(t *testing.T) {
	t.Parallel()
	var asked [][]observe.NodeID
	e := hitEvidence(t, &asked)
	screen, err := e.readScreen(t.Context(), model.Point{X: 201, Y: 300, Space: model.SpaceInterface})
	if err != nil {
		t.Fatal(err)
	}
	if len(asked) != 1 || len(asked[0]) != 2 || asked[0][0] != 0 || asked[0][1] != 1 {
		t.Fatalf("the hit test was asked about %v, want the two nodes under the point and no other", asked)
	}
	if covered, by := coveredOf(&screen, 201, 300); !covered || by != "Gear" {
		t.Fatalf("Target covered %v by %q, want covered by Gear", covered, by)
	}
	// a swipe, a key or a read with no point asks nothing
	asked = nil
	if _, err := e.readScreen(t.Context(), model.Point{}); err != nil || len(asked) != 0 {
		t.Fatalf("a read that aims at nothing asked %v (%v)", asked, err)
	}
	// a point with nothing under it asks nothing
	if _, err := e.readScreen(t.Context(), model.Point{X: 5, Y: 5, Space: model.SpaceInterface}); err != nil || len(asked) != 0 {
		t.Fatalf("a point of no node asked %v (%v)", asked, err)
	}
}

// An observer that cannot answer leaves the tree as read: the effect reports no cover rather than failing the tap.
func TestAnObserverWithoutTheHitTestLeavesTheEffectUnjudged(t *testing.T) {
	t.Parallel()
	var asked [][]observe.NodeID
	e := hitEvidence(t, &asked)
	e.hitsOf = func(context.Context, []observe.NodeID) (map[observe.NodeID]ports.Hit, error) {
		return nil, context.DeadlineExceeded
	}
	screen, err := e.readScreen(t.Context(), model.Point{X: 201, Y: 300, Space: model.SpaceInterface})
	if err != nil {
		t.Fatal(err)
	}
	if covered, _ := coveredOf(&screen, 201, 300); covered {
		t.Fatal("a node was called covered without an answer")
	}
}

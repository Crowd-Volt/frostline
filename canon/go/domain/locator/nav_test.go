package locator

import (
	"testing"

	"frostline/domain/model"
)

func navNode(label string, x, y float64, edit func(*Node)) Node {
	n := Node{Label: label, Visible: true, Center: &model.Point{X: x, Y: y}, Frame: []float64{x - 20, y - 10, 40, 20}}
	if edit != nil {
		edit(&n)
	}
	return n
}

func button(n *Node) { n.Button = true }

func statusBar(n *Node) { n.StatusBar = true }

func backItem(n *Node) { n.Button, n.Class = true, "_UIButtonBarButton" }

func welcome() []Node {
	return []Node{
		navNode("9:41", 40, 20, statusBar), navNode("Wi-Fi", 300, 20, statusBar),
		navNode("Sign Up", 200, 600, button), navNode("Log In", 200, 660, button), navNode("Notes", 200, 300, nil),
		navNode("Sync", 200, 360, nil), navNode("Welcome", 200, 200, nil),
	}
}

func changed(before, after []Node) string {
	b, a := NavOf(before), NavOf(after)
	return NavChanged(&b, &a, 2)
}

func TestNavStatusBarItemsAreNotNavigation(t *testing.T) {
	// Two status items change and the app has only three labels: left in, the label sets would share 3 of 7 and read as
	// another screen. The clock and the signal are the status bar's, so nothing changed.
	screen := func(clock, wifi string, y float64) []Node {
		return []Node{navNode(clock, 40, y, statusBar), navNode(wifi, 300, y, statusBar),
			navNode("Notes", 200, 300, nil), navNode("Sync", 200, 360, nil), navNode("Settings", 200, 420, nil)}
	}
	for _, y := range []float64{20, 45} { // 45 is inside the title zone: the title list must leave them out too
		if got := changed(screen("9:41", "Wi-Fi, 2 bars", y), screen("9:42", "Wi-Fi, 3 bars", y)); got != "" {
			t.Fatalf("status items at y=%v changing reported %q", y, got)
		}
	}
	// the same words as app labels are a different screen
	app := func(a, b string) []Node {
		return []Node{navNode(a, 40, 300, nil), navNode(b, 300, 300, nil),
			navNode("Notes", 200, 360, nil), navNode("Sync", 200, 420, nil), navNode("Settings", 200, 480, nil)}
	}
	if got := changed(app("9:41", "Wi-Fi, 2 bars"), app("9:42", "Wi-Fi, 3 bars")); got != "labels" {
		t.Fatalf("app labels that change reported %q, want labels", got)
	}
}

func TestNavAnotherScreenChangesTheLabels(t *testing.T) {
	after := []Node{navNode("9:41", 40, 20, statusBar), navNode("Email", 200, 300, nil), navNode("Password", 200, 360, nil),
		navNode("Continue", 200, 600, button), navNode("Forgot", 200, 660, nil), navNode("Welcome", 200, 200, nil)}
	if got := changed(welcome(), after); got != "labels" {
		t.Fatalf("a different screen reported %q, want labels", got)
	}
}

func TestNavOneLabelIsNotAScreen(t *testing.T) {
	after := welcome()
	after[4].Label = "Notes (2)"
	if got := changed(welcome(), after); got != "" {
		t.Fatalf("one changed label reported %q", got)
	}
}

func TestNavBackControlAppearingIsNavigation(t *testing.T) {
	after := append(welcome(), navNode("Back", 40, 80, backItem))
	if got := changed(welcome(), after); got != "navigation" {
		t.Fatalf("a back control appearing reported %q", got)
	}
}

func TestNavBarTitleChangeIsNavigation(t *testing.T) {
	before := []Node{navNode("Settings", 200, 80, nil), navNode("General", 200, 300, nil)}
	after := []Node{navNode("General", 200, 80, nil), navNode("General", 200, 300, nil)}
	if got := changed(before, after); got != "navigation" {
		t.Fatalf("a changed title reported %q", got)
	}
}

func TestNavTitleNamedLikeStatusItemBelowTheStatusBarIsTheApps(t *testing.T) {
	// The clock-like label is a status item only above the title zone; a title in the band is the app's (the loader sets
	// StatusBar by that rule, so a node without the flag is never dropped here).
	before := []Node{navNode("Wi-Fi", 200, 80, nil)}
	after := []Node{navNode("Bluetooth", 200, 80, nil)}
	if got := changed(before, after); got != "navigation" {
		t.Fatalf("a changed title reported %q", got)
	}
}

func TestNavBackFrameMovesOnTheGrid(t *testing.T) {
	a := []Node{navNode("Back", 40, 80, backItem)}
	b := []Node{navNode("Back", 40, 80, func(n *Node) { backItem(n); n.Frame = []float64{20, 70, 40, 20} })}
	if got := changed(a, b); got != "" {
		t.Fatalf("the same cells reported %q", got)
	}
	c := []Node{navNode("Back", 40, 80, func(n *Node) { backItem(n); n.Frame = []float64{100, 70, 40, 20} })}
	if got := changed(a, c); got != "navigation" {
		t.Fatalf("a moved back control reported %q", got)
	}
}

func TestNavBackGroupsFollowPythonOrder(t *testing.T) {
	// A named glyph in the bar beats a labelled control elsewhere; unnamed bar buttons and worded ones come after.
	nodes := []Node{
		navNode("Back", 300, 400, nil),
		navNode("chevron.backward", 40, 80, button),
		navNode("", 50, 90, backItem),
	}
	snap := NavOf(nodes)
	if len(snap.Back) != 1 || snap.Back[0].Name != "chevron.backward" {
		t.Fatalf("back controls %+v, want the bar's glyph", snap.Back)
	}
	snap = NavOf([]Node{navNode("icon  cross", 40, 80, backItem)})
	if len(snap.Back) != 1 {
		t.Fatalf("a worded bar button is a back control: %+v", snap.Back)
	}
	if snap = NavOf([]Node{navNode("Menu", 40, 80, backItem)}); len(snap.Back) != 0 {
		t.Fatalf("an unrelated bar button is not: %+v", snap.Back)
	}
}

func TestNavIdenticalScreensAreTheSameScreen(t *testing.T) {
	if got := changed(nil, nil); got != "" {
		t.Fatalf("two empty screens reported %q", got)
	}
}

// Outside keeps what Python's point_in_rect does not hold: the left and top edges are inside the region, the right and
// bottom edges are not, a node with no centre stays, and no region keeps everything.
func TestOutsideDropsOnlyCentresInTheRegion(t *testing.T) {
	region := &model.Rect{X: 10, Y: 100, Width: 200, Height: 50, Space: model.SpaceDisplay} // x 10..210, y 100..150
	at := func(x, y float64) Node { return Node{Center: &model.Point{X: x, Y: y, Space: model.SpaceDisplay}} }
	for name, test := range map[string]struct { //nolint:govet // table order
		node   Node
		region *model.Rect
		kept   bool
	}{
		"in the middle":          {at(100, 125), region, false},
		"on the left edge":       {at(10, 125), region, false},
		"just left of it":        {at(9.5, 125), region, true},
		"on the top edge":        {at(100, 100), region, false},
		"just above it":          {at(100, 99.5), region, true},
		"on the right edge":      {at(210, 125), region, true},
		"just inside the right":  {at(209.5, 125), region, false},
		"on the bottom edge":     {at(100, 150), region, true},
		"just inside the bottom": {at(100, 149.5), region, false},
		"the top left corner":    {at(10, 100), region, false},
		"the bottom right":       {at(210, 150), region, true},
		"no centre":              {Node{Label: "x"}, region, true},
		"no region":              {at(100, 125), nil, true},
	} {
		if got := len(Outside([]Node{test.node}, test.region)); (got == 1) != test.kept {
			t.Errorf("%s: %d nodes kept, want kept %v", name, got, test.kept)
		}
	}
}

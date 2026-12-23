package typing

// Where the focus is, as to one text input: `type --into` asks it after its tap. Only a native input's view number and the
// observer's focus mark say it; whatever they cannot say is FocusUnproved, which refuses nothing.

import (
	"encoding/json"

	"frostline/domain/observe"
)

// FocusPlace is where one read's focus marks put the focus.
type FocusPlace int

const (
	// FocusUnproved means no target to look for, or the target is not in the read (the app showed another screen).
	FocusUnproved FocusPlace = iota
	// FocusUnmarked means the target is there and no native input is marked focused.
	FocusUnmarked
	// FocusOnTarget means the target is marked.
	FocusOnTarget
	// FocusElsewhere means the target is there unmarked, and another native input is marked.
	FocusElsewhere
)

// sameCentre is how far apart, in points, the centres of two nodes of one field can be.
const sameCentre = 3

func extraOf(node *observe.Node) nodeExtra {
	var extra nodeExtra
	if len(node.Raw) != 0 {
		_ = json.Unmarshal(node.Raw, &extra) // a node whose extras do not read has none
	}
	return extra
}

// viewOf is a native text input's view number and focus mark; zero for any other node: a hosted process numbers its own
// views.
func viewOf(node *observe.Node) (int64, bool) {
	extra := extraOf(node)
	if !nativeInput(node, webNode(node, extra)) || extra.FID <= 0 {
		return 0, false
	}
	return extra.FID, extra.Focus
}

// ViewOf is the observer's number for a native text input's view, zero for any other node.
func ViewOf(node *observe.Node) int64 {
	view, _ := viewOf(node)
	return view
}

// PlaceholderOf is a field's placeholder: the node's own, else the value of an input the observer says is empty.
func PlaceholderOf(node *observe.Node) string {
	if node.Placeholder == "" && extraOf(node).Empty {
		return node.Value
	}
	return node.Placeholder
}

// TargetView is the view number of the input nodes[i] stands for: its own, else that of the one native input centred where it
// is (one field listed twice). Zero when the read names none: a hosted or web node, or an observer that numbers no views.
func TargetView(nodes []observe.Node, i int) int64 {
	node := &nodes[i]
	if node.Synthetic != "" || webNode(node, extraOf(node)) {
		return 0
	}
	if view := ViewOf(node); view != 0 {
		return view
	}
	var found int64
	for j := range nodes {
		view := ViewOf(&nodes[j])
		if view == 0 || !together(node.Center, nodes[j].Center) {
			continue
		}
		if found != 0 && found != view {
			return 0
		}
		found = view
	}
	return found
}

func together(a, b []float64) bool {
	return len(a) == 2 && len(b) == 2 && max(a[0]-b[0], b[0]-a[0]) <= sameCentre && max(a[1]-b[1], b[1]-a[1]) <= sameCentre
}

// HoldsFocus reports whether the observer marked this native text input as the one that has focus.
func HoldsFocus(node *observe.Node) bool {
	_, focused := viewOf(node)
	return focused
}

// FocusAt says where a read's focus marks put the focus, as to the input of view; with FocusElsewhere, also the marked one.
func FocusAt(nodes []observe.Node, view int64) (FocusPlace, *observe.Node) {
	var other *observe.Node
	there := false
	for i := range nodes {
		id, focused := viewOf(&nodes[i])
		switch {
		case id == 0:
		case id == view && focused: // two windows can mark one input each
			return FocusOnTarget, nil
		case id == view:
			there = true
		case focused:
			other = &nodes[i]
		}
	}
	switch {
	case view == 0 || !there:
		return FocusUnproved, nil
	case other == nil:
		return FocusUnmarked, nil
	}
	return FocusElsewhere, other
}

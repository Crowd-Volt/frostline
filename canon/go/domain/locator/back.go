package locator

import (
	"slices"
	"strings"
)

// BackKind records the selection rule that found a back target.
type BackKind string

// Back target priorities follow the navigation bar and visible control rules (Python's back_nodes).
const (
	NavBack           BackKind = "nav-back"
	BackLabel         BackKind = "back-label"
	NavBarButton      BackKind = "nav-bar-button"
	NavBarButtonNamed BackKind = "nav-bar-button-named"
)

// BackTarget selects the topmost preferred visible back control: the one `back` taps. If the tree has none, the caller can
// send a single edge swipe.
func BackTarget(nodes []Node) (int, BackKind, bool) {
	hits, kind := backNodes(nodes)
	if len(hits) == 0 {
		return 0, "", false
	}
	return hits[len(hits)-1], kind, true
}

// backNodes is the navigation bar's back item first, then any visible control labelled Back or Go back, then an unnamed and
// a named bar button at the bar's leading end. The first group that has a member decides, and a group with buttons keeps
// only them.
func backNodes(nodes []Node) ([]int, BackKind) {
	var named, labelled, bare, worded []int
	for i := range nodes {
		n := &nodes[i]
		if !n.Visible || n.Center == nil {
			continue
		}
		name := nodeName(n)
		inBar := navZone.has(n) && slices.Contains(barButtonCls[:], n.Class)
		switch {
		case navZone.has(n) && (isBackLabel(name) || slices.Contains(backGlyphs[:], name)):
			named = append(named, i)
		case inBar && name == "":
			bare = append(bare, i)
		case inBar && hasBackWord(name):
			worded = append(worded, i)
		}
		if isBackLabel(name) {
			labelled = append(labelled, i)
		}
	}
	for _, group := range []struct {
		kind BackKind
		hits []int
	}{{NavBack, named}, {BackLabel, labelled}, {NavBarButton, bare}, {NavBarButtonNamed, worded}} {
		if len(group.hits) == 0 {
			continue
		}
		var buttons []int
		for _, i := range group.hits {
			if nodes[i].Button {
				buttons = append(buttons, i)
			}
		}
		if len(buttons) > 0 {
			return buttons, group.kind
		}
		return group.hits, group.kind
	}
	return nil, ""
}

func hasBackWord(name string) bool {
	for _, word := range strings.FieldsFunc(strings.ToLower(name), func(r rune) bool { return r < 'a' || r > 'z' }) {
		if slices.Contains(backWords[:], word) {
			return true
		}
	}
	return false
}

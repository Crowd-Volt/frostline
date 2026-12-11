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

// BackChoice is one back control `back` may tap and the rule that found it.
type BackChoice struct {
	Kind  BackKind
	Index int
}

// BackTargets lists the visible back controls in the order `back` prefers them: backGroups' groups in order, in each its buttons
// and then its other members, topmost first. The first is the one `back` taps (Python's back_nodes); a caller that learns it is
// covered tries the next. A bar button that only sits where a back item would is a choice only on a screen with no named back
// control: with one covered, the leading bar item next to it (a menu, a drawer) is no step back. With none, the caller can send a
// single edge swipe.
func BackTargets(nodes []Node) []BackChoice {
	var out []BackChoice
	for _, group := range backGroups(nodes) {
		if len(out) != 0 && (group.kind == NavBarButton || group.kind == NavBarButtonNamed) {
			break
		}
		for _, members := range [][]int{group.hits, group.rest} {
			for k := len(members) - 1; k >= 0; k-- {
				if !slices.ContainsFunc(out, func(c BackChoice) bool { return c.Index == members[k] }) {
					out = append(out, BackChoice{Index: members[k], Kind: group.kind})
				}
			}
		}
	}
	return out
}

// backNodes is the first of backGroups: the back controls a screen shows.
func backNodes(nodes []Node) ([]int, BackKind) {
	if groups := backGroups(nodes); len(groups) != 0 {
		return groups[0].hits, groups[0].kind
	}
	return nil, ""
}

// backGroup is one rule's back controls: hits are its buttons when it has any (else every member), rest its other members.
type backGroup struct {
	kind       BackKind
	hits, rest []int
}

// backGroups are the navigation bar's back item first, then any visible control labelled Back or Go back, then an unnamed and a
// named bar button at the bar's leading end, leaving out the empty ones. A group with buttons keeps only them.
func backGroups(nodes []Node) []backGroup {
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
	var out []backGroup
	for _, group := range []backGroup{{NavBack, named, nil}, {BackLabel, labelled, nil}, {NavBarButton, bare, nil}, {NavBarButtonNamed, worded, nil}} {
		if len(group.hits) == 0 {
			continue
		}
		var buttons, rest []int
		for _, i := range group.hits {
			if nodes[i].Button {
				buttons = append(buttons, i)
			} else {
				rest = append(rest, i)
			}
		}
		if len(buttons) != 0 {
			group.hits, group.rest = buttons, rest
		}
		out = append(out, group)
	}
	return out
}

func hasBackWord(name string) bool {
	for _, word := range strings.FieldsFunc(strings.ToLower(name), func(r rune) bool { return r < 'a' || r > 'z' }) {
		if slices.Contains(backWords[:], word) {
			return true
		}
	}
	return false
}

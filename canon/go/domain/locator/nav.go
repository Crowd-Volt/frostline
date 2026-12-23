package locator

import (
	"cmp"
	"math"
	"slices"
	"strings"

	"frostline/domain/model"
)

// The navigation rules below are the Python verb's (nav_sig, nav_changed, screen_sig in frostline_core.py), so a tap reports
// effect.navigated the way the Python tap does.
var (
	backLabels    = [...]string{"Go back", "Back"}
	backGlyphs    = [...]string{"chevron.backward", "chevron.left", "arrow.backward", "arrow.left", "chevron.backward.circle", "chevron.left.circle", "arrow.uturn.backward"}
	barButtonCls  = [...]string{"_UIButtonBarButton", "UINavigationBarBackButton", "_UINavigationBarBackIndicatorView"}
	backWords     = [...]string{"back", "backward", "close", "cross", "dismiss", "xmark", "cancel"}
	navZone       = zone{0, 0, 130, 150} // the leading end of the status bar and navigation bar, in points
	navTitleZone  = zone{0, 40, 402, 80} // the navigation bar's band, full width
	navJaccardMax = 0.6                  // the share of labels two screens must keep to be "the same screen"
	// 4.38.37 push-pop: ids that name a screen wherever its bar sits. UIKit names a UINavigationBar after its top item's title;
	// a list whose frame is at least navListShare of the largest one is the screen's content.
	navBarClass  = "UINavigationBar"
	navListEnds  = [...]string{"TableView", "CollectionView", "ScrollView"}
	navListShare = 0.4
)

type zone struct{ x, y, w, h float64 }

func (z zone) has(n *Node) bool {
	return n.Center != nil && z.x <= n.Center.X && n.Center.X <= z.x+z.w && z.y <= n.Center.Y && n.Center.Y <= z.y+z.h
}

// NavItem is one back control: its name and its frame on a 8 pt grid.
type NavItem struct {
	Name string
	Cell [4]int32
}

// NavSnapshot is the navigation evidence of one screen: its back controls, the titles in the navigation bar's band, the ids of
// its navigation bars and screen-sized lists, and the screen's visible labels. Every list is sorted and has no repeats, so two
// snapshots compare with NavChanged.
type NavSnapshot struct {
	Back   []NavItem
	Titles []string
	Bars   []Identifier
	Lists  []Identifier
	Labels []string
}

// Blank reports a screen without any navigation evidence: two blank screens can not be told apart.
func (s *NavSnapshot) Blank() bool {
	return len(s.Back)+len(s.Titles)+len(s.Bars)+len(s.Lists)+len(s.Labels) == 0
}

func area(n *Node) float64 {
	if len(n.Frame) != 4 {
		return 0
	}
	return n.Frame[2] * n.Frame[3]
}

func isList(class string) bool {
	return slices.ContainsFunc(navListEnds[:], func(end string) bool { return strings.HasSuffix(class, end) })
}

func nodeName(n *Node) string {
	if n.Label != "" {
		return n.Label
	}
	return n.Text
}

func isBackLabel(name string) bool { return slices.Contains(backLabels[:], name) }

// NavOf computes a screen's navigation evidence. The status bar is left out of the titles and the labels: its clock and
// signal items change on their own. The caller passes every node, status-bar items included.
func NavOf(nodes []Node) NavSnapshot {
	var snap NavSnapshot
	if len(nodes) == 0 {
		return snap
	}
	controls, _ := backNodes(nodes)
	for _, index := range controls {
		n := &nodes[index]
		item := NavItem{Name: nodeName(n)}
		if len(n.Frame) == 4 {
			for i, v := range n.Frame {
				item.Cell[i] = int32(math.Floor(v / 8))
			}
		}
		snap.Back = append(snap.Back, item)
	}
	slices.SortFunc(snap.Back, func(a, b NavItem) int {
		if c := strings.Compare(a.Name, b.Name); c != 0 {
			return c
		}
		return slices.Compare(a.Cell[:], b.Cell[:])
	})
	snap.Back = slices.Compact(snap.Back)
	most := 0.0
	for i := range nodes {
		if nodes[i].Visible {
			most = max(most, area(&nodes[i]))
		}
	}
	for i := range nodes {
		n := &nodes[i]
		if n.Visible && n.Center != nil && n.ID != "" {
			if n.Class == navBarClass {
				snap.Bars = append(snap.Bars, n.ID)
			} else if isList(n.Class) && area(n) >= navListShare*most {
				snap.Lists = append(snap.Lists, n.ID)
			}
		}
		name := nodeName(n)
		if !n.Visible || n.Center == nil || name == "" || isBackLabel(name) || n.StatusBar {
			continue
		}
		snap.Labels = append(snap.Labels, name)
		if !n.Button && navTitleZone.has(n) {
			snap.Titles = append(snap.Titles, name)
		}
	}
	snap.Titles, snap.Labels = sortedSet(snap.Titles), sortedSet(snap.Labels)
	snap.Bars, snap.Lists = sortedSet(snap.Bars), sortedSet(snap.Lists)
	return snap
}

func sortedSet[T cmp.Ordered](items []T) []T {
	slices.Sort(items)
	return slices.Compact(items)
}

// Outside returns the nodes whose center is not in region (display points, right and bottom edges excluded), as the Python
// verb drops what lies in the region it saw moving. A node with no center stays. A nil region keeps every node.
func Outside(nodes []Node, region *model.Rect) []Node {
	if region == nil {
		return nodes
	}
	x0, y0 := float64(region.X), float64(region.Y)
	x1, y1 := float64(region.X+region.Width), float64(region.Y+region.Height)
	kept := make([]Node, 0, len(nodes))
	for i := range nodes {
		c := nodes[i].Center
		if c == nil || c.X < x0 || c.X >= x1 || c.Y < y0 || c.Y >= y1 {
			kept = append(kept, nodes[i])
		}
	}
	return kept
}

// NavProven is NavChanged for screens of which a part may not have been read: what is missing in such a screen may only be unread,
// so it holds only for a difference that stays whatever that part shows. That is a back control or a title that the other screen,
// which was read whole, does not have.
func NavProven(before, after *NavSnapshot, minLabelChanges int, beforeWhole, afterWhole bool) string {
	switch {
	case beforeWhole && afterWhole:
		return NavChanged(before, after, minLabelChanges)
	case beforeWhole && (!within(after.Back, before.Back) || !within(after.Titles, before.Titles)),
		afterWhole && (!within(before.Back, after.Back) || !within(before.Titles, after.Titles)):
		return "navigation"
	}
	return ""
}

func within[T comparable](items, all []T) bool {
	return !slices.ContainsFunc(items, func(item T) bool { return !slices.Contains(all, item) })
}

// swapped says each list has an item the other lacks: one screen's id went and another's came. One that only appears or goes,
// as a list scrolled into view or a bar that hid, is no other screen.
func swapped(a, b []Identifier) bool {
	return slices.ContainsFunc(a, func(id Identifier) bool { return !slices.Contains(b, id) }) &&
		slices.ContainsFunc(b, func(id Identifier) bool { return !slices.Contains(a, id) })
}

// NavChanged says why two screens are different screens: "navigation" when a back control or a title changed or the id of a
// navigation bar or a screen-sized list was swapped for another, "labels" when at
// least minLabelChanges labels came and went on each side and the label sets share less than 0.6, else "". Callers pass screens
// without the nodes inside a moving region (Outside).
func NavChanged(before, after *NavSnapshot, minLabelChanges int) string {
	if !slices.Equal(before.Back, after.Back) || !slices.Equal(before.Titles, after.Titles) ||
		swapped(before.Bars, after.Bars) || swapped(before.Lists, after.Lists) {
		return "navigation"
	}
	gone, came, kept := 0, 0, 0
	for _, label := range before.Labels {
		if slices.Contains(after.Labels, label) {
			kept++
		} else {
			gone++
		}
	}
	for _, label := range after.Labels {
		if !slices.Contains(before.Labels, label) {
			came++
		}
	}
	jaccard := 1.0
	if union := kept + gone + came; union > 0 {
		jaccard = float64(kept) / float64(union)
	}
	if min(gone, came) >= minLabelChanges && jaccard < navJaccardMax {
		return "labels"
	}
	return ""
}

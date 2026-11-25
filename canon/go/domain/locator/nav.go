package locator

import (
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

// NavSnapshot is the navigation evidence of one screen: its back controls, the titles in the navigation bar's band and the
// screen's visible labels. Every list is sorted and has no repeats, so two snapshots compare with NavChanged.
type NavSnapshot struct {
	Back   []NavItem
	Titles []string
	Labels []string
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
	for _, n := range backNodes(nodes) {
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
	for i := range nodes {
		n := &nodes[i]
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
	return snap
}

func sortedSet(items []string) []string {
	slices.Sort(items)
	return slices.Compact(items)
}

// backNodes is the navigation bar's back item first, then any visible control labelled Back or Go back. The first group that
// has a member decides, and a group with buttons keeps only them.
func backNodes(nodes []Node) []*Node {
	var named, labelled, bare, worded []*Node
	for i := range nodes {
		n := &nodes[i]
		if !n.Visible || n.Center == nil {
			continue
		}
		name := nodeName(n)
		inBar := navZone.has(n) && slices.Contains(barButtonCls[:], n.Class)
		switch {
		case navZone.has(n) && (isBackLabel(name) || slices.Contains(backGlyphs[:], name)):
			named = append(named, n)
		case inBar && name == "":
			bare = append(bare, n)
		case inBar && hasBackWord(name):
			worded = append(worded, n)
		}
		if isBackLabel(name) {
			labelled = append(labelled, n)
		}
	}
	for _, group := range [][]*Node{named, labelled, bare, worded} {
		if len(group) == 0 {
			continue
		}
		var buttons []*Node
		for _, n := range group {
			if n.Button {
				buttons = append(buttons, n)
			}
		}
		if len(buttons) > 0 {
			return buttons
		}
		return group
	}
	return nil
}

func hasBackWord(name string) bool {
	for _, word := range strings.FieldsFunc(strings.ToLower(name), func(r rune) bool { return r < 'a' || r > 'z' }) {
		if slices.Contains(backWords[:], word) {
			return true
		}
	}
	return false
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

// NavChanged says why two screens are different screens: "navigation" when a back control or a title changed, "labels" when at
// least minLabelChanges labels came and went on each side and the label sets share less than 0.6, else "". Callers pass screens
// without the nodes inside a moving region (Outside).
func NavChanged(before, after *NavSnapshot, minLabelChanges int) string {
	if !slices.Equal(before.Back, after.Back) || !slices.Equal(before.Titles, after.Titles) {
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

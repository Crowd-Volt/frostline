package locator

import (
	"slices"
	"strings"
)

// BackKind records the selection rule that found a back target.
type BackKind string

// Back target priorities follow the navigation bar and visible control rules.
const (
	NavBack           BackKind = "nav-back"
	BackLabel         BackKind = "back-label"
	NavBarButton      BackKind = "nav-bar-button"
	NavBarButtonNamed BackKind = "nav-bar-button-named"
)

// BackTarget selects the topmost preferred visible back control. If the
// tree has none, the caller can send a single edge swipe.
func BackTarget(nodes []Node) (int, BackKind, bool) {
	kinds := [...]BackKind{NavBack, BackLabel, NavBarButton, NavBarButtonNamed}
	for _, kind := range kinds {
		topmost := -1
		for index := len(nodes) - 1; index >= 0; index-- {
			node := &nodes[index]
			if !matchesBack(node, kind) {
				continue
			}
			if node.Button {
				return index, kind, true
			}
			if topmost < 0 {
				topmost = index
			}
		}
		if topmost >= 0 {
			return topmost, kind, true
		}
	}
	return 0, "", false
}

func matchesBack(node *Node, kind BackKind) bool {
	if !node.Visible || node.Center == nil {
		return false
	}
	name := node.Label
	if name == "" {
		name = node.Text
	}
	labelled := name == "Back" || name == "Go back"
	if kind == BackLabel {
		return labelled
	}
	x, y := node.Center.X, node.Center.Y
	if x < 0 || x > 130 || y < 0 || y > 150 {
		return false
	}
	switch kind {
	case NavBack:
		glyphs := []string{"chevron.backward", "chevron.left", "arrow.backward", "arrow.left",
			"chevron.backward.circle", "chevron.left.circle", "arrow.uturn.backward"}
		return labelled || slices.Contains(glyphs, name)
	case NavBarButton, NavBarButtonNamed:
		classes := []string{"_UIButtonBarButton", "UINavigationBarBackButton", "_UINavigationBarBackIndicatorView"}
		if !slices.Contains(classes, node.Class) {
			return false
		}
		if kind == NavBarButton {
			return name == ""
		}
		words := strings.FieldsFunc(strings.ToLower(name), func(r rune) bool { return r < 'a' || r > 'z' })
		return slices.ContainsFunc(words, func(word string) bool {
			switch word {
			case "back", "backward", "close", "cross", "dismiss", "xmark", "cancel":
				return true
			}
			return false
		})
	case BackLabel:
		return labelled
	}
	return false
}

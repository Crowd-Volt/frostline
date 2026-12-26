package lookaudit

import (
	"cmp"
	"encoding/json"
	"fmt"
	"math"
	"slices"
	"strings"

	"frostline/cli/lookdiff"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
)

// The rules, and how sure each is. An error keeps someone from using the screen; a warning makes it hard; an info is for a person
// to judge. The set and the words of the rules follow x86Sim's audit (see contrast.go); what each looks at is written for the tree
// Frostline reads, which lists views and accessibility elements side by side, so one control is up to three nodes.
const (
	missingLabel  = "missing-label"
	unclearLabel  = "label-not-readable"
	touchTarget   = "touch-target"
	lowContrast   = "contrast"
	hiddenControl = "hidden-control"
	sameLabel     = "duplicate-label"
)

const (
	isError   = "error"
	isWarning = "warning"
	isInfo    = "info"
)

// Finding is one thing wrong with one element.
type Finding struct {
	Detail   *Detail      `json:"detail,omitempty"`
	Rule     string       `json:"rule"`
	Severity string       `json:"severity"`
	Role     string       `json:"role"`
	Label    string       `json:"label"`
	ID       string       `json:"id,omitempty"`
	Class    string       `json:"cls"`
	Message  string       `json:"message"`
	Fix      string       `json:"fix"`
	Also     [][4]float64 `json:"also,omitempty"` // the frames of the others with the same fault
	Frame    [4]float64   `json:"frame"`          // x, y, width and height in points, as in look
}

// Detail is what a contrast finding measured.
type Detail struct {
	Text  string  `json:"text"`
	Back  string  `json:"background"`
	Ratio float64 `json:"ratio"`
	Need  float64 `json:"need"`
}

type box struct{ x, y, w, h float64 }

func (b box) frame() [4]float64 { return [4]float64{b.x, b.y, b.w, b.h} }
func (b box) area() float64     { return b.w * b.h }

// within says b lies inside a, give or take slack points.
func (b box) within(a box, slack float64) bool {
	return b.x >= a.x-slack && b.y >= a.y-slack && b.x+b.w <= a.x+a.w+slack && b.y+b.h <= a.y+a.h+slack
}

func (b box) meets(a box) bool {
	return b.x < a.x+a.w && a.x < b.x+b.w && b.y < a.y+a.h && a.y < b.y+b.h
}

// node is one node of `look --raw`, with what only an audit reads.
type node struct {
	parent *node
	// NameFrom says the observer gave the node its label (from its picture, its bar item or the text beside it): the app gave none.
	NameFrom string `json:"name_from"`
	observe.Node
	at         box
	Container  bool `json:"container"`
	Hidden     bool `json:"axhidden"` // from VoiceOver, by the app
	StaticText bool `json:"statictext"`
	Element    bool `json:"ax"` // an accessibility element, not a view
	inner      bool // another node on the screen is inside this one
	shown      bool // on the screen, the app's own, and not under another view
	listed     bool // the default look lists it, or something inside it
	named      bool // it has a label, or something inside it has
}

func (n *node) control() bool { return n.Button || n.Field || n.Link }

func (n *node) role() string {
	switch {
	case n.Field:
		return "field"
	case n.Link:
		return "link"
	case n.Button:
		return "button"
	case n.StaticText || n.Header || strings.HasSuffix(n.Class, "Label"):
		return "text"
	}
	return "image"
}

func (n *node) inside(match func(*node) bool) bool {
	for outer := n.parent; outer != nil; outer = outer.parent {
		if match(outer) {
			return true
		}
	}
	return false
}

func classHas(parts ...string) func(*node) bool {
	return func(n *node) bool {
		return slices.ContainsFunc(parts, func(part string) bool { return strings.Contains(n.Class, part) })
	}
}

// control is one thing to press, whatever number of nodes it is: its largest node is the touch target, its label the first there is.
type control struct {
	*node
	label string
}

type screen struct {
	picture  *lookdiff.Image
	before   *lookdiff.Image // the picture taken before the tree was read; picture is the one after
	last     *screen         // the round before, when the screen moved in it
	nodes    []node
	controls []control
	unread   string // why a part of the screen is not in the tree, and what to do
	next     nextstep.Step
	unseen   []Unmeasured
	texts    int // the texts and icons whose contrast matters
	// textsUnseen are those of them that could not be measured.
	textsUnseen int
	w, h        float64
}

// Unmeasured is an element the audit could not measure, and why.
type Unmeasured struct {
	Label string     `json:"label"`
	Why   string     `json:"why"` // over-picture, nothing-seen or moving
	Frame [4]float64 `json:"frame"`
}

const (
	isOverPicture = "over-picture" // no one colour is behind it
	isUnseen      = "nothing-seen" // the picture has one colour at its place
	isMoving      = "moving"       // it changed while the screen was read
)

// tree is a `look --raw` reply.
type tree struct {
	Note      string          `json:"truncated_note"` // a part of the screen was not read; the marks below are the app's own process's
	Nodes     []node          `json:"nodes"`
	Truncated json.RawMessage `json:"truncated"`
	Skipped   json.RawMessage `json:"ax_skipped"`    // slow containers left out
	OutOfTime json.RawMessage `json:"ax_budget_hit"` // there was no time for all of it
	Screen    [2]float64      `json:"screen"`
}

// labels is the default look's reply: what a person sees. The app's own hit test keeps out of it what a sheet or another view covers,
// which the raw tree does not say.
type labels struct {
	Hidden    map[string]int     `json:"nodes_hidden"`
	Labels    []observe.LabelRow `json:"labels"`
	Truncated bool               `json:"tree_truncated"`
}

// newScreen is one round of the audit: the tree, and the pictures taken before and after it.
func newScreen(t *tree, seen *labels, before, picture *lookdiff.Image) *screen {
	s := &screen{before: before, picture: picture, nodes: t.Nodes, w: t.Screen[0], h: t.Screen[1]}
	byID := make(map[observe.NodeID]*node, len(s.nodes))
	for i := range s.nodes {
		n := &s.nodes[i]
		// a parent comes before its nodes; a node that names itself or a later one has none
		n.parent = byID[n.Parent]
		byID[n.ID] = n
		if len(n.Frame) == 4 {
			n.at = box{n.Frame[0], n.Frame[1], n.Frame[2], n.Frame[3]}
		}
		n.shown = s.shows(n)
	}
	if seen.Hidden["covered"] > 0 {
		s.dropCovered(seen.Labels)
	}
	for i := range s.nodes {
		if n := &s.nodes[i]; n.shown && n.parent != nil {
			n.parent.inner = true
		}
	}
	s.controls = s.findControls()
	return s
}

// dropCovered takes away what is under a sheet or another view: a named node the default look does not list, and a node with no name
// where nothing named beside it is listed.
func (s *screen) dropCovered(rows []observe.LabelRow) {
	for i := range s.nodes {
		n := &s.nodes[i]
		if !n.shown || n.Label == "" && n.Text == "" {
			continue
		}
		listed := slices.ContainsFunc(rows, func(row observe.LabelRow) bool { return n.isRow(&row) })
		for outer := n; outer != nil; outer = outer.parent {
			outer.named, outer.listed = true, outer.listed || listed
		}
	}
	for i := range s.nodes {
		around := &s.nodes[i]
		for around != nil && !around.named {
			around = around.parent
		}
		if around != nil && !around.listed {
			s.nodes[i].shown = false
		}
	}
}

// isRow says the row is this node, or another node of the same thing (the look lists one text once).
func (n *node) isRow(row *observe.LabelRow) bool {
	if len(row.Frame) != 4 {
		return false
	}
	at := box{float64(row.Frame[0]), float64(row.Frame[1]), float64(row.Frame[2]), float64(row.Frame[3])}
	if at.within(n.at, 0.5) && n.at.within(at, 0.5) {
		return true
	}
	return (row.Label == n.Label || row.Label == n.Text) && (at.within(n.at, 1) || n.at.within(at, 1))
}

// notTheApps are the windows over the app that it did not make: the status bar and the keyboard.
func notTheApps(n *node) bool {
	return classHas("FSBBand", "StatusBar", "Keyboard", "TextEffects", "InputWindow", "InputSetHost")(n)
}

func (s *screen) shows(n *node) bool {
	return n.Visible != nil && *n.Visible && n.at.w >= 1 && n.at.h >= 1 && n.at.meets(box{0, 0, s.w, s.h}) &&
		n.Synthetic == "" && n.Process == "" && !n.Keyboard && !notTheApps(n) && !n.inside(notTheApps)
}

func (n *node) pressable() bool { return n.shown && n.control() && !n.Noninteractive && !n.Disabled }

// findControls joins the nodes that are one control: a cell, its accessibility element and the button drawn in it.
func (s *screen) findControls() []control {
	var nodes []*node
	for i := range s.nodes {
		if n := &s.nodes[i]; n.pressable() && !n.Hidden && !n.Container {
			nodes = append(nodes, n)
		}
	}
	slices.SortStableFunc(nodes, func(a, b *node) int { return cmp.Compare(b.at.area(), a.at.area()) })
	found := make([]control, 0, len(nodes))
	for _, n := range nodes {
		at := slices.IndexFunc(found, func(c control) bool { return c.same(n) })
		if at == -1 {
			found = append(found, control{node: n, label: n.Label})
		} else if found[at].label == "" {
			found[at].label = n.Label
		}
	}
	return found
}

func (c *control) same(n *node) bool {
	const beside = 6 // points between the edges of a view and its accessibility element
	if c.label != "" && strings.EqualFold(c.label, n.Label) {
		return n.at.within(c.at, 1)
	}
	return (c.label == "" || n.Label == "") && n.at.within(c.at, 1) && c.at.within(n.at, beside)
}

func (s *screen) moved(at box) bool { return differ(s.before, s.picture, at, float64(s.picture.W)/s.w) }

// moving says a control or a text changed while the screen was read: its frame and its pixels may be of different moments.
func (s *screen) moving() bool {
	return slices.ContainsFunc(s.controls, func(c control) bool { return s.moved(c.at) }) ||
		slices.ContainsFunc(s.nodes, func(n node) bool { return s.readsAsText(&n) && s.moved(n.at) })
}

// resized says the size of a control that changed on the screen is not known: it had another one in the round before, or there was
// none. A control with a spinner in it changes and keeps its size.
func (s *screen) resized(c *control) bool {
	return s.moved(c.at) && (s.last == nil || !slices.ContainsFunc(s.last.controls, func(o control) bool {
		return o.label == c.label && math.Abs(o.at.w-c.at.w) < 0.5 && math.Abs(o.at.h-c.at.h) < 0.5
	}))
}

func (s *screen) unmeasured(label, why string, at box) {
	if one := (Unmeasured{Label: label, Why: why, Frame: at.frame()}); !slices.Contains(s.unseen, one) {
		s.unseen = append(s.unseen, one)
	}
}

func (s *screen) audit() []Finding {
	var found []Finding
	for i := range s.controls {
		c := &s.controls[i]
		found = append(found, s.label(c)...)
		found = append(found, s.size(c)...)
	}
	found = append(found, s.pictures()...)
	found = append(found, s.hidden()...)
	found = append(found, s.repeated()...)
	found = append(found, s.contrasts()...)
	rank := func(severity string) int { return slices.Index([]string{isError, isWarning, isInfo}, severity) }
	slices.SortStableFunc(found, func(a, b Finding) int {
		return cmp.Or(cmp.Compare(rank(a.Severity), rank(b.Severity)), cmp.Compare(a.Frame[1], b.Frame[1]), cmp.Compare(a.Frame[0], b.Frame[0]))
	})
	return found
}

func finding(n *node, label, rule, severity, fix, message string, a ...any) Finding {
	return Finding{Rule: rule, Severity: severity, Role: n.role(), Label: label, ID: n.Identifier, Class: n.Class, Frame: n.at.frame(),
		Message: fmt.Sprintf(message, a...), Fix: fix}
}

const (
	nameIt  = "say what it does: .accessibilityLabel(\"Add to favorites\") (SwiftUI), accessibilityLabel (UIKit, React Native)"
	inWords = "give it a label in words, or hide a picture that only decorates: .accessibilityHidden(true), isAccessibilityElement = false"
)

// label finds a control VoiceOver has no name for, or one whose name is no words.
func (s *screen) label(c *control) []Finding {
	says := "VoiceOver says only \"" + c.role() + "\""
	switch c.NameFrom {
	case "row-label", "label-above":
		return []Finding{finding(c.node, c.label, missingLabel, isError, "give the field the same label as the text beside it",
			"the field has no label: the text %q beside it is not joined to it, so %s", c.label, says)}
	case "image":
		return []Finding{finding(c.node, "", missingLabel, isError, nameIt, "the %s has no label, only a picture named %q: %s", c.role(), c.label, says)}
	}
	if c.label == "" && c.Text == "" && !s.namedInside(c) {
		return []Finding{finding(c.node, "", missingLabel, isError, nameIt, "the %s has no label: %s", c.role(), says)}
	}
	if what := unreadable(c.label); what != "" && ownName(c.label, what) {
		return []Finding{finding(c.node, c.label, unclearLabel, isWarning, inWords, "the label %q is %s, not words for a person", c.label, what)}
	}
	return nil
}

// namedInside says the control holds something with a name, which VoiceOver reads (a title, a control of its own). A picture's name
// does not count: a picture inside a control is not read.
func (s *screen) namedInside(c *control) bool {
	return slices.ContainsFunc(s.nodes, func(n node) bool {
		return n.shown && !n.Hidden && !n.Container && n.at.within(c.at, 1) && (n.Label != "" || n.Text != "") && !strings.Contains(n.Class, "ImageView")
	})
}

// ownName says an unreadable label on a control is a developer's and not the control's content: a list of people or files has
// buttons called john_doe and notes.pdf.
func ownName(label, what string) bool {
	if what == "a symbol's name" {
		return symbol(label)
	}
	lower := strings.ToLower(label)
	return slices.ContainsFunc([]string{"ic", "icon", "btn", "button", "img", "image"}, func(word string) bool {
		rest, first := strings.CutPrefix(lower, word)
		return first && strings.ContainsAny(rest[:min(1, len(rest))], "_-") || strings.HasSuffix(lower, word)
	}) || strings.Contains(lower, "@2x") || strings.Contains(lower, "@3x")
}

// symbol tells gear.badge and square.and.arrow.up from example.com and node.js: a word of a symbol's name is in it.
func symbol(label string) bool {
	return slices.ContainsFunc(strings.Split(label, "."), func(word string) bool {
		return slices.Contains([]string{"fill", "circle", "square", "rectangle", "triangle", "slash", "badge", "left", "right", "up", "down",
			"forward", "backward", "plus", "minus", "xmark", "checkmark", "magnifyingglass", "bubble", "clockwise", "counterclockwise", "crop",
			"inset", "stack", "lines", "2", "3"}, word)
	})
}

// pictures finds the pictures VoiceOver stops at and reads by a name that is no words (an asset's name is its label by default).
func (s *screen) pictures() []Finding {
	var found []Finding
	for i := range s.nodes {
		n := &s.nodes[i]
		if !n.shown || !n.Element || n.Hidden || n.Container || n.control() || n.StaticText || n.Header || n.inside(func(o *node) bool { return o.control() }) {
			continue
		}
		if what := unreadable(n.Label); what != "" && (what != "a symbol's name" || symbol(n.Label)) {
			found = append(found, finding(n, n.Label, unclearLabel, isWarning, inWords, "the label %q is %s, not words for a person", n.Label, what))
		}
	}
	return found
}

const smallest = 44 // points, the least Apple's guidelines ask for

// size finds a touch target smaller than 44 x 44 points. What the system sizes is left out: the items of its bars, its own switches
// and sliders, a text field (the row around it is what people touch) and a link in the middle of a text.
func (s *screen) size(c *control) []Finding {
	if c.at.w >= smallest-0.5 && c.at.h >= smallest-0.5 || c.Field {
		return nil
	}
	theSystems := classHas("NavigationBar", "TabBar", "Toolbar", "SearchBar", "UISwitch", "UISlider", "UIStepper", "UISegment", "UIPageControl",
		"UIDatePicker", "UIPickerView", "ButtonBarButton", "UITabButton", "BackButton")
	if theSystems(c.node) || c.inside(theSystems) || c.Link && s.amidText(c) {
		return nil
	}
	if s.resized(c) {
		s.unmeasured(c.label, isMoving, c.at)
		return nil
	}
	return []Finding{finding(c.node, c.label, touchTarget, isWarning,
		"make what takes the touch at least 44 x 44: .frame(minWidth: 44, minHeight: 44).contentShape(Rectangle()) (SwiftUI), a larger frame (UIKit), hitSlop (React Native)",
		"the touch target is %s x %s points, under %d x %d", number(c.at.w), number(c.at.h), smallest, smallest)}
}

func (s *screen) amidText(c *control) bool {
	return slices.ContainsFunc(s.nodes, func(n node) bool {
		return n.shown && (n.StaticText || strings.HasSuffix(n.Class, "Label") || strings.Contains(n.Class, "TextView")) &&
			c.at.within(n.at, 2) && n.at.area() > 1.5*c.at.area()
	})
}

// hidden finds a control that a finger can press and VoiceOver cannot reach. One that is there twice, once hidden, is reached.
func (s *screen) hidden() []Finding {
	var found []Finding
	for i := range s.nodes {
		n := &s.nodes[i]
		if !n.pressable() || !n.Hidden || n.inside(func(o *node) bool { return o.Hidden && o.pressable() }) {
			continue
		}
		reached := slices.ContainsFunc(s.nodes, func(o node) bool {
			return o.shown && !o.Hidden && !o.Container && o.Label != "" && (o.at.within(n.at, 6) || n.at.within(o.at, 1)) &&
				(o.control() || strings.EqualFold(o.Label, n.Label))
		})
		if !reached {
			found = append(found, finding(n, n.Label, hiddenControl, isWarning,
				"do not hide it (accessibilityElementsHidden, .accessibilityHidden), or give VoiceOver another way to do the same",
				"the %s takes touches, but the app hides it from VoiceOver", n.role()))
		}
	}
	return found
}

// repeated finds controls VoiceOver calls by one name.
func (s *screen) repeated() []Finding {
	byName := map[string][]*control{}
	var names []string
	for i := range s.controls {
		c := &s.controls[i]
		if c.label == "" || c.NameFrom == "image" {
			continue
		}
		name := c.role() + " " + strings.ToLower(c.label)
		if byName[name] == nil {
			names = append(names, name)
		}
		byName[name] = append(byName[name], c)
	}
	var found []Finding
	for _, name := range names {
		group := byName[name]
		if len(group) < 2 {
			continue
		}
		slices.SortStableFunc(group, func(a, b *control) int { return cmp.Or(cmp.Compare(a.at.y, b.at.y), cmp.Compare(a.at.x, b.at.x)) })
		one := finding(group[0].node, group[0].label, sameLabel, isInfo, "if they do different things, say so in each label (\"Delete photo 3\")",
			"%d %ss are called %q", len(group), group[0].role(), group[0].label)
		for _, other := range group[1:] {
			one.Also = append(one.Also, other.at.frame())
		}
		found = append(found, one)
	}
	return found
}

const (
	forText  = 4.5
	forLarge = 3.0
	// lineOfLarge is the height of a line of 18 point text, the size WCAG calls large.
	lineOfLarge = 21.5
)

// contrasts measures the texts, and the buttons that have no text of their own in the tree: their title or their picture, which both
// need 3:1 at least. Texts of the same two colours are one finding: it is one colour to change.
func (s *screen) contrasts() []Finding {
	if s.picture == nil || s.w <= 0 {
		return nil
	}
	scale := float64(s.picture.W) / s.w
	type colours struct {
		text, back rgb
		need       float64
	}
	type place struct {
		name string
		at   box
	}
	done, at := map[place]bool{}, map[colours]int{}
	found := []Finding{}
	for i := range s.nodes {
		n := &s.nodes[i]
		here := place{n.Label, n.at}
		if !s.readsAsText(n) || done[here] {
			continue
		}
		done[here] = true
		s.texts++
		text, unseen := contrastIn(s.picture, n.at, scale)
		if s.moved(n.at) {
			unseen = isMoving
		}
		if unseen != "" {
			s.textsUnseen++
			s.unmeasured(cmp.Or(n.Label, n.Text), unseen, n.at)
			continue
		}
		need := s.needs(n, scale, text.Back)
		if text.Ratio >= need-0.05 {
			continue
		}
		pair := colours{text.Text, text.Back, need}
		if first, again := at[pair]; again {
			found[first].Also = append(found[first].Also, n.at.frame())
			continue
		}
		at[pair] = len(found)
		found = append(found, lowContrastOf(n, &text, need))
	}
	return found
}

func lowContrastOf(n *node, measured *contrast, need float64) Finding {
	severity, fix, whose := isWarning, "make the text darker or lighter than what is behind it", ""
	switch {
	case systemColour(measured.Text, measured.Back):
		severity, whose = isInfo, "; this is the system's own colour, as in Apple's apps"
		fix = "if the text matters, use a stronger colour than the default tint or .secondary"
	case measured.Ratio < forLarge && !n.control():
		severity = isError
	}
	one := finding(n, n.Label, lowContrast, severity, fix, "the contrast is %.2f:1 (%s on %s), under %g:1%s", measured.Ratio, measured.Text, measured.Back, need, whose)
	one.Detail = &Detail{Ratio: math.Round(measured.Ratio*100) / 100, Need: need, Text: measured.Text.String(), Back: measured.Back.String()}
	return one
}

// needs is the least contrast WCAG 2 AA asks of the text: 4.5, or 3 when it is large. A control's title may be bold, which the tree
// does not say, so 3 is asked of it.
func (s *screen) needs(n *node, scale float64, back rgb) float64 {
	if n.control() || n.inside(func(o *node) bool { return o.control() }) ||
		n.at.h >= lineOfLarge && lines(s.picture, n.at, scale, back)*lineOfLarge <= n.at.h {
		return forLarge
	}
	return forText
}

// readsAsText says the node's frame holds one text or one button and nothing else, all of it on the screen, and that it is no text
// scrolled under a navigation bar, which blurs it.
func (s *screen) readsAsText(n *node) bool {
	text := n.StaticText || n.Header || strings.HasSuffix(n.Class, "Label") || n.Element && n.Button
	return text && n.shown && !n.Hidden && !n.Container && !n.inner && !n.Field && !n.Disabled && (n.Label != "" || n.Text != "") &&
		n.at.within(box{0, 0, s.w, s.h}, 0) && n.at.area() <= 0.4*s.w*s.h && !n.inside(func(o *node) bool { return o.Disabled || o.Field }) &&
		(n.control() || !s.underBar(n))
}

func (s *screen) underBar(n *node) bool {
	bar := classHas("NavigationBar")
	return !n.inside(bar) && slices.ContainsFunc(s.nodes, func(o node) bool { return o.shown && bar(&o) && o.at.meets(n.at) })
}

func number(v float64) string { return fmt.Sprintf("%g", math.Round(v*10)/10) }

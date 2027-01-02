package agentdevice

import (
	"math"
	"strconv"
	"strings"

	"frostline/domain/observe"
)

// lookRow is one row of a `look --only all` reply (observe.PublicRow as the core prints it).
type lookRow struct {
	Label       *string    `json:"label"`
	Checked     *bool      `json:"checked"`
	Ref         string     `json:"ref"`
	Role        string     `json:"role"`
	Description string     `json:"desc"`
	Value       string     `json:"value"`
	Placeholder string     `json:"placeholder"`
	Center      [2]float64 `json:"c"`
	Selected    bool       `json:"selected"`
	Heading     bool       `json:"heading"`
	Keyboard    bool       `json:"keyboard"`
}

// labelRow is one label of the same reply: it holds what a row leaves out, the identifier and the frame.
type labelRow struct {
	Label      string    `json:"label"`
	Identifier string    `json:"id"`
	Frame      []float64 `json:"frame"`
	X          float64   `json:"x"`
	Y          float64   `json:"y"`
}

// frameNodes gives each node the frame and the identifier of its label, the one with its text at its point.
func frameNodes(nodes []node, labels []labelRow) {
	type place struct {
		label string
		at    [2]float64
	}
	byPlace := make(map[place]*labelRow, len(labels))
	for i := range labels {
		if at := (place{labels[i].Label, [2]float64{labels[i].X, labels[i].Y}}); byPlace[at] == nil {
			byPlace[at] = &labels[i]
		}
	}
	for i := range nodes {
		n := &nodes[i]
		if l := byPlace[place{n.Label, n.center}]; l != nil && n.Label != "" && len(l.Frame) == 4 {
			n.Identifier = l.Identifier
			n.Rect = rect{X: l.Frame[0], Y: l.Frame[1], Width: l.Frame[2], Height: l.Frame[3]}
		}
	}
}

// treeNode is what the adapter reads of a node of `look --raw`, as the guest wrote it.
type treeNode struct {
	Visible    *bool     `json:"vis"`
	Class      string    `json:"cls"`
	Label      string    `json:"label"`
	Text       string    `json:"text"`
	Identifier string    `json:"id"`
	Value      string    `json:"value"`
	Frame      []float64 `json:"f"`
	Center     []float64 `json:"c"`
	ID         int64     `json:"i"`
	Parent     int64     `json:"p"`
	Button     bool      `json:"button"`
	Field      bool      `json:"field"`
	Secure     bool      `json:"secure"`
	IsSecure   bool      `json:"isSecure"`
	Disabled   bool      `json:"disabled"`
	Keyboard   bool      `json:"keyboard"`
	Focused    bool      `json:"focus"`
}

func near(a, b float64) bool { return math.Abs(a-b) < 0.6 }

// stateNodes gives each node what only the tree says of it. The two are read one after the other, so a node takes the state of
// what stands at its own point, and a name only of the same kind of thing.
func stateNodes(nodes []node, tree []treeNode) {
	for i := range tree {
		t := &tree[i]
		if len(t.Center) != 2 || t.Keyboard {
			continue
		}
		for j := range nodes {
			if n := &nodes[j]; near(n.center[0], t.Center[0]) && near(n.center[1], t.Center[1]) {
				n.state(t)
			}
		}
	}
}

// state takes from the tree's node t what the row at its point left out.
func (n *node) state(t *treeNode) {
	yes := true
	secure := t.Secure || t.IsSecure
	switch {
	case secure && n.Password != nil:
		n.Identifier = t.Identifier
		if len(t.Frame) == 4 {
			n.Rect = rect{X: t.Frame[0], Y: t.Frame[1], Width: t.Frame[2], Height: t.Frame[3]}
		}
	case t.Class == "UISwitch" && n.Kind == "button":
		kinds, on := roleKinds["switch"], t.Value == "1"
		n.Type, n.Kind, n.Checked = kinds[0], kinds[1], &on
	}
	if t.Disabled && (interactiveKinds[n.Kind] || t.Button && n.Label == t.Label) {
		n.Enabled, n.Hittable = false, false
		if !interactiveKinds[n.Kind] { // the core lists a control that cannot be pressed as the text it is to a tap
			n.Type, n.Kind = roleKinds["button"][0], roleKinds["button"][1]
		}
	}
	if t.Focused && n.Editable != nil {
		n.Focused = &yes
	}
}

// node is an agent-device SnapshotNode.
type node struct {
	Selected    *bool  `json:"selected,omitempty"`
	Focused     *bool  `json:"focused,omitempty"`
	Checked     *bool  `json:"checked,omitempty"`
	Editable    *bool  `json:"editable,omitempty"`
	Password    *bool  `json:"password,omitempty"`
	Ref         string `json:"ref"`
	Type        string `json:"type"`
	Kind        string `json:"kind"`
	Label       string `json:"label,omitempty"`
	Identifier  string `json:"identifier,omitempty"`
	Value       string `json:"value,omitempty"`
	Placeholder string `json:"placeholder,omitempty"`
	Role        string `json:"role"`
	Rect        rect   `json:"rect"`
	Index       int    `json:"index"`
	Depth       int    `json:"depth"`
	Enabled     bool   `json:"enabled"`
	Hittable    bool   `json:"hittable"`
	center      [2]float64
}

// rect is a node's frame: its label's, or only the point a tap uses for a node that has no label.
type rect struct {
	X      float64 `json:"x"`
	Y      float64 `json:"y"`
	Width  float64 `json:"width"`
	Height float64 `json:"height"`
}

// roleKinds maps the core's row roles to the XCUI type and the normalized kind agent-device clients print.
var roleKinds = map[string][2]string{
	"button": {"Button", "button"},
	"field":  {"TextField", "text-field"},
	"text":   {"StaticText", "text"},
	"link":   {"Link", "link"},
	"switch": {"Switch", "switch"},
	"tab":    {"Tab", "tab"},
	"image":  {"Image", "image"},
}

// interactiveKinds are the kinds `snapshot -i` keeps.
var interactiveKinds = map[string]bool{"button": true, "text-field": true, "switch": true, "link": true, "tab": true}

// secureRow reports whether a row is a secure text field, marked as the core marks one: role field, with the secure field
// label in place of its own (the core leaves out its label, value and placeholder).
func secureRow(row *lookRow) bool {
	return row.Role == "field" && row.Label != nil && *row.Label == observe.SecureFieldLabel
}

// mapRows turns look rows into snapshot nodes and the generation of the frame they belong to. Keyboard keys are left out
// (as a default look does), and a secure field never carries a value.
func mapRows(rows []lookRow, interactiveOnly bool) ([]node, uint64) {
	nodes := make([]node, 0, len(rows))
	var gen uint64
	for i := range rows {
		row := &rows[i]
		ref, g, ok := splitCoreRef(row.Ref)
		if !ok || row.Keyboard {
			continue
		}
		gen = g
		kinds, known := roleKinds[row.Role]
		if !known {
			kinds = [2]string{"Other", "other"}
		}
		if interactiveOnly && !interactiveKinds[kinds[1]] {
			continue
		}
		n := node{Index: len(nodes), Ref: ref, Type: kinds[0], Kind: kinds[1], Role: row.Role, Depth: 1, Enabled: true, Hittable: true,
			center: row.Center, Rect: rect{X: row.Center[0], Y: row.Center[1]}}
		if row.Label != nil {
			n.Label = *row.Label
		} else if row.Description != "" {
			n.Label = row.Description
		}
		n.Placeholder = row.Placeholder
		switch {
		case secureRow(row):
			yes := true
			n.Type, n.Password, n.Editable, n.Placeholder = "SecureTextField", &yes, &yes, ""
		case row.Role == "field":
			yes := true
			n.Editable = &yes
			n.Value = row.Value
		default:
			n.Value = row.Value
		}
		if row.Selected {
			yes := true
			n.Selected = &yes
		}
		n.Checked = row.Checked
		nodes = append(nodes, n)
	}
	return nodes, gen
}

// displayText is the text a client prints for a node: an editable node's value first, any other node's label first.
func (n *node) displayText() string {
	first, second := n.Label, n.Value
	if n.Editable != nil && n.Password == nil {
		first, second = n.Value, n.Label
	}
	if first == "" {
		first = second
	}
	if first == "" {
		first = n.Placeholder
	}
	return first
}

// line is how a settled diff names a node; withRef adds its ref.
func (n *node) line(withRef bool) string {
	var b strings.Builder
	if withRef {
		b.WriteString("@" + n.Ref + " ")
	}
	b.WriteString("[" + n.Kind + "]")
	if text := n.displayText(); text != "" {
		b.WriteString(" " + strconv.Quote(text))
	}
	if n.Selected != nil {
		b.WriteString(" [selected]")
	}
	if n.Checked != nil {
		if *n.Checked {
			b.WriteString(" [checked]")
		} else {
			b.WriteString(" [unchecked]")
		}
	}
	return b.String()
}

const (
	maxDiffLines    = 80
	maxDiffRemovals = 8
	maxTail         = 20
)

// diffLine is one line of a settled diff.
type diffLine struct {
	Kind string `json:"kind"`
	Text string `json:"text"`
	Ref  string `json:"ref,omitempty"`
}

// tailEntry is an unchanged interactive node listed when the settle published no new interactive ref (a sheet closed).
type tailEntry struct {
	Ref   string `json:"ref"`
	Role  string `json:"role"`
	Label string `json:"label,omitempty"`
}

// settleDiff is the diff between the nodes before and after an action, by what a person reads (kind, text, state), counted
// like a multiset so a repeated label is matched once per copy.
type settleDiff struct {
	Summary   map[string]int `json:"summary"`
	Lines     []diffLine     `json:"lines"`
	tail      []tailEntry
	Truncated bool `json:"truncated,omitempty"`
}

func diffNodes(before, after []node) settleDiff {
	seen := map[string]int{}
	for i := range before {
		seen[before[i].line(false)]++
	}
	remaining := map[string]int{}
	for k, v := range seen {
		remaining[k] = v
	}
	var added []diffLine
	unchanged, newInteractive := 0, 0
	var tail []tailEntry
	for i := range after {
		n := &after[i]
		key := n.line(false)
		if remaining[key] > 0 {
			remaining[key]--
			unchanged++
			if interactiveKinds[n.Kind] && len(tail) < maxTail {
				tail = append(tail, tailEntry{Ref: n.Ref, Role: n.Kind, Label: n.displayText()})
			}
			continue
		}
		if interactiveKinds[n.Kind] {
			newInteractive++
		}
		added = append(added, diffLine{Kind: "added", Text: n.line(true), Ref: n.Ref})
	}
	var removed []diffLine
	removals := 0
	for i := range before {
		key := before[i].line(false)
		if remaining[key] > 0 {
			remaining[key]--
			removals++
			if len(removed) < maxDiffRemovals {
				removed = append(removed, diffLine{Kind: "removed", Text: key})
			}
		}
	}
	d := settleDiff{Summary: map[string]int{"additions": len(added), "removals": removals, "unchanged": unchanged}}
	d.Lines = append(append(make([]diffLine, 0, len(removed)+len(added)), removed...), added...)
	if removals > len(removed) || len(d.Lines) > maxDiffLines {
		d.Truncated = true
	}
	if len(d.Lines) > maxDiffLines {
		d.Lines = d.Lines[:maxDiffLines]
	}
	if newInteractive == 0 {
		d.tail = tail
	}
	return d
}

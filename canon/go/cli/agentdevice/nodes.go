package agentdevice

import (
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

// node is an agent-device SnapshotNode.
type node struct {
	Selected    *bool  `json:"selected,omitempty"`
	Checked     *bool  `json:"checked,omitempty"`
	Editable    *bool  `json:"editable,omitempty"`
	Password    *bool  `json:"password,omitempty"`
	Ref         string `json:"ref"`
	Type        string `json:"type"`
	Kind        string `json:"kind"`
	Label       string `json:"label,omitempty"`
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

// rect is a node's frame. The core's rows carry the centre a tap uses, not the frame: the rect is that point.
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

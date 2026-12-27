package observe

import (
	"cmp"
	"encoding/json"
	"math"
	"slices"
	"strconv"
	"strings"

	"frostline/domain/model"
)

// NodeID is an index within one accessibility tree.
type NodeID int32

// Node holds the accessibility fields used to summarize and match a tree.
type Node struct {
	Checked     *bool `json:"checked"`
	Visible     *bool `json:"vis"`
	Hit         *bool `json:"hit"`
	WindowIndex *int  `json:"wi"` // the window of a hosted process the node is in
	HostedIndex *int  `json:"hi"` // the node's index in its hosted process's own tree
	// Class and the strings after it are the guest's own words.
	Class       string `json:"cls"`
	Label       string `json:"label"`
	Text        string `json:"text"`
	Identifier  string `json:"id"`
	Synthetic   string `json:"synthetic"`
	Process     string `json:"process"`
	Role        string `json:"role"`
	Value       string `json:"value"`
	Placeholder string `json:"placeholder"`
	// OccludedBy names what covers a hosted node ("app"); only the full-tree read sets it.
	OccludedBy string `json:"-"`
	// Raw is the observer's own record of the node, as it wrote it (ui-tree prints every field of it).
	Raw            json.RawMessage `json:"-"`
	Frame          []float64       `json:"f"`
	Center         []float64       `json:"c"`
	ID             NodeID          `json:"i"`
	Parent         NodeID          `json:"p"`
	Depth          int32           `json:"d"`
	PID            int32           `json:"pid"` // the hosted process, for a hosted node
	Button         bool            `json:"button"`
	Field          bool            `json:"field"`
	Secure         bool            `json:"secure"`
	IsSecure       bool            `json:"isSecure"`
	Noninteractive bool            `json:"noint"`
	Disabled       bool            `json:"disabled"`
	Link           bool            `json:"link"`
	Occluded       bool            `json:"occluded"`
	Selected       bool            `json:"selected"`
	Heading        bool            `json:"heading"`
	Header         bool            `json:"header"`
	Keyboard       bool            `json:"keyboard"`
}

// LabelRow is the visible label and geometry returned by a text look.
type LabelRow struct {
	Width      *PyFloat  `json:"w,omitempty"`
	Height     *PyFloat  `json:"h,omitempty"`
	Label      string    `json:"label"`
	Role       string    `json:"role"`
	Identifier string    `json:"id,omitempty"`
	Process    string    `json:"process,omitempty"`
	Frame      []PyFloat `json:"frame,omitempty"`
	X          PyFloat   `json:"x"`
	Y          PyFloat   `json:"y"`
	Button     bool      `json:"button"`
}

// HiddenNode describes a node that could not be shown as a label.
type HiddenNode struct {
	Class   string    `json:"cls,omitempty"`
	Reason  string    `json:"reason"`
	Visible *bool     `json:"vis,omitempty"`
	Center  []float64 `json:"c,omitempty"`
	Frame   []float64 `json:"f,omitempty"`
	ID      NodeID    `json:"i"`
	Parent  NodeID    `json:"p"`
}

// Reasons a node was normalized or skipped while its tree was validated.
const (
	SkipMalformed       = "malformed"
	SkipCoordinateRange = "coordinate-range"
	SkipCenterArity     = "center-arity"
	SkipFrameArity      = "frame-arity"
)

// SkippedNode records a node that validation could not keep as sent. Dropped
// is true when the node is not in the tree; otherwise it was normalized.
type SkippedNode struct {
	Reason  string
	Index   int
	ID      NodeID
	Dropped bool
}

// SystemAlert describes an alert overlay without using its content as authority.
type SystemAlert struct {
	Title   string   `json:"title"`
	Message string   `json:"message"`
	Buttons []string `json:"buttons"`
	Serial  uint64   `json:"serial"`
}

// FaceIDSheet is the program that draws Face ID's sheet.
const FaceIDSheet = "com.apple.LocalAuthenticationUIService"

// SystemSheet is a sheet of iOS's own above the app, drawn by a program of the runtime: what a person sees and touches, whatever the app shows.
type SystemSheet struct {
	Name    string `json:"name"`
	Service string `json:"service"`
	PID     int    `json:"-"` // the program's, whose labels nothing of the app covers
}

// LabelSummary reports visible labels and why the remaining nodes were omitted.
type LabelSummary struct {
	SystemAlert *SystemAlert   `json:"system_alert,omitempty"`
	SystemSheet *SystemSheet   `json:"system_sheet,omitempty"`
	Hidden      map[string]int `json:"nodes_hidden,omitempty"`
	Labels      []LabelRow     `json:"labels"`
	Examples    []HiddenNode   `json:"nodes,omitempty"`
	LabelCount  int            `json:"labels_total"`
	NodeCount   int            `json:"nodes_total"`
	// Skipped counts the nodes validation dropped; it is absent when none were.
	Skipped int `json:"nodes_skipped,omitempty"`
}

// LabelOptions carries host interface dimensions and the requested label limit.
// Limit is nil when the caller asked to see all labels.
type LabelOptions struct {
	Limit         *int
	Width, Height int
	Orientation   model.Orientation
	Verbose       bool
	// Raw lists every named node as the tree has it. The default drops what is not on the screen the person sees or is noise:
	// views covered by a sheet or another view (the tree's hit test says so), keyboard keys, text that is only an identifier, and a
	// second entry for the same text in the same place.
	Raw bool
}

const labelSampleLimit = 50

type labelKey struct {
	name string
	x, y int
}

type labelEntry struct {
	key labelKey
	row LabelRow
}

// SummarizeLabels filters and orders AX labels. If the output is limited,
// controls in bars and system alerts retain priority over other labels.
func SummarizeLabels(nodes []Node, opts LabelOptions) LabelSummary {
	width, height := opts.Width, opts.Height
	if opts.Orientation == model.LandscapeRight || opts.Orientation == model.LandscapeLeft {
		width, height = height, width
	}
	out := LabelSummary{Labels: make([]LabelRow, 0), Hidden: make(map[string]int), NodeCount: len(nodes)}
	inBar := make(map[NodeID]bool)
	controls := make(map[labelKey]bool)
	seen := make(map[labelKey]bool)
	rows := make([]labelEntry, 0, len(nodes))
	children := childIndex(nodes)
	sampleLimit := labelSampleLimit
	if opts.Limit != nil {
		sampleLimit = max(0, *opts.Limit)
	}
	for i := range nodes {
		node := orientLabelNode(&nodes[i], opts)
		if node.Label == "" && node.Text == "" && node.Identifier != "" && kindRole(&node) == "button" {
			node.Label = descendantText(nodes, children, node.ID, node.Identifier)
		}
		bar := inBar[node.Parent] || containsAny(node.Class, "NavigationBar", "TabBar", "Toolbar", "ToolBar", "AlertController")
		inBar[node.ID] = bar
		control := isBarControl(node.Class) || node.Button && (bar || node.Synthetic == "system-alert")
		key, reason := labelCandidate(&node, width, height)
		if reason == "" && !opts.Raw {
			reason = noiseReason(&node)
		}
		if reason == "" {
			controls[key] = controls[key] || control
			if seen[key] {
				reason = "duplicate"
			}
		}
		if reason != "" {
			out.Hidden[reason]++
			if len(out.Examples) < sampleLimit {
				out.Examples = append(out.Examples, HiddenNode{Class: node.Class, Reason: reason, ID: node.ID, Parent: node.Parent,
					Center: slices.Clone(node.Center), Frame: slices.Clone(node.Frame), Visible: copyVisible(node.Visible)})
			}
			continue
		}
		seen[key] = true
		rows = append(rows, labelEntry{key: key, row: makeLabelRow(&node, key.name, opts.Verbose)})
	}

	if !opts.Raw {
		rows = dropNested(rows, out.Hidden)
	}
	slices.SortStableFunc(rows, func(a, b labelEntry) int {
		if rank := cmp.Compare(math.RoundToEven(float64(a.row.Y)/8), math.RoundToEven(float64(b.row.Y)/8)); rank != 0 {
			return rank
		}
		return cmp.Compare(a.row.X, b.row.X)
	})
	out.LabelCount = len(rows)
	if len(rows) != 0 {
		out.Examples = nil
	}
	return selectLabels(&out, rows, controls, opts.Limit)
}

// childIndex maps a node to its children, in tree order.
func childIndex(nodes []Node) map[NodeID][]int {
	children := make(map[NodeID][]int, len(nodes))
	for i := range nodes {
		children[nodes[i].Parent] = append(children[nodes[i].Parent], i)
	}
	return children
}

// descendantText names a button that has only an identifier the way the Mac's accessibility does: the visible texts inside it, in
// tree order, joined by ", " (a share sheet's action row is "Save to Files", not its identifier actionGroupCell). Images and controls
// inside it do not count. The identifier stays in the row's own field, so --id still finds it.
func descendantText(nodes []Node, children map[NodeID][]int, id NodeID, identifier string) string {
	var parts []string
	var walk func(NodeID, int)
	walk = func(parent NodeID, depth int) {
		if depth > 32 {
			return
		}
		for _, i := range children[parent] {
			n := &nodes[i]
			if n.ID == parent || n.Visible != nil && !*n.Visible {
				continue
			}
			name := cmp.Or(n.Label, n.Text)
			if name != "" && name != identifier && kindRole(n) == "text" && !strings.Contains(n.Class, "Image") {
				parts = append(parts, name)
			}
			walk(n.ID, depth+1)
		}
	}
	walk(id, 0)
	return strings.Join(parts, ", ")
}

// orientLabelNode keeps source coordinates immutable while placing display
// points in the caller's interface orientation.
func orientLabelNode(source *Node, opts LabelOptions) Node {
	node := *source
	if opts.Orientation == model.Portrait || !opts.Orientation.Valid() {
		return node
	}
	width, height := float64(opts.Width), float64(opts.Height)
	if len(source.Center) == 2 {
		x, y := source.Center[0], source.Center[1]
		switch opts.Orientation {
		case model.Portrait:
		case model.UpsideDown:
			node.Center = []float64{width - x, height - y}
		case model.LandscapeRight:
			node.Center = []float64{y, width - x}
		case model.LandscapeLeft:
			node.Center = []float64{height - y, x}
		}
	}
	if len(source.Frame) == 4 {
		x, y, w, h := source.Frame[0], source.Frame[1], source.Frame[2], source.Frame[3]
		switch opts.Orientation {
		case model.Portrait:
		case model.UpsideDown:
			node.Frame = []float64{width - x - w, height - y - h, w, h}
		case model.LandscapeRight:
			node.Frame = []float64{y, width - x - w, h, w}
		case model.LandscapeLeft:
			node.Frame = []float64{height - y - h, x, h, w}
		}
	}
	return node
}

func labelCandidate(n *Node, width, height int) (labelKey, string) {
	name := n.Label
	if name == "" {
		name = n.Text
	}
	if name == "" {
		name = n.Identifier
	}
	switch {
	case n.Visible != nil && !*n.Visible:
		if n.Occluded {
			return labelKey{}, "occluded"
		}
		return labelKey{}, "not_visible"
	case name == "":
		return labelKey{}, "unlabelled"
	case len(n.Center) != 2:
		return labelKey{}, "no_center"
	}
	x, y := n.Center[0], n.Center[1]
	if !(x >= 0 && y >= 0 && x <= float64(width) && y <= float64(height)) {
		return labelKey{}, "offscreen"
	}
	return labelKey{name: name, x: int(x), y: int(y)}, ""
}

func makeLabelRow(n *Node, name string, verbose bool) LabelRow {
	row := LabelRow{Label: truncateLabel(name), X: PyFloat(roundPoint(n.Center[0])), Y: PyFloat(roundPoint(n.Center[1])),
		Button: n.Button, Role: nodeRole(n)}
	if n.Secure || n.IsSecure {
		row.Label = "<secure field>"
	} else if n.Identifier != "" {
		row.Identifier = truncateLabel(n.Identifier)
	}
	if len(n.Frame) == 4 {
		row.Frame = make([]PyFloat, 4)
		for i, coordinate := range n.Frame {
			row.Frame[i] = PyFloat(roundPoint(coordinate))
		}
		row.Width, row.Height = &row.Frame[2], &row.Frame[3]
	}
	if verbose && n.Synthetic == "hosted" {
		row.Process = n.Process
	}
	return row
}

func selectLabels(out *LabelSummary, rows []labelEntry, controls map[labelKey]bool, limit *int) LabelSummary {
	take := len(rows)
	if limit != nil && take > *limit {
		take = max(0, *limit)
		out.Hidden["over_limit"] = len(rows) - take
	}
	priority := 0
	if take != len(rows) {
		for i := range rows {
			if controls[rows[i].key] {
				priority++
			}
		}
	}
	priority = min(priority, take)
	ordinary := take - priority
	for i := range rows {
		entry := &rows[i]
		switch {
		case take == len(rows):
			out.Labels = append(out.Labels, entry.row)
		case controls[entry.key] && priority > 0:
			out.Labels = append(out.Labels, entry.row)
			priority--
		case !controls[entry.key] && ordinary > 0:
			out.Labels = append(out.Labels, entry.row)
			ordinary--
		}
	}
	return *out
}

// roundPoint rounds the exact decimal value of v to one place, as Python's
// round(v, 1) does. Rounding v*10 would round the binary product instead.
func roundPoint(v float64) float64 {
	rounded, err := strconv.ParseFloat(strconv.FormatFloat(v, 'f', 1, 64), 64)
	if err != nil {
		return v
	}
	return rounded
}

func truncateLabel(s string) string {
	const maxRunes = 120
	count := 0
	for i := range s {
		if count == maxRunes {
			return s[:i]
		}
		count++
	}
	return s
}

func containsAny(s string, parts ...string) bool {
	return slices.ContainsFunc(parts, func(part string) bool { return strings.Contains(s, part) })
}

func isBarControl(s string) bool {
	return containsAny(s, "TabButton", "ToolbarButton", "BarButton", "AlertAction")
}

func nodeRole(n *Node) string {
	if n.Noninteractive || n.Disabled || n.Hit != nil && !*n.Hit {
		return "text"
	}
	return kindRole(n)
}

// kindRole is what the node is, whether or not it can be pressed now: a disabled button is still a button.
func kindRole(n *Node) string {
	switch {
	case n.Field || n.Secure || n.IsSecure || containsAny(n.Class, "TextField", "TextView", "SearchField", "SecureText"):
		return "field"
	case strings.HasSuffix(n.Class, "Label") && !n.Button:
		return "text"
	case containsAny(n.Class, "Switch", "Toggle"):
		return "switch"
	case strings.Contains(n.Class, "Tab") && containsAny(n.Class, "Button", "Item") || n.Role == "tab":
		return "tab"
	case n.Link:
		return "link"
	case n.Button || isBarControl(n.Class) || containsAny(n.Class, "Button", "Slider", "Stepper", "Segment", "Link", "Control"):
		return "button"
	default:
		return "text"
	}
}

func copyVisible(visible *bool) *bool {
	if visible == nil {
		return nil
	}
	value := *visible
	return &value
}

// Covered is look's rule for a node another view covers: the tree's hit test at the node's centre reached another view (a sheet or
// an overlay is above it; text drawn outside its parent edges fails the chain too and reads covered). A node the hit test was not
// asked about is not covered. The default look and --expect-gone leave a covered node out.
func Covered(n *Node) bool {
	return n.Hit != nil && !*n.Hit && n.Synthetic == "" && !strings.Contains(n.Class, "StatusBar")
}

// noiseReason says why a labelled, visible node is left out of the default look, or "".
func noiseReason(n *Node) string {
	switch {
	case n.Keyboard || containsAny(n.Class, "KBKey", "KeyboardLayout"):
		return "keyboard_key"
	case Covered(n):
		return "covered"
	case n.Label == "" && n.Text == "" && n.Identifier != "" && kindRole(n) == "text":
		return "identifier_only"
	}
	return ""
}

// dropNested removes a second entry for the same text where the first holds its centre: a text and the cell that carries it, a button
// and the image inside it. The one kept is the one that does something (a button, a field, a link), else the first in tree order.
// They are counted as "repeated", not "duplicate": a duplicate (the same text at the same point) is dropped by --raw too, a repeat is
// only dropped by the default look, so the note says so.
func dropNested(rows []labelEntry, hidden map[string]int) []labelEntry {
	byName := make(map[string][]int)
	for i := range rows {
		byName[rows[i].row.Label] = append(byName[rows[i].row.Label], i)
	}
	drop := make(map[int]bool)
	for _, group := range byName {
		for ai, a := range group {
			for _, b := range group[ai+1:] {
				if drop[a] || drop[b] || !holds(&rows[a].row, &rows[b].row) && !holds(&rows[b].row, &rows[a].row) {
					continue
				}
				if rank(&rows[b].row) > rank(&rows[a].row) {
					drop[a] = true
				} else {
					drop[b] = true
				}
			}
		}
	}
	if len(drop) == 0 {
		return rows
	}
	kept := make([]labelEntry, 0, len(rows)-len(drop))
	for i := range rows {
		if !drop[i] {
			kept = append(kept, rows[i])
		}
	}
	hidden["repeated"] += len(drop)
	return kept
}

// holds says a's frame contains b's centre (within a point).
func holds(a, b *LabelRow) bool {
	if len(a.Frame) != 4 {
		return false
	}
	x, y := float64(b.X), float64(b.Y)
	return x >= float64(a.Frame[0])-1 && x <= float64(a.Frame[0]+a.Frame[2])+1 && y >= float64(a.Frame[1])-1 && y <= float64(a.Frame[1]+a.Frame[3])+1
}

func rank(r *LabelRow) int {
	if r.Role == "text" {
		return 0
	}
	return 1
}

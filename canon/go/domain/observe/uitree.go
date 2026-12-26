package observe

import (
	"encoding/json"
	"fmt"
	"math"
	"slices"
	"unicode/utf8"

	"frostline/domain/nextstep"
)

// What `ui-tree` prints besides the nodes themselves: the short rows (--compact), the readable rows (--text and a terminal),
// and what changed since the previous read (--diff). All of it is Python's (frostline_core.compact and tree_diff,
// frostline_human.tree_label_order and r_tree), kept row for row.

// Round rounds v to places decimal digits as Python's round does.
func Round(v float64, places int) float64 { return roundPlaces(v, places) }

// nodeName is the name a caller reads a node by: its label, else its text, else its identifier.
func nodeName(n *Node) string {
	switch {
	case n.Label != "":
		return n.Label
	case n.Text != "":
		return n.Text
	}
	return n.Identifier
}

// CompactRow is one visible node in --compact: its name, centre, frame and whether it is a button. A node the hit pass found
// not hittable also says what receives a touch in its place; a hosted node says where it comes from.
type CompactRow struct {
	Hit       *bool           `json:"hit,omitempty"`
	HitBy     json.RawMessage `json:"hit_by,omitempty"`
	HitByCls  json.RawMessage `json:"hit_by_cls,omitempty"`
	Label     string          `json:"label"`
	Synthetic string          `json:"synthetic,omitempty"`
	Process   string          `json:"process,omitempty"`
	C         []float64       `json:"c"`
	F         []float64       `json:"f"`
	I         NodeID          `json:"i"`
	Button    bool            `json:"button"`
}

// hitFields are the keys the hit pass adds to a node, read from the observer's own record.
type hitFields struct {
	Hit      *bool           `json:"hit"`
	HitBy    json.RawMessage `json:"hit_by"`
	HitByCls json.RawMessage `json:"hit_by_cls"`
}

// Compact lists the visible, named nodes as short rows, in tree order. Callers sort them with LabelOrder.
func Compact(nodes []Node) []CompactRow {
	rows := make([]CompactRow, 0, len(nodes))
	for i := range nodes {
		n := &nodes[i]
		name := nodeName(n)
		if n.Visible == nil || !*n.Visible || name == "" {
			continue
		}
		row := CompactRow{I: n.ID, Label: name, C: n.Center, F: n.Frame, Button: n.Button, Synthetic: n.Synthetic, Process: n.Process}
		if n.Hit != nil && !*n.Hit {
			var hit hitFields
			if json.Unmarshal(n.Raw, &hit) == nil {
				row.Hit, row.HitBy, row.HitByCls = hit.Hit, hit.HitBy, hit.HitByCls
			}
		}
		rows = append(rows, row)
	}
	return rows
}

// readingKey orders rows in reading order in interface points, matching look's 8-point rows: the row of the centre's y, then x.
func readingKey(centre []float64) (row, column float64, none bool) {
	if len(centre) < 2 {
		return 0, 0, true
	}
	return math.RoundToEven(roundPlaces(centre[1], 1) / 8), roundPlaces(centre[0], 1), false
}

// sortReadingOrder sorts rows in reading order, keeping the order of rows that tie (Python's sorted); a row with no centre
// goes last.
func sortReadingOrder[T any](rows []T, centre func(*T) []float64) {
	slices.SortStableFunc(rows, func(a, b T) int {
		ar, ac, an := readingKey(centre(&a))
		br, bc, bn := readingKey(centre(&b))
		switch {
		case an || bn:
			return cmpBool(an, bn)
		case ar != br:
			return cmpFloat(ar, br)
		}
		return cmpFloat(ac, bc)
	})
}

func cmpBool(a, b bool) int {
	switch {
	case a == b:
		return 0
	case a:
		return 1
	}
	return -1
}

// SortCompact puts compact rows in reading order.
func SortCompact(rows []CompactRow) {
	sortReadingOrder(rows, func(r *CompactRow) []float64 { return r.C })
}

// Rows are the readable lines of a tree: the head, the cut words when the read was cut, then up to sixty rows of name, button
// mark and tap centre, in reading order. A control and its label at one point appear once. Names are made safe for a terminal.
func Rows(nodes []Node, cutNote string, cutNext nextstep.Said) []string {
	sorted := slices.Clone(nodes)
	sortReadingOrder(sorted, func(n *Node) []float64 { return n.Center })
	type seen struct {
		name string
		x, y int
	}
	rows := make([]string, 0, len(sorted))
	done := map[seen]bool{}
	for i := range sorted {
		n := &sorted[i]
		name := nodeName(n)
		if name == "" || n.Visible != nil && !*n.Visible {
			continue
		}
		x, y := 0, 0
		if len(n.Center) >= 2 {
			x, y = int(n.Center[0]), int(n.Center[1])
		}
		key := seen{name, x, y}
		if done[key] {
			continue
		}
		done[key] = true
		mark := ""
		if n.Button {
			mark = "button"
		}
		shown := TerminalText(name)
		if utf8.RuneCountInString(shown) > 34 {
			shown = string([]rune(shown)[:34])
		}
		rows = append(rows, fmt.Sprintf("  %-34s %-6s %d,%d", shown, mark, x, y))
	}
	lines := []string{fmt.Sprintf("%d labelled elements on screen  (tap one: frostline tap \"NAME\"; all: --json)", len(rows))}
	if cutNote != "" {
		lines = append(lines, "  "+cutNote)
		lines = append(lines, cutNext.Lines()...)
	}
	lines = append(lines, rows[:min(len(rows), 60)]...)
	if len(rows) > 60 {
		lines = append(lines, fmt.Sprintf("  ... %d more (--json for all)", len(rows)-60))
	}
	return lines
}

// DiffRow is a node in --diff: what it is called, where, and its observer index.
type DiffRow struct {
	Was   []float64 `json:"was,omitempty"`
	Label string    `json:"label"`
	Class *string   `json:"cls"`
	F     []float64 `json:"f"`
	C     []float64 `json:"c"`
	I     NodeID    `json:"i"`
}

// TreeDiff is what changed between two reads of the visible, named nodes.
type TreeDiff struct {
	Added   []DiffRow `json:"added"`
	Removed []DiffRow `json:"removed"`
	Changed []DiffRow `json:"changed"`
	Same    int       `json:"same"`
}

type diffKey struct {
	name, class string
	n           int
}

// keyedNodes keys the diff rows of the visible, named nodes by (name, class, occurrence) and keeps their order.
func keyedNodes(nodes []Node) ([]diffKey, map[diffKey]DiffRow) {
	var order []diffKey
	byKey := map[diffKey]DiffRow{}
	count := map[[2]string]int{}
	for i := range nodes {
		n := &nodes[i]
		name := nodeName(n)
		if n.Visible == nil || !*n.Visible || name == "" {
			continue
		}
		base := [2]string{name, n.Class}
		k := diffKey{name, n.Class, count[base]}
		count[base]++
		order = append(order, k)
		byKey[k] = slim(n)
	}
	return order, byKey
}

func slim(n *Node) DiffRow {
	var class *string
	if n.Class != "" {
		class = &n.Class
	}
	return DiffRow{Label: nodeName(n), Class: class, F: n.Frame, C: n.Center, I: n.ID}
}

// Diff lists the nodes added, removed and moved or resized by more than one point (the same node is the one with the same
// name, class and occurrence), and how many stayed.
func Diff(prev, cur []Node) TreeDiff {
	aOrder, a := keyedNodes(prev)
	bOrder, b := keyedNodes(cur)
	out := TreeDiff{Added: []DiffRow{}, Removed: []DiffRow{}, Changed: []DiffRow{}}
	for _, k := range bOrder {
		if _, ok := a[k]; !ok {
			out.Added = append(out.Added, b[k])
		}
	}
	for _, k := range aOrder {
		if _, ok := b[k]; !ok {
			out.Removed = append(out.Removed, a[k])
		}
	}
	kept := 0
	for _, k := range bOrder {
		before, ok := a[k]
		if !ok {
			continue
		}
		kept++
		fa, fb := before.F, b[k].F
		if len(fa) == 0 {
			fa = []float64{0, 0, 0, 0}
		}
		if len(fb) == 0 {
			fb = []float64{0, 0, 0, 0}
		}
		for j := range min(len(fa), len(fb)) {
			if math.Abs(fa[j]-fb[j]) > 1 {
				row := b[k]
				row.Was = fa
				out.Changed = append(out.Changed, row)
				break
			}
		}
	}
	out.Same = kept - len(out.Changed)
	return out
}

// Package control finds the switch, slider, stepper or picker wheels that a label means, in the accessibility tree, and says how a finger
// brings one to a value: which touch is next, given what the tree says now. Nothing here touches a device.
package control

import (
	"math"
	"slices"
	"strconv"
	"strings"

	"frostline/domain/observe"
)

// Kind is what a control is.
type Kind string

// The controls that take a value.
const (
	Switch  Kind = "switch"
	Slider  Kind = "slider"
	Stepper Kind = "stepper"
	Wheels  Kind = "picker"
)

// Control is one of them as the tree shows it now.
type Control struct {
	Kind   Kind
	Value  string     // a slider's, a switch's or a stepper's own words
	Wheels []Wheel    // a picker's, from the left
	Frame  [4]float64 // x, y, width, height
	Point  [2]float64 // where a tap takes it
	Thumb  float64    // the middle of a slider's thumb, from the left of the screen; 0 when the tree does not show it
	Width  float64    // of that thumb
	In     int        // the wheel that the label is in, or -1
}

// Wheel is one column of a picker.
type Wheel struct {
	Value string
	Rows  []Row
	Frame [4]float64
	Pitch float64 // from one row to the next, in points of a finger's way
	Whole bool    // Rows are all that it has
	in    observe.NodeID
}

// Row is one row that the tree names, and how many rows it stands below the chosen one.
type Row struct {
	Names []string
	Off   int
}

const (
	nodesMost   = 20_000 // of a tree that the app fills
	thumbWidth  = 37.0   // of iOS 26 and later, when the tree does not show one
	pitchNormal = 32.0
)

func frame(n *observe.Node) ([4]float64, bool) {
	if len(n.Frame) != 4 || !(n.Frame[2] > 0) || !(n.Frame[3] > 0) {
		return [4]float64{}, false
	}
	return [4]float64(n.Frame), true
}

func middle(f [4]float64) (x, y float64) { return f[0] + f[2]/2, f[1] + f[3]/2 }

func holds(f [4]float64, x, y float64) bool {
	return x >= f[0] && x <= f[0]+f[2] && y >= f[1] && y <= f[1]+f[3]
}

func kindOf(n *observe.Node) Kind {
	switch class := n.Class; {
	case class == "UISlider" || strings.HasSuffix(class, ".UISlider"):
		return Slider
	case class == "UIStepper":
		return Stepper
	case class == "UISwitch":
		return Switch
	case class == "UIPickerView" || class == "UIDatePicker" || strings.Contains(class, "UIKitPicker") || strings.HasPrefix(class, "_UIDatePicker"):
		return Wheels
	case class == "SwiftUI.AccessibilityNode" && (n.Value == "0" || n.Value == "1") && !n.Field: // a SwiftUI toggle
		return Switch
	}
	return ""
}

// Find is the control that node i stands for: itself, what it is inside of, or the one that it is the label of, which stands beside it in its row.
func Find(nodes []observe.Node, i int) (Control, bool) {
	if i < 0 || i >= len(nodes) || len(nodes) > nodesMost {
		return Control{}, false
	}
	wheels := components(nodes)
	if kindOf(&nodes[i]) != "" {
		return read(nodes, i, wheels)
	}
	f, ok := frame(&nodes[i])
	if !ok {
		return Control{}, false
	}
	x, y := middle(f)
	best, near, readable := -1, math.Inf(1), false
	for k := range nodes {
		kind := kindOf(&nodes[k])
		if kind == "" {
			continue
		}
		g, framed := frame(&nodes[k])
		if !framed {
			continue
		}
		away := math.Inf(1)
		switch {
		case holds(g, x, y):
			away = 0
		case y >= g[1] && y <= g[1]+g[3] && g[0] >= x: // beside it, to the right
			away = 1 + g[0] - (f[0] + f[2])
		}
		if away < near || away == near && !readable && !math.IsInf(away, 1) { // one that says nothing may hold one that does
			_, says := read(nodes, k, wheels)
			if away < near || says {
				best, near, readable = k, away, says
			}
		}
	}
	if best < 0 {
		return Control{}, false
	}
	c, ok := read(nodes, best, wheels)
	for w := range c.Wheels {
		if holds(c.Wheels[w].Frame, x, y) {
			c.In = w
		}
	}
	return c, ok
}

func read(nodes []observe.Node, i int, wheels []Wheel) (Control, bool) {
	n := &nodes[i]
	f, ok := frame(n)
	if !ok {
		return Control{}, false
	}
	c := Control{Kind: kindOf(n), Value: n.Value, Frame: f, In: -1}
	c.Point[0], c.Point[1] = middle(f)
	if len(n.Center) == 2 {
		c.Point = [2]float64(n.Center)
	}
	switch c.Kind {
	case Slider:
		c.Thumb, c.Width = thumb(nodes, f)
	case Wheels:
		for _, w := range wheels {
			if x, y := middle(w.Frame); holds(f, x, y) {
				c.Wheels = append(c.Wheels, w)
			}
		}
		if len(c.Wheels) == 0 { // a date picker that is a button: it opens a calendar
			return Control{}, false
		}
	case Stepper, Switch:
	}
	return c, true
}

// thumb is the middle and the width of what slides in the track f.
func thumb(nodes []observe.Node, f [4]float64) (at, width float64) {
	for i := range nodes {
		if !strings.Contains(nodes[i].Class, "LiquidLens") {
			continue
		}
		if g, ok := frame(&nodes[i]); ok && g[2] < f[2]/2 {
			if x, y := middle(g); holds(f, x, y) {
				return x, g[2]
			}
		}
	}
	return 0, thumbWidth
}

// components are all wheels on the screen, from the left.
func components(nodes []observe.Node) []Wheel {
	out := []Wheel{}
	for i := range nodes {
		f, ok := frame(&nodes[i])
		if !ok || nodes[i].Class != "UIAccessibilityPickerComponent" || len(out) >= 16 {
			continue
		}
		w := Wheel{Value: nodes[i].Value, Frame: f, Pitch: pitchNormal, in: nodes[i].Parent}
		w.Rows = rows(nodes, &w)
		out = append(out, w)
	}
	slices.SortFunc(out, func(a, b Wheel) int { return int(math.Copysign(1, a.Frame[0]-b.Frame[0])) })
	return out
}

type placed struct {
	names []string
	y     float64
}

// rows are the rows of w that the tree names. A picker of an app lists all its rows flat, each a cell element with its text below it; a date
// picker shows only what stands on the drum, whose rows lie closer to each other towards its ends, so there the order counts.
func rows(nodes []observe.Node, w *Wheel) []Row {
	flat := cells(nodes, w)
	w.Whole = len(flat) != 0
	if !w.Whole {
		flat = drum(nodes, w)
	}
	slices.SortFunc(flat, func(a, b placed) int {
		switch {
		case a.y < b.y:
			return -1
		case a.y > b.y:
			return 1
		}
		return 0
	})
	_, y := middle(w.Frame)
	chosen := -1
	for i := range flat {
		if slices.Contains(flat[i].names, w.Value) && (chosen < 0 || math.Abs(flat[i].y-y) < math.Abs(flat[chosen].y-y)) {
			chosen = i
		}
	}
	if chosen < 0 {
		return nil
	}
	out := make([]Row, len(flat))
	for i := range flat {
		out[i] = Row{Names: flat[i].names, Off: i - chosen}
	}
	return out
}

// cells are the rows that the app's picker lists, by where they would stand if the drum were flat.
func cells(nodes []observe.Node, w *Wheel) []placed {
	x, _ := middle(w.Frame)
	out := []placed{}
	at := map[observe.NodeID]int{}
	own := map[observe.NodeID]bool{w.in: true} // what is in the same picker: parents come first in the tree
	for i := range nodes {
		n := &nodes[i]
		if !own[n.Parent] {
			continue
		}
		own[n.ID] = true
		if n.Class == "UITableViewCellAccessibilityElement" {
			f, ok := frame(n)
			if !ok || x < f[0] || x > f[0]+f[2] {
				continue
			}
			_, y := middle(f)
			k := slices.IndexFunc(out, func(p placed) bool { return math.Abs(p.y-y) < 1 })
			if k < 0 {
				k = len(out)
				out = append(out, placed{y: y})
				if k == 1 && math.Abs(out[1].y-out[0].y) > 8 {
					w.Pitch = math.Abs(out[1].y - out[0].y)
				}
			}
			at[n.ID] = k
			continue
		}
		if k, in := at[n.Parent]; in {
			at[n.ID] = k
			if n.Label != "" && !slices.Contains(out[k].names, n.Label) {
				out[k].names = append(out[k].names, n.Label)
			}
		}
	}
	if !slices.ContainsFunc(out, func(p placed) bool { return slices.Contains(p.names, w.Value) }) {
		return nil // it is another picker's list, in the same column
	}
	return out
}

func drum(nodes []observe.Node, w *Wheel) []placed {
	out := []placed{}
	own := map[observe.NodeID]bool{w.in: true}
	for i := range nodes {
		n := &nodes[i]
		if !own[n.Parent] {
			continue
		}
		own[n.ID] = true
		f, ok := frame(n)
		// A row has words and no value: a scroll bar has one. The drum keeps rows of an earlier turn, a few points off and not visible.
		if !ok || n.Label == "" || n.Value != "" || f[3] > 40 || n.Visible == nil || !*n.Visible {
			continue
		}
		x, y := middle(f)
		if !holds(w.Frame, x, y) {
			continue
		}
		k := slices.IndexFunc(out, func(p placed) bool { return math.Abs(p.y-y) < 3 })
		if k < 0 {
			k = len(out)
			out = append(out, placed{y: y})
		}
		if !slices.Contains(out[k].names, n.Label) {
			out[k].names = append(out[k].names, n.Label)
		}
	}
	return out
}

// Means says that text, one of a control's own, is what want asks for: the same words, the same number ("8" of "8 o'clock"), or words of it
// that stand by themselves ("Jan 16" of "Sat, Jan 16").
func Means(text, want string) bool {
	text, want = strings.ToLower(strings.Join(strings.Fields(text), " ")), strings.ToLower(strings.Join(strings.Fields(want), " "))
	if want == "" {
		return false
	}
	if text == want {
		return true
	}
	if a, err := strconv.Atoi(want); err == nil {
		b, ok := number(text)
		return ok && float64(a) == b
	}
	head, tail, found := strings.Cut(" "+text+" ", want)
	return found && !letter(head[len(head)-1]) && !letter(tail[0])
}

func letter(b byte) bool {
	return b >= 'a' && b <= 'z' || b >= '0' && b <= '9' || b >= 0x80
}

// number is the number that text begins with, as the app's region writes it: "12.5", "12,5 %", "1,000" and "1.234,5" are all numbers.
func number(text string) (float64, bool) {
	end := 0
	for end < len(text) && (text[end] >= '0' && text[end] <= '9' || text[end] == '.' || text[end] == ',' || end == 0 && text[end] == '-') {
		end++
	}
	digits, ok := plain(strings.TrimRight(text[:end], ".,"))
	if !ok {
		return 0, false
	}
	v, err := strconv.ParseFloat(digits, 64)
	return v, err == nil
}

// amount is a number that is all of text, apart from a percent sign.
func amount(text string) (float64, bool) {
	text = strings.TrimSpace(strings.TrimSuffix(strings.TrimSpace(text), "%"))
	if text == "" || strings.Trim(text, "-0123456789.,") != "" || strings.Contains(text[1:], "-") || strings.ContainsAny(text[len(text)-1:], ".,") {
		return 0, false
	}
	return number(text)
}

// plain is digits with a point for the decimals and nothing between the thousands. One comma with three digits after it stands between
// thousands ("1,000"), one point is always the decimals' ("1.000"): a region that writes them the other way round cannot be told from here.
func plain(digits string) (string, bool) {
	dot, comma := strings.LastIndexByte(digits, '.'), strings.LastIndexByte(digits, ',')
	if comma < 0 && strings.Count(digits, ".") < 2 {
		return digits, true
	}
	whole, rest, thousands := digits, "", ","
	switch {
	case dot >= 0 && comma >= 0: // the later one is the decimals'
		at := max(dot, comma)
		whole, rest = digits[:at], "."+digits[at+1:]
		if comma > dot {
			thousands = "."
		}
	case comma < 0:
		thousands = "."
	case strings.Count(digits, ",") == 1 && !grouped(digits, ","):
		return strings.Replace(digits, ",", ".", 1), true
	}
	if strings.Contains(whole, thousands) && !grouped(whole, thousands) {
		return "", false
	}
	return strings.ReplaceAll(whole, thousands, "") + rest, true
}

// grouped reports whether digits are in groups as thousands are: three in the last one, two or three in those between.
func grouped(digits, by string) bool {
	groups := strings.Split(strings.TrimPrefix(digits, "-"), by)
	last := len(groups) - 1
	for i, g := range groups {
		if strings.Trim(g, "0123456789") != "" || i == 0 && (g == "" || len(g) > 3 || g[0] == '0') || i == last && len(g) != 3 || i > 0 && i < last && len(g) != 2 && len(g) != 3 {
			return false
		}
	}
	return last > 0
}

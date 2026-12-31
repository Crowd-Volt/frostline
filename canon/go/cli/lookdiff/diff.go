package lookdiff

import (
	"bytes"
	"sort"
	"strconv"

	"frostline/schema"
)

const (
	// Cell is the size in points of the grid the changed regions are found on.
	Cell = 16
	// Step is the stride of the comparison: every second pixel, both ways.
	Step = 2
	// MaxRegions is how many regions a diff lists.
	MaxRegions = 8
	// MovedPoints is how far a label moves before it counts as moved.
	MovedPoints = 4.0
)

// Mask is a rectangle, in points, that a comparison leaves out.
type Mask struct {
	Name       string
	X, Y, W, H int
}

// The names of the parts of the screen the system draws.
const (
	StatusBar     = "status-bar"
	HomeIndicator = "home-indicator"
)

// Bars are the masks of the status bar, where the screen shows one (two of its name where it is a clock in the corner), and of the home indicator, on a screen of w x h points. A picture of
// a size no device has gets the default device's.
func Bars(w, h int) []Mask {
	if _, scale, ok := schema.ScreenOf(w, h); !ok || scale != 1 {
		screen := schema.DefaultScreen()
		w, h = screen.Width, screen.Height
	}
	status, home := schema.SystemBars(w, h)
	bars := []Mask{{HomeIndicator, 0, h - home, w, home}}
	if status > 0 {
		bars = append(bars, Mask{StatusBar, 0, 0, w, status})
	}
	for _, box := range schema.ClockBoxes(w, h) {
		bars = append(bars, Mask{StatusBar, box[0], box[1], box[2], box[3]})
	}
	return bars
}

func (m Mask) covers(x, y int) bool { return m.X <= x && x < m.X+m.W && m.Y <= y && y < m.Y+m.H }

// Label is a row of the accessibility tree: its text and its centre in points.
type Label struct {
	Label string
	X, Y  float64
}

// Moved is a label that is in both trees, once each, and sits somewhere else.
type Moved struct {
	Label string     `json:"label"`
	From  [2]float64 `json:"from"`
	To    [2]float64 `json:"to"`
}

// LabelDiff is what changed between two label lists. A label that appears 13 times is listed once, as "Forward x13".
type LabelDiff struct {
	Added, Removed []string
	Moved          []Moved
}

func maskedFloat(l Label, masks []Mask) bool {
	for _, m := range masks {
		if float64(m.X) <= l.X && l.X < float64(m.X+m.W) && float64(m.Y) <= l.Y && l.Y < float64(m.Y+m.H) {
			return true
		}
	}
	return false
}

// DiffLabels compares two label lists; labels whose centre is in a mask are left out.
func DiffLabels(oldRows, newRows []Label, masks []Mask) LabelDiff {
	keep := func(rows []Label) []Label {
		var out []Label
		for _, r := range rows {
			if !maskedFloat(r, masks) {
				out = append(out, r)
			}
		}
		return out
	}
	oldRows, newRows = keep(oldRows), keep(newRows)
	a, b := map[string]int{}, map[string]int{}
	for _, r := range oldRows {
		a[r.Label]++
	}
	for _, r := range newRows {
		b[r.Label]++
	}
	diff := LabelDiff{Added: []string{}, Removed: []string{}, Moved: []Moved{}}
	show := func(counts map[string]int) []string {
		names := make([]string, 0, len(counts))
		for name := range counts {
			names = append(names, name)
		}
		sort.Strings(names)
		out := make([]string, 0, len(names))
		for _, name := range names {
			if counts[name] > 1 {
				out = append(out, name+" x"+strconv.Itoa(counts[name]))
			} else {
				out = append(out, name)
			}
		}
		return out
	}
	added, removed := map[string]int{}, map[string]int{}
	for name, n := range b {
		if n > a[name] {
			added[name] = n - a[name]
		}
	}
	for name, n := range a {
		if n > b[name] {
			removed[name] = n - b[name]
		}
	}
	diff.Added, diff.Removed = show(added), show(removed)
	shared := make([]string, 0)
	for name := range a {
		if b[name] > 0 {
			shared = append(shared, name)
		}
	}
	sort.Strings(shared)
	first := func(rows []Label, name string) Label {
		for _, r := range rows {
			if r.Label == name {
				return r
			}
		}
		return Label{}
	}
	for _, name := range shared {
		if a[name] != 1 || b[name] != 1 {
			continue
		}
		o, n := first(oldRows, name), first(newRows, name)
		if abs64(o.X-n.X) > MovedPoints || abs64(o.Y-n.Y) > MovedPoints {
			diff.Moved = append(diff.Moved, Moved{Label: name, From: [2]float64{o.X, o.Y}, To: [2]float64{n.X, n.Y}})
		}
	}
	return diff
}

func abs64(v float64) float64 {
	if v < 0 {
		return -v
	}
	return v
}

// Region is a part of the picture that differs: a box of Cell x Cell blocks, and the share of its compared pixels that differ.
type Region struct {
	X   int     `json:"x"`
	Y   int     `json:"y"`
	W   int     `json:"w"`
	H   int     `json:"h"`
	Pct float64 `json:"pct"`
}

// RegionDiff is the parts of the whole picture that differ.
type RegionDiff struct {
	Regions    []Region
	ChangedPct float64
}

// Round rounds to digits decimals the way Python's round() does: half to even on the exact binary value.
func Round(v float64, digits int) float64 {
	out, _ := strconv.ParseFloat(strconv.FormatFloat(v, 'f', digits, 64), 64)
	return out
}

// Grid counts the compared and the differing pixels of a w x h picture in cell x cell blocks, and finds the regions that differ.
type Grid struct {
	hits, samples             []int
	w, h, cell, cols, rows    int
	compared, differingPixels int
}

// NewGrid is an empty grid.
func NewGrid(w, h, cell int) *Grid {
	cols, rows := (w+cell-1)/cell, (h+cell-1)/cell
	return &Grid{w: w, h: h, cell: cell, cols: cols, rows: rows, hits: make([]int, cols*rows), samples: make([]int, cols*rows)}
}

// Add counts the compared pixel at x, y.
func (g *Grid) Add(x, y int, differs bool) {
	i := (y/g.cell)*g.cols + x/g.cell
	g.compared++
	g.samples[i]++
	if differs {
		g.differingPixels++
		g.hits[i]++
	}
}

// Counts is how many pixels were compared and how many of them differ.
func (g *Grid) Counts() (compared, differing int) { return g.compared, g.differingPixels }

// Regions are the 4-connected blocks that hold a different pixel, largest first, at most MaxRegions of them.
func (g *Grid) Regions() []Region {
	seen := make([]bool, len(g.hits))
	type found struct {
		region Region
		hit    int
	}
	var regions []found
	for start := range g.hits {
		if g.hits[start] == 0 || seen[start] {
			continue
		}
		stack := []int{start}
		seen[start] = true
		r0, r1, c0, c1, hit := g.rows, -1, g.cols, -1, 0
		for len(stack) > 0 {
			cur := stack[len(stack)-1]
			stack = stack[:len(stack)-1]
			r, c := cur/g.cols, cur%g.cols
			r0, r1, c0, c1 = min(r0, r), max(r1, r), min(c0, c), max(c1, c)
			hit += g.hits[cur]
			for _, next := range [4][2]int{{r + 1, c}, {r - 1, c}, {r, c + 1}, {r, c - 1}} {
				nr, nc := next[0], next[1]
				if nr < 0 || nr >= g.rows || nc < 0 || nc >= g.cols {
					continue
				}
				if i := nr*g.cols + nc; g.hits[i] > 0 && !seen[i] {
					seen[i] = true
					stack = append(stack, i)
				}
			}
		}
		area := 0
		for r := r0; r <= r1; r++ {
			for c := c0; c <= c1; c++ {
				area += g.samples[r*g.cols+c]
			}
		}
		area = max(area, 1)
		regions = append(regions, found{Region{X: c0 * g.cell, Y: r0 * g.cell, W: min(g.w, (c1+1)*g.cell) - c0*g.cell,
			H: min(g.h, (r1+1)*g.cell) - r0*g.cell, Pct: Round(100*float64(hit)/float64(area), 1)}, hit})
	}
	sort.SliceStable(regions, func(i, j int) bool { return regions[i].hit > regions[j].hit })
	out := []Region{}
	for i, g := range regions {
		if i < MaxRegions {
			out = append(out, g.region)
		}
	}
	return out
}

// DiffRegions compares two RGBA pictures of the same size except for the masks. Every Step-th pixel in both directions is compared.
// Regions are 4-connected blocks of Cell x Cell points that hold a different pixel, largest first, at most MaxRegions of them.
func DiffRegions(oldPix, newPix []byte, w, h int, masks []Mask) RegionDiff {
	grid := NewGrid(w, h, Cell)
	for y := 0; y < h; y += Step {
		ra, rb := oldPix[y*w*4:(y+1)*w*4], newPix[y*w*4:(y+1)*w*4]
		var rowMasks []Mask
		for _, m := range masks {
			if m.Y <= y && y < m.Y+m.H {
				rowMasks = append(rowMasks, m)
			}
		}
		equal := len(rowMasks) == 0 && bytes.Equal(ra, rb)
		for x := 0; x < w; x += Step {
			if len(rowMasks) > 0 && coveredBy(rowMasks, x, y) {
				continue
			}
			grid.Add(x, y, !equal && !bytes.Equal(ra[x*4:x*4+3], rb[x*4:x*4+3]))
		}
	}
	out := RegionDiff{Regions: grid.Regions()}
	if total, differing := grid.Counts(); total > 0 {
		out.ChangedPct = Round(100*float64(differing)/float64(total), 2)
	}
	return out
}

func coveredBy(masks []Mask, x, y int) bool {
	for _, m := range masks {
		if m.covers(x, y) {
			return true
		}
	}
	return false
}

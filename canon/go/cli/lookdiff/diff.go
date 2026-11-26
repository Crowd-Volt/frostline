package lookdiff

import (
	"bytes"
	"sort"
	"strconv"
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

// StatusBar and HomeIndicator are the named masks of a 402 x 874 phone.
var (
	StatusBar     = Mask{"status-bar", 0, 0, 402, 59}
	HomeIndicator = Mask{"home-indicator", 0, 840, 402, 34}
)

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

// DiffRegions compares two RGBA pictures of the same size except for the masks. Every Step-th pixel in both directions is compared.
// Regions are 4-connected blocks of Cell x Cell points that hold a different pixel, largest first, at most MaxRegions of them.
func DiffRegions(oldPix, newPix []byte, w, h int, masks []Mask) RegionDiff {
	cols, rows := (w+Cell-1)/Cell, (h+Cell-1)/Cell
	hits := make([][]int, rows)
	samples := make([][]int, rows)
	for r := range rows {
		hits[r], samples[r] = make([]int, cols), make([]int, cols)
	}
	total, differing := 0, 0
	for y := 0; y < h; y += Step {
		ra, rb := oldPix[y*w*4:(y+1)*w*4], newPix[y*w*4:(y+1)*w*4]
		cy := y / Cell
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
			total++
			samples[cy][x/Cell]++
			if !equal && !bytes.Equal(ra[x*4:x*4+3], rb[x*4:x*4+3]) {
				differing++
				hits[cy][x/Cell]++
			}
		}
	}
	type cell struct{ r, c int }
	seen := make([][]bool, rows)
	for r := range seen {
		seen[r] = make([]bool, cols)
	}
	type found struct {
		region Region
		hit    int
	}
	var regions []found
	for r := range rows {
		for c := range cols {
			if hits[r][c] == 0 || seen[r][c] {
				continue
			}
			stack := []cell{{r, c}}
			seen[r][c] = true
			var cells []cell
			for len(stack) > 0 {
				cur := stack[len(stack)-1]
				stack = stack[:len(stack)-1]
				cells = append(cells, cur)
				for _, next := range []cell{{cur.r + 1, cur.c}, {cur.r - 1, cur.c}, {cur.r, cur.c + 1}, {cur.r, cur.c - 1}} {
					if next.r >= 0 && next.r < rows && next.c >= 0 && next.c < cols && hits[next.r][next.c] > 0 && !seen[next.r][next.c] {
						seen[next.r][next.c] = true
						stack = append(stack, next)
					}
				}
			}
			r0, r1, c0, c1, hit := rows, -1, cols, -1, 0
			for _, k := range cells {
				r0, r1, c0, c1 = min(r0, k.r), max(r1, k.r), min(c0, k.c), max(c1, k.c)
				hit += hits[k.r][k.c]
			}
			area := 0
			for rr := r0; rr <= r1; rr++ {
				for cc := c0; cc <= c1; cc++ {
					area += samples[rr][cc]
				}
			}
			area = max(area, 1)
			regions = append(regions, found{Region{X: c0 * Cell, Y: r0 * Cell, W: min(w, (c1+1)*Cell) - c0*Cell, H: min(h, (r1+1)*Cell) - r0*Cell,
				Pct: Round(100*float64(hit)/float64(area), 1)}, hit})
		}
	}
	sort.SliceStable(regions, func(i, j int) bool { return regions[i].hit > regions[j].hit })
	out := RegionDiff{Regions: []Region{}}
	if total > 0 {
		out.ChangedPct = Round(100*float64(differing)/float64(total), 2)
	}
	for i, g := range regions {
		if i < MaxRegions {
			out.Regions = append(out.Regions, g.region)
		}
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

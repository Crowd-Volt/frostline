package lookcompare

import (
	"encoding/json"
	"fmt"
	"math"
	"strings"

	"frostline/cli/lookdiff"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/schema"
)

// Mask is a part of the screen, in points, that a compare leaves out.
type Mask struct {
	Name string  `json:"name"`
	X    float64 `json:"x"`
	Y    float64 `json:"y"`
	W    float64 `json:"w"`
	H    float64 `json:"h"`
}

// onScreen is a box cut to a screen of wide x high points. ok is false for a box with no area on it.
func onScreen(name string, box [4]float64, wide, high int) (Mask, bool) {
	x, y := max(0, box[0]), max(0, box[1])
	w := min(box[2]+min(0, box[0]), float64(wide)-x)
	h := min(box[3]+min(0, box[1]), float64(high)-y)
	if !(w > 0 && h > 0) {
		return Mask{}, false
	}
	return Mask{Name: name, X: x, Y: y, W: w, H: h}, true
}

// pixels is the half-open rectangle of the pixels a mask touches in a picture of scale pixels per point. A frame on a third of a
// point is not exact in binary, so an edge this close to a pixel's is on it.
func (m Mask) pixels(scale int) (x0, y0, x1, y1 int) {
	const near = 1e-6
	k := float64(scale)
	return int(math.Floor(m.X*k + near)), int(math.Floor(m.Y*k + near)),
		int(math.Ceil((m.X+m.W)*k - near)), int(math.Ceil((m.Y+m.H)*k - near))
}

// namedMasks reads every --mask for a screen of wide x high points.
func namedMasks(specs []string, wide, high int) ([]Mask, *failure) {
	masks := make([]Mask, 0, len(specs))
	for _, spec := range specs {
		named, problem := parseMask(spec, wide, high)
		if problem != nil {
			return nil, problem
		}
		masks = append(masks, named...)
	}
	return masks, nil
}

// parseMask reads one --mask: a named part of the screen, which may be two rectangles, or a rectangle in points.
func parseMask(spec string, wide, high int) ([]Mask, *failure) {
	var parts []Mask
	for _, named := range lookdiff.Bars(wide, high) {
		if spec == named.Name {
			parts = append(parts, Mask{Name: named.Name, X: float64(named.X), Y: float64(named.Y), W: float64(named.W), H: float64(named.H)})
		}
	}
	if len(parts) > 0 {
		return parts, nil
	}
	next := nextstep.Words("--mask X,Y,W,H (points), status-bar or home-indicator")
	if spec == lookdiff.StatusBar {
		if screen, _, ok := schema.ScreenOf(wide, high); ok && screen.Clock[0][0] > 0 {
			return nil, usage(nextstep.Words("give the clock's place as --mask X,Y,W,H"), "the clock of this phone has another corner for each way it is turned")
		}
		return nil, usage(nextstep.Words("leave out --mask status-bar"), "a phone on its side shows no status bar")
	}
	box, ok := observe.ParseZoom(spec)
	if !ok {
		return nil, usage(next, "--mask %q is not a rectangle or a named mask", spec)
	}
	mask, ok := onScreen("rect", box, wide, high)
	if !ok {
		return nil, usage(next, "--mask %s covers nothing of the %dx%d point screen", spec, wide, high)
	}
	return []Mask{mask}, nil
}

// labelMasks finds the one element each label names in a `look --raw` reply. A label that names none, or more than one, is refused:
// a mask that silently went missing would fail a good screen, and a wrong one would pass a bad one.
func labelMasks(reply []byte, labels []string, wide, high int) ([]Mask, *failure) {
	var tree struct {
		Nodes     []observe.Node  `json:"nodes"`
		Truncated json.RawMessage `json:"truncated"`
	}
	if err := json.Unmarshal(reply, &tree); err != nil {
		return nil, &failure{Kind: noScreen, Message: "the accessibility tree cannot be read: " + err.Error(), Next: nextstep.Frostline("look", "--raw", "--json"), Code: 125}
	}
	byID := make(map[observe.NodeID]*observe.Node, len(tree.Nodes))
	for i := range tree.Nodes {
		byID[tree.Nodes[i].ID] = &tree.Nodes[i]
	}
	masks := make([]Mask, 0, len(labels))
	for _, label := range labels {
		elements := elementsNamed(tree.Nodes, byID, label, wide, high)
		switch {
		case len(elements) == 0:
			note := ""
			if cut := string(tree.Truncated); cut != "" && cut != "null" && cut != "false" {
				note = " (the tree read was cut short)"
			}
			return nil, usage(nextstep.Frostline("look", "--json").Hint("it lists the labels; a place without one is --mask X,Y,W,H"),
				"--mask-label %q is not on the screen%s", label, note)
		case len(elements) > 1:
			where := make([]string, 0, len(elements))
			for _, m := range elements {
				where = append(where, fmt.Sprintf("%g,%g,%g,%g", m.X, m.Y, m.W, m.H))
			}
			return nil, usage(nextstep.Words("give the one you mean as --mask X,Y,W,H"),
				"--mask-label %q names %d elements, at %s", label, len(elements), strings.Join(where, " and "))
		}
		masks = append(masks, elements[0])
	}
	return masks, nil
}

// elementsNamed are the elements on screen a label names. A view inside another of the same name (a button and its title), or in
// the same place as one, is the same element; a button inside a view that is no button (a row and its own button) is its own.
func elementsNamed(nodes []observe.Node, byID map[observe.NodeID]*observe.Node, label string, wide, high int) []Mask {
	named := map[observe.NodeID]Mask{}
	var order []observe.NodeID
	matches := observe.MatchLabels(nodes, label, false, observe.LabelOptions{})
	for i := range matches {
		match := &matches[i]
		node := byID[match.ID]
		if node == nil || observe.Covered(node) || len(match.Frame) != 4 {
			continue
		}
		if mask, ok := onScreen("label:"+label, [4]float64(match.Frame), wide, high); ok {
			named[match.ID] = mask
			order = append(order, match.ID)
		}
	}
	partOfAnother := func(id observe.NodeID) bool {
		self := byID[id]
		node := self
		for steps := 0; node != nil && steps < len(nodes); steps++ {
			outer := byID[node.Parent]
			if _, ok := named[node.Parent]; ok && node.Parent != id && outer != nil && (outer.Button || !self.Button) {
				return true
			}
			node = outer
		}
		return false
	}
	var out []Mask
	seen := map[Mask]bool{}
	for _, id := range order {
		if mask := named[id]; !partOfAnother(id) && !seen[mask] {
			seen[mask] = true
			out = append(out, mask)
		}
	}
	return out
}

type pixelDiff struct {
	grid                *lookdiff.Grid
	changed             []bool
	compared, differing int
}

// diffPixels compares every pixel outside the masks. A pixel differs when any of R, G and B differs by more than tolerance; alpha
// is ignored.
func diffPixels(baseline, screen *lookdiff.Image, masks []Mask, scale, tolerance int) *pixelDiff {
	w, h := screen.W, screen.H
	masked := make([]bool, w*h)
	for _, m := range masks {
		x0, y0, x1, y1 := m.pixels(scale)
		for y := y0; y < min(h, y1); y++ {
			for x := x0; x < min(w, x1); x++ {
				masked[y*w+x] = true
			}
		}
	}
	d := &pixelDiff{grid: lookdiff.NewGrid(w, h, lookdiff.Cell*scale), changed: make([]bool, w*h)}
	for y := range h {
		for x := range w {
			p := y*w + x
			if masked[p] {
				continue
			}
			a, b := baseline.Pix[p*4:p*4+3], screen.Pix[p*4:p*4+3]
			differs := apart(a[0], b[0]) > tolerance || apart(a[1], b[1]) > tolerance || apart(a[2], b[2]) > tolerance
			d.changed[p] = differs
			d.grid.Add(x, y, differs)
		}
	}
	d.compared, d.differing = d.grid.Counts()
	return d
}

func apart(a, b byte) int {
	if a > b {
		return int(a) - int(b)
	}
	return int(b) - int(a)
}

// regions are the changed parts in points, like the masks.
func (d *pixelDiff) regions(scale int) []lookdiff.Region {
	regions := d.grid.Regions()
	for i := range regions {
		r := &regions[i]
		r.X, r.Y, r.W, r.H = r.X/scale, r.Y/scale, r.W/scale, r.H/scale
	}
	return regions
}

// picture is the screen dimmed, the changed pixels red and the changed regions boxed, as a PNG.
func (d *pixelDiff) picture(screen *lookdiff.Image) []byte {
	marked := lookdiff.MarkPicture(screen.Pix, screen.W, screen.H, func(i int) bool { return d.changed[i/4] }, d.grid.Regions())
	return lookdiff.EncodePNG(screen.W, screen.H, marked)
}

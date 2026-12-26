package review

import "math"

// A sheet with a dark ground lies over a page that can still be seen: the ground is an element as large as the page, and it shows what
// lies under it. When the page moved, both look different, and neither is.

const (
	overlaid   = 0.4 // of the screen, for something that lies over a page
	underThree = 3   // things a page has at least
)

// over is whether o lies over k: it is drawn later, it is not in k, and the middle of k is in it.
func over(t []Element, o, k int) bool {
	f := &t[k].Frame
	return k < o && !inside(t, o, k) && holds(&t[o].Frame, int(f[0]+f[2]/2), int(f[1]+f[3]/2))
}

// overlays are the elements that lie over most of a page.
func overlays(t []Element, whole float64) []int {
	var out []int
	for o := range t {
		if t[o].Frame.area() < overlaid*whole || isSystem(t, o) {
			continue
		}
		n := 0
		for k := range o {
			if over(t, o, k) {
				n++
			}
		}
		if n >= underThree {
			out = append(out, o)
		}
	}
	return out
}

// sheet says why an element looks different when that is only because of something that lies over a page: it moved under it, or it is
// what lies there and the page under it moved. Empty when that is not the reason.
func (c *pair) sheet(m move) string {
	for _, o := range overlays(c.a.Tree, c.whole) {
		to, both := c.pairs[o]
		if !both {
			continue
		}
		if o == m.i && to == m.j && c.stirred(o, to) {
			return "the same, only what lies under it moved"
		}
		if far := math.Abs(m.dx) >= 1 || math.Abs(m.dy) >= 1; far && over(c.a.Tree, o, m.i) && over(c.b.Tree, to, m.j) {
			return "the same, only " + callIt(c.b.Tree, to) + " lies over another part of it"
		}
	}
	return ""
}

// stirred is whether anything under o moved, came or went.
func (c *pair) stirred(o, to int) bool {
	for k := range o {
		if !over(c.a.Tree, o, k) {
			continue
		}
		j, both := c.pairs[k]
		if !both {
			return true
		}
		if p, q := &c.a.Tree[k].Frame, &c.b.Tree[j].Frame; math.Abs(p[0]-q[0]) >= 1 || math.Abs(p[1]-q[1]) >= 1 {
			return true
		}
	}
	for k := range to {
		if _, both := c.back[k]; !both && over(c.b.Tree, to, k) {
			return true
		}
	}
	return false
}

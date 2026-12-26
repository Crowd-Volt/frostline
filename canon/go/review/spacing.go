package review

import (
	"cmp"
	"fmt"
	"math"
	"slices"
)

// leastShift is the smallest shift that counts as spacing: more than 1 pt. An edge always sits on a whole pixel, a third of a point on
// most iPhones and half a point on the others and on iPads. A space lies between two edges, so rounding can change it by two pixels: at
// most 1 pt. The rest is for Frostline, which gives each edge to a tenth of a point.
const leastShift = 1 + 0.15

func wholePoints(v float64) string {
	if math.Abs(v-round(v)) < 0.25 {
		return number(round(v)) + " pt"
	}
	return number(tenth(v)) + " pt"
}

// placed is one element in both versions.
type placed struct {
	p, q Frame
	i, j int
}

// gap is the space in front of a thing: down (k 1) or across (k 0).
type gap struct {
	near          *placed // what it lies behind, nil for the edge of what holds it
	of            *placed
	before, after Frame
	was, is, by   float64
	k             int
}

func (g *gap) weight() float64 { return g.by * g.by / max(8, g.was, g.is) }

// row is the elements of one screen that a person sees, and those that share a parent.
type row struct {
	a, b   *Screen
	pairs  map[int]int
	beside map[int][]*placed
	shown  []*placed
}

// spacing: things moved, and nothing on this screen says why, since nothing changed size, came or went. Then the space between them
// changed, and that is one thing to say, however many things it moved. Nil when there is a reason, or when nothing moved further than
// rounding.
func spacing(a, b *Screen, list []*raw) *raw {
	w, h := float64(a.Picture.W), float64(a.Picture.H)
	if b.Picture.W != a.Picture.W || b.Picture.H != a.Picture.H || slices.ContainsFunc(list, func(r *raw) bool { return r.key == "keyboard" }) {
		return nil
	}
	s := &row{a: a, b: b, pairs: pairElements(a.Tree, b.Tree), beside: map[int][]*placed{}}
	back := map[int]bool{}
	for _, j := range s.pairs {
		back[j] = true
	}
	for j := range b.Tree {
		if !isSystem(b.Tree, j) && !back[j] {
			return nil
		}
	}
	for i := range a.Tree {
		if isSystem(a.Tree, i) {
			continue
		}
		j, both := s.pairs[i]
		if !both {
			return nil
		}
		o := &placed{i: i, j: j, p: a.Tree[i].Frame, q: b.Tree[j].Frame}
		if math.Abs(o.p[2]-o.q[2]) > 0.6 || math.Abs(o.p[3]-o.q[3]) > 0.6 {
			return nil
		}
		if slices.ContainsFunc([]Frame{o.p, o.q}, func(f Frame) bool {
			return f.area() > 0 && f[0] < w && f[1] < h && f.right() > 0 && f.bottom() > 0
		}) {
			s.shown = append(s.shown, o)
			s.beside[a.Tree[i].Up] = append(s.beside[a.Tree[i].Up], o)
		}
	}
	var gaps, changed []*gap
	for _, k := range [2]int{1, 0} {
		for _, o := range s.shown {
			if g := s.front(o, k); g != nil {
				gaps = append(gaps, g)
				if math.Abs(g.by) > leastShift {
					changed = append(changed, g)
				}
			}
		}
	}
	if len(changed) == 0 {
		return s.furthest()
	}
	return s.say(gaps, changed, list)
}

// front is the space in front of one thing: from the nearest one above it, or left of it, or else from the edge of what holds it.
func (s *row) front(o *placed, k int) *gap {
	up := s.a.Tree[o.i].Up
	end := func(f Frame) float64 { return f[k] + f[k+2] }
	facing := func(f, g Frame) bool {
		return min(f[1-k]+f[3-k], g[1-k]+g[3-k])-max(f[1-k], g[1-k]) > 1
	}
	ahead := func(side func(*placed) Frame) []*placed {
		var out []*placed
		for _, n := range s.beside[up] {
			if n != o && end(side(n)) <= side(o)[k]+1 && facing(side(n), side(o)) {
				out = append(out, n)
			}
		}
		slices.SortStableFunc(out, func(m, n *placed) int { return cmp.Compare(end(side(n)), end(side(m))) })
		return out
	}
	was, now := ahead(func(o *placed) Frame { return o.p }), ahead(func(o *placed) Frame { return o.q })
	g := &gap{of: o, k: k}
	var from [2]float64
	if len(was) > 0 {
		g.near = was[0]
		// Something else lies in front of it now, so they changed places and there is no space between them to speak of.
		if !slices.Contains(now, g.near) || end(now[0].q)-end(g.near.q) > leastShift {
			return nil
		}
		from = [2]float64{end(g.near.p), end(g.near.q)}
	} else {
		if len(now) > 0 {
			return nil
		}
		if up >= 0 {
			other, both := s.pairs[up]
			if !both {
				other = up
			}
			from = [2]float64{s.a.Tree[up].Frame[k], s.b.Tree[other].Frame[k]}
		}
	}
	g.was, g.is = o.p[k]-from[0], o.q[k]-from[1]
	g.by = g.is - g.was
	frame := func(f Frame, n *Frame, at, long float64) Frame {
		lo, hi := f[1-k], f[1-k]+f[3-k]
		if n != nil {
			lo, hi = min(lo, n[1-k]), max(hi, n[1-k]+n[3-k])
		}
		if k == 1 {
			return Frame{lo, at, hi - lo, max(0, long)}
		}
		return Frame{at, lo, max(0, long), hi - lo}
	}
	var nearP, nearQ *Frame
	if g.near != nil {
		nearP, nearQ = &g.near.p, &g.near.q
	}
	g.before, g.after = frame(o.p, nearP, from[0], g.was), frame(o.q, nearQ, from[1], g.is)
	return g
}

func (s *row) names(of ...*placed) []string {
	size := float64(s.a.Picture.W * s.a.Picture.H)
	out := []string{"The spacing changed"}
	for _, o := range of {
		if o != nil {
			out = append(append(append(out, namesFor(s.a.Tree, o.i, size)...), namesFor(s.b.Tree, o.j, size)...), callIt(s.a.Tree, o.i), callIt(s.b.Tree, o.j))
		}
	}
	return unique(out)
}

// known is how well a person can be told which element this is: by its words, by its id, or not at all.
func known(t []Element, i int) int {
	switch {
	case t[i].words() != "":
		return 0
	case t[i].ID != "":
		return 1
	}
	return 2
}

// say names the space that changed. One space that changed makes others give way: the rest of the screen, or both ends of one that is
// centred. Those are large and change little for their size, so the one that changed much for its size is named, and of equals the first.
func (s *row) say(gaps, changed []*gap, list []*raw) *raw {
	most := 0.0
	for _, g := range changed {
		most = max(most, g.weight())
	}
	var c *gap
	for _, g := range changed {
		if g.weight() <= most*0.9 {
			continue
		}
		if c == nil || cmp.Or(cmp.Compare(c.k, g.k), cmp.Compare(g.before[1], c.before[1]), cmp.Compare(g.before[0], c.before[0])) < 0 {
			c = g
		}
	}
	if c == nil {
		return nil
	}
	// Something without a name that came or went there is the reason, and is in the list as that.
	if slices.ContainsFunc(list, func(r *raw) bool {
		return r.kind == Area && (shares(r.before, &c.before) || shares(r.after, &c.after))
	}) {
		return nil
	}
	alike := slices.DeleteFunc(slices.Clone(gaps), func(g *gap) bool { return g.k != c.k || math.Abs(g.by-c.by) > 0.5 })
	slices.SortStableFunc(alike, func(p, q *gap) int { return cmp.Compare(p.before[c.k], q.before[c.k]) })
	more, end := -1, math.Inf(-1)
	for _, g := range alike {
		if g.before[c.k] >= end {
			more++
		}
		end = max(end, g.before[c.k]+max(1, g.before[c.k+2]))
	}
	tree := s.b.Tree
	of, at := c.of, pick(c.k == 1, "above", "to the left of")
	if c.near != nil && known(tree, c.near.j) <= known(tree, c.of.j) {
		of, at = c.near, pick(c.k == 1, "under", "to the right of")
	}
	at += " " + within(tree, of.j)
	change := wholePoints(math.Abs(c.by)) + pick(c.by < 0, " smaller", " bigger")
	says := "The space " + at + " is " + change
	switch {
	case more == 1:
		says += ", and so is 1 more space"
	case more > 1:
		says += fmt.Sprintf(", and so are %d more spaces", more)
	}
	front := "edge"
	if c.near != nil {
		front = keyOf(s.a.Tree, c.near.i)
	}
	return &raw{kind: Spacing, what: "The spacing changed", names: s.names(c.near, c.of), was: wholePoints(max(0, c.was)) + " " + at,
		now: wholePoints(max(0, c.is)) + ", " + change, before: &c.before, after: &c.after,
		key: fmt.Sprintf("spacing %d %s %s", c.k, front, keyOf(s.a.Tree, c.of.i)), says: says + "."}
}

// furthest: no space between two things changed, and one of them moved all the same.
func (s *row) furthest() *raw {
	far := func(o *placed) float64 { return max(math.Abs(o.q[0]-o.p[0]), math.Abs(o.q[1]-o.p[1])) }
	var o *placed
	for _, n := range s.shown {
		if o == nil || cmp.Or(cmp.Compare(far(o), far(n)), cmp.Compare(s.a.Tree[n.i].Depth, s.a.Tree[o.i].Depth), cmp.Compare(n.p[1], o.p[1])) < 0 {
			o = n
		}
	}
	if o == nil || far(o) <= leastShift {
		return nil
	}
	dx, dy := o.q[0]-o.p[0], o.q[1]-o.p[1]
	way := pick(dx > 0, "further right", "further left")
	if math.Abs(dy) >= math.Abs(dx) {
		way = pick(dy > 0, "lower", "higher")
	}
	it := within(s.b.Tree, o.j)
	now := it + " is " + wholePoints(far(o)) + " " + way
	return &raw{kind: Spacing, what: "The spacing changed", names: s.names(o), now: now, before: &o.p, after: &o.q,
		key: "spacing " + keyOf(s.a.Tree, o.i), says: capital(now) + "."}
}

// steady is whether two looks show the same space, changed by the same amount.
func steady(r, q *raw) bool {
	if q == nil {
		return false
	}
	for n := range 4 {
		if math.Abs(r.before[n]-q.before[n]) > leastShift || math.Abs(r.after[n]-q.after[n]) > leastShift {
			return false
		}
	}
	return true
}

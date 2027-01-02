package review

import (
	"fmt"
	"math"
	"slices"

	"frostline/domain/lazyre"
)

// cover is something drawn differently for a reason of its own, which may show through or over something else.
type cover struct {
	before, after *Frame
	by            *[2]int // how far it only moved
	name          string
	of, to        int  // the element it is, in either tree, -1 for none
	partly        bool // it moved by a part of a point too, so it is drawn a little differently
}

type move struct {
	dx, dy float64
	i, j   int
}

// pair compares two versions of one screen.
type pair struct {
	a, b       *Screen
	pairs      map[int]int // elements of a and the same ones in b
	back       map[int]int
	ownA, ownB []int
	inA, inB   map[int][]int // the pixels that belong to each element alone
	explained  []bool
	phone      []bool // the status bar: the phone's own
	out        []*raw
	over       []*cover
	moves      []move
	slid       []Frame // what moved by less than a point: too little to say, and its edges are drawn differently
	w, h       int
	whole      float64
}

// differences finds every difference between two versions of one screen, from the elements and Frostline's own pictures. Nothing is
// dropped: a pixel that no element explains becomes a difference of its own.
func differences(a, b *Screen) []*raw {
	w, h := a.Picture.W, a.Picture.H
	if b.Picture.W != w || b.Picture.H != h {
		return []*raw{{kind: Size, what: "The whole screen", was: fmt.Sprintf("%d by %d", w, h), now: fmt.Sprintf("%d by %d", b.Picture.W, b.Picture.H),
			key: "screen size", says: "Another size of phone."}}
	}
	b = withoutCaret(a, b)
	c := &pair{a: a, b: b, w: w, h: h, whole: float64(w * h), pairs: pairElements(a.Tree, b.Tree), back: map[int]int{},
		ownA: owners(a.Tree, w, h), ownB: owners(b.Tree, w, h), explained: make([]bool, w*h)}
	for i, j := range c.pairs {
		c.back[j] = i
	}
	c.inA, c.inB = pixelsOf(c.ownA), pixelsOf(c.ownB)
	c.systemParts()
	alike := c.elements()
	c.cameAndWent()
	for _, m := range c.moves {
		c.over = append(c.over, &cover{name: callIt(b.Tree, m.j), before: &a.Tree[m.i].Frame, after: &b.Tree[m.j].Frame, of: m.i, to: m.j,
			by: &[2]int{int(round(m.dx)), int(round(m.dy))}, partly: between(a.Tree[m.i].Frame, b.Tree[m.j].Frame)})
	}
	for _, m := range alike {
		c.look(m)
	}
	c.moved()
	c.rest()
	return c.out
}

func pixelsOf(own []int) map[int][]int {
	out := map[int][]int{}
	for i, e := range own {
		if e >= 0 {
			out[e] = append(out[e], i)
		}
	}
	return out
}

func isSystem(t []Element, i int) bool {
	return system.MatchString(t[i].Class) && (!statusBar.MatchString(t[i].Class) || isStatusBar(&t[i]))
}

func keyOf(t []Element, i int) string {
	if t[i].ID != "" {
		return "#" + t[i].ID
	}
	return t[i].Class + " " + nameOf(t, i)
}

func (c *pair) explain(f Frame, grow float64) {
	x0, x1 := max(0, int(math.Floor(f[0]-grow))), min(c.w, int(math.Ceil(f.right()+grow)))
	for y := max(0, int(math.Floor(f[1]-grow))); y < min(c.h, int(math.Ceil(f.bottom()+grow))); y++ {
		for x := x0; x < x1; x++ {
			c.explained[y*c.w+x] = true
		}
	}
}

// systemParts takes the keyboard and the status bar out of the comparison: one line for a keyboard that opened, none for a clock.
func (c *pair) systemParts() {
	keys := func(e Element) bool { return keyboard.MatchString(e.Class) }
	i, j := slices.IndexFunc(c.a.Tree, keys), slices.IndexFunc(c.b.Tree, keys)
	if (i >= 0) != (j >= 0) {
		r := &raw{kind: New, what: "Keyboard", names: []string{"Keyboard"}, was: "closed", now: "open", key: "keyboard", says: "It was closed here. Now it is open."}
		var f Frame
		if i >= 0 {
			f = c.a.Tree[i].Frame
			r.kind, r.was, r.now, r.before, r.says = Gone, "open", "closed", &f, "It was open here. Now it is closed."
		} else {
			f = c.b.Tree[j].Frame
			r.after = &f
		}
		c.out = append(c.out, r)
		place := Frame{0, f[1] - 80, float64(c.w), float64(c.h)}
		c.over = append(c.over, &cover{name: "the keyboard", before: &place, after: &place, of: -1, to: -1})
		c.explain(place, 0)
	}
	for _, t := range [][]Element{c.a.Tree, c.b.Tree} {
		for i := range t {
			if isStatusBar(&t[i]) {
				c.explain(t[i].Frame, 2)
			}
		}
	}
	c.phone = slices.Clone(c.explained)
}

// elements compares every element that is in both versions by its words, its state and its size. It answers those that are the same
// in all three: their pixels are compared once everything that lies over them is known.
func (c *pair) elements() []move {
	a, b := c.a.Tree, c.b.Tree
	// parents whose words changed: their text inside says the same again
	said := map[string]bool{}
	parentsA, parentsB := parentsOf(a), parentsOf(b)
	var alike []move
	for _, i := range byDepth(a) {
		j, both := c.pairs[i]
		if !both || isSystem(a, i) {
			continue
		}
		p, q := &a[i], &b[j]
		base := c.base(i, j)
		m := move{q.Frame[0] - p.Frame[0], q.Frame[1] - p.Frame[1], i, j}
		textual := p.words() != q.words()
		if textual {
			change := p.words() + "\x00" + q.words()
			again := false
			for up := p.Up; up >= 0; up = a[up].Up {
				again = again || said[fmt.Sprintf("%d %s", up, change)]
			}
			said[fmt.Sprintf("%d %s", i, change)] = true
			if !again {
				r := base
				r.kind, r.was, r.now, r.says = Text, pick(p.words() == "", "empty", p.words()), pick(q.words() == "", "empty", q.words()), "It was empty."
				if p.words() != "" {
					r.says = "Was “" + start(p.words()) + "”."
				}
				c.out = append(c.out, &r)
			}
			c.over = append(c.over, &cover{name: "“" + start(pick(q.words() == "", p.words(), q.words())) + "”", before: &p.Frame, after: &q.Frame, of: i, to: j})
			c.explain(p.Frame, 0)
			c.explain(q.Frame, 0)
		}
		if p.State != q.State {
			r := base
			r.kind, r.was, r.now, r.key, r.says = Look, pick(p.State == "", "plain", p.State), pick(q.State == "", "plain", q.State), base.key+" state", behaves(p.State, q.State)
			c.out = append(c.out, &r)
		}
		sized := resized(p.Frame[2], q.Frame[2]) || resized(p.Frame[3], q.Frame[3])
		if sized && !textual {
			r := base
			r.kind, r.was, r.now, r.says = Size, sizeOf(p.Frame), sizeOf(q.Frame)+", "+grown(p.Frame, q.Frame), grew(p.Frame, q.Frame)
			r.squeezed = writes.MatchString(q.Class) && p.words() != "" && q.Frame[2] < p.Frame[2]-1 && math.Abs(q.Frame[3]-p.Frame[3]) < 1
			c.out = append(c.out, &r)
			if !parentsA[i] && !parentsB[j] {
				c.over = append(c.over, &cover{name: callIt(b, j), before: &p.Frame, after: &q.Frame, of: i, to: j})
			}
			c.explain(p.Frame, 0)
			c.explain(q.Frame, 0)
		}
		if math.Abs(m.dx) >= 0.5 || math.Abs(m.dy) >= 0.5 {
			c.moves = append(c.moves, m)
		}
		if !textual && !sized {
			alike = append(alike, m)
			if math.Abs(m.dx) < 1 && math.Abs(m.dy) < 1 && between(p.Frame, q.Frame) {
				c.slid = append(c.slid, p.Frame)
			}
		}
	}
	return alike
}

// writes is a class that draws words.
var writes = lazyre.New(`Label|Text|Paragraph`) //nolint:gochecknoglobals // a constant pattern

// resized is whether a width or a height is another one. Less than a point is rounding, but not of something that is thin itself.
func resized(was, is float64) bool {
	by := math.Abs(was - is)
	return by > 0.6 && (by >= 0.95 || by > 0.1*min(was, is))
}

// between is whether a frame lies between other pixels than it did: by a part of a point, in its place or in its size.
func between(p, q Frame) bool {
	part := func(d float64) bool { return math.Abs(d-round(d)) > 0.05 }
	return part(q[0]-p[0]) || part(q[1]-p[1]) || part(q[2]-p[2]) || part(q[3]-p[3])
}

// base is what every difference of one element shares.
func (c *pair) base(i, j int) raw {
	a, b := c.a.Tree, c.b.Tree
	names := append(append(namesFor(a, i, c.whole), namesFor(b, j, c.whole)...), callIt(a, i), callIt(b, j))
	return raw{what: callIt(b, j), names: unique(names), before: &a[i].Frame, after: &b[j].Frame, key: keyOf(a, i)}
}

func parentsOf(t []Element) map[int]bool {
	out := map[int]bool{}
	for i := range t {
		out[t[i].Up] = true
	}
	return out
}

// holdsOthers is whether something else is in it: then its own words are there, and what is left of it is its ground.
func holdsOthers(t []Element, i int) bool {
	return slices.ContainsFunc(t, func(e Element) bool { return e.Up == i })
}

func inside(t []Element, k, of int) bool {
	for u := k; of >= 0 && u >= 0; u = t[u].Up {
		if u == of {
			return true
		}
	}
	return false
}

// holds is whether a place, with two points around it, has this spot in it.
func holds(f *Frame, x, y int) bool {
	u, v := float64(x), float64(y)
	return f != nil && u >= f[0]-2 && v >= f[1]-2 && u <= f.right()+2 && v <= f.bottom()+2
}

// covering is whether this spot differs because of something else that lies over or under it.
func (c *pair) covering(o *cover, ax, ay, x, y int) bool {
	was, is := holds(o.before, ax, ay), holds(o.after, x, y)
	if o.by == nil {
		return was || is
	}
	// Something that only moved explains a spot when what it draws there is what it draws at its other place.
	u, v := o.by[0], o.by[1]
	alike := func(ax, ay, bx, by int) bool {
		for _, s := range [3]int{0, -1, 1} {
			for _, t := range [3]int{0, -1, 1} {
				if nx, ny := bx+s, by+t; nx >= 0 && nx < c.w && ny >= 0 && ny < c.h && !apart(c.a.Picture, ay*c.w+ax, c.b.Picture, ny*c.w+nx) {
					return true
				}
			}
		}
		return false
	}
	soft := func(ax, ay, bx, by int) bool {
		return o.partly && bx >= 0 && bx < c.w && by >= 0 && by < c.h && c.blurred(ay*c.w+ax, bx, by)
	}
	fx, fy := x-u, y-v
	return was && (alike(ax, ay, ax+u, ay+v) || soft(ax, ay, ax+u, ay+v)) ||
		is && fx >= 0 && fy >= 0 && fx < c.w && fy < c.h && (alike(fx, fy, x, y) || soft(fx, fy, x, y))
}

// look compares the pixels that belong to an element alone, laid over each other wherever it moved to.
func (c *pair) look(m move) {
	p, q := &c.a.Tree[m.i], &c.b.Tree[m.j]
	mine := c.inA[m.i]
	sx, sy := int(round(q.Frame[0]))-int(round(p.Frame[0])), int(round(q.Frame[1]))-int(round(p.Frame[1]))
	rounded := math.Abs(m.dx) < 1 && math.Abs(m.dy) < 1
	partly := between(p.Frame, q.Frame)
	others := make([]*cover, 0, len(c.over))
	for _, o := range c.over {
		if !inside(c.a.Tree, m.i, o.of) && !inside(c.b.Tree, m.j, o.to) {
			others = append(others, o)
		}
	}
	var changed []int
	var met []*cover // in the order they were met
	through := map[*cover]int{}
	for _, k := range mine {
		ax, ay := k%c.w, k/c.w
		x, y := ax+sx, ay+sy
		if x < 0 || y < 0 || x >= c.w || y >= c.h {
			continue
		}
		if to := y*c.w + x; c.ownB[to] != m.j || c.phone[k] || c.phone[to] || !apart(c.a.Picture, k, c.b.Picture, to) {
			continue
		}
		// Moved by a part of a pixel, an edge is drawn differently but is still the same edge.
		if partly && (c.nearby(k, x, y) || (c.blurred(k, x, y) || rounded && c.blurred(k, ax, ay))) {
			continue
		}
		if c.beside(ax, ay) && c.blurred(k, x, y) {
			continue
		}
		if n := slices.IndexFunc(others, func(o *cover) bool { return c.covering(o, ax, ay, x, y) }); n >= 0 {
			if through[others[n]] == 0 {
				met = append(met, others[n])
			}
			through[others[n]]++
		} else {
			changed = append(changed, k)
		}
	}
	r := c.base(m.i, m.j)
	if len(changed) >= 4 && c.onlyCaret(changed) {
		changed = nil
	}
	if len(changed) < 4 && partly && c.shaded(mine, c.inB[m.j]) {
		changed = mine
	}
	if len(changed) < 4 {
		c.lay(&r, met, through)
		if partly && rounded { // what is left of it on the picture is the same thing between two other pixels
			c.settle(p.Frame)
		}
		return
	}
	c.explain(p.Frame, 0)
	c.explain(q.Frame, 0)
	if why := c.sheet(m); why != "" {
		r.kind, r.now, r.key, r.says = Moved, why, r.key+" over", "It is "+why+"."
		c.out = append(c.out, &r)
		return
	}
	r.kind = Look
	there := c.inB[m.j]
	groundA, groundB := mainColour(c.a.Picture, mine), mainColour(c.b.Picture, there)
	inkA, inkB := inkColour(c.a.Picture, mine, groundA), inkColour(c.b.Picture, there, groundB)
	switch {
	case !holdsOthers(c.a.Tree, m.i) && c.fades(mine, there, sx, sy, groundA, groundB):
		r.faint, r.was, r.now, r.says = true, inkA.String(), "hardly seen on "+groundB.String(), "It can hardly be seen any more: it has nearly the colour of its ground."
	case !near(groundA, groundB):
		r.was, r.now, r.says = groundA.String(), groundB.String(), "Another colour."
	case !near(inkA, inkB):
		r.was, r.now, r.says = inkA.String(), inkB.String(), "Another colour in it."
	default:
		r.now, r.says = "looks different", c.corners(changed, mine, p.Frame, groundA)
	}
	c.out = append(c.out, &r)
}

// nearby is whether pixel k of the old version is drawn at x, y of the new one or right beside it.
func (c *pair) nearby(k, x, y int) bool {
	for v := max(0, y-1); v <= min(c.h-1, y+1); v++ {
		for u := max(0, x-1); u <= min(c.w-1, x+1); u++ {
			if !apart(c.a.Picture, k, c.b.Picture, v*c.w+u) {
				return true
			}
		}
	}
	return false
}

// softly is how far the mean of nine pixels may be off when something was drawn a part of a point away: an edge in it moved by a third of a
// pixel, and that is a ninth of the way from its ink to its ground.
const softly = 60

// blurred is whether the two versions draw as much ink around k as around x, y. Something that moved by a part of a point is drawn between
// the pixels: its edges get shades that the other version does not have, and only their mean stays.
func (c *pair) blurred(k, x, y int) bool {
	p, q := c.a.Picture.around(k%c.w, k/c.w), c.b.Picture.around(x, y)
	for part := range 3 {
		if abs(p[part]-q[part]) > softly {
			return false
		}
	}
	return true
}

// shaded is whether an element has another mean colour: no part of a pixel changes that, so a colour cannot hide behind a small move.
func (c *pair) shaded(a, b []int) bool {
	p, q := c.a.Picture.meanOf(a), c.b.Picture.meanOf(b)
	return len(a) > 0 && len(b) > 0 && max(math.Abs(p[0]-q[0]), math.Abs(p[1]-q[1]), math.Abs(p[2]-q[2])) > 5
}

func (p *Picture) meanOf(at []int) [3]float64 {
	var sum [3]float64
	for _, i := range at {
		r, g, b := p.at(i)
		sum[0], sum[1], sum[2] = sum[0]+float64(r), sum[1]+float64(g), sum[2]+float64(b)
	}
	n := float64(max(1, len(at)))
	return [3]float64{sum[0] / n, sum[1] / n, sum[2] / n}
}

// beside is whether something that moved by less than a point is drawn at x, y or right beside it.
func (c *pair) beside(x, y int) bool {
	return slices.ContainsFunc(c.slid, func(f Frame) bool { return holds(&f, x, y) })
}

// around is the mean colour of the nine pixels around x, y.
func (p *Picture) around(x, y int) [3]int {
	var sum [3]int
	n := 0
	for v := max(0, y-1); v <= min(p.H-1, y+1); v++ {
		for u := max(0, x-1); u <= min(p.W-1, x+1); u++ {
			r, g, b := p.at(v*p.W + u)
			sum[0], sum[1], sum[2] = sum[0]+r, sum[1]+g, sum[2]+b
			n++
		}
	}
	return [3]int{sum[0] / n, sum[1] / n, sum[2] / n}
}

// settle takes the pixels in and around a frame out of what nobody explains, where both versions draw the same but for a part of a pixel.
func (c *pair) settle(f Frame) {
	for y := max(0, int(f[1])-2); y < min(c.h, int(math.Ceil(f.bottom()))+2); y++ {
		for x := max(0, int(f[0])-2); x < min(c.w, int(math.Ceil(f.right()))+2); x++ {
			if k := y*c.w + x; !c.explained[k] && c.blurred(k, x, y) {
				c.explained[k] = true
			}
		}
	}
}

// lay says that something else lies over an element now, or no longer does, when that is all that differs there.
func (c *pair) lay(r *raw, met []*cover, through map[*cover]int) {
	var most *cover
	for _, o := range met {
		if n := through[o]; n >= 4 && (most == nil || n > through[most]) {
			most = o
		}
	}
	if most == nil {
		return
	}
	// It may have lain there all along. Saying "now" would send people after a fault that is not there.
	was, is := touch(most.before, *r.before), touch(most.after, *r.after)
	switch {
	case was && is:
		r.now = "the same, only " + most.name + " over it changed"
	case is:
		r.now = "the same, " + most.name + " lies over it now"
	default:
		r.now = "the same, " + most.name + " no longer lies over it"
	}
	r.kind, r.key, r.says = Moved, r.key+" over", "It is "+r.now+"."
	c.out = append(c.out, r)
}

// corners is where on the element the difference lies, in words.
func (c *pair) corners(changed, mine []int, f Frame, ground colour) string {
	r := min(f[2], f[3]) / 2
	atEnds := func(k int) bool {
		x := float64(k % c.w)
		return min(math.Abs(x-f[0]), math.Abs(x-f[0]-f[2]+1)) <= r
	}
	if f[2] < f[3]*1.5 || slices.ContainsFunc(changed, func(k int) bool { return !atEnds(k) }) {
		return "It looks different."
	}
	// Both ends only: with more of the button's own colour there it is squarer, with less it is rounder.
	more := 0
	for _, k := range changed {
		if near(colourAt(c.a.Picture, k), ground) {
			more++
		} else {
			more--
		}
	}
	if len(mine) > 40 && float64(abs(more)) > float64(len(changed))*0.2 {
		return "Its corners are " + pick(more > 0, "rounder", "squarer") + "."
	}
	return "Its ends look different."
}

// cameAndWent lists what is in one version only.
func (c *pair) cameAndWent() {
	a, b := c.a.Tree, c.b.Tree
	for i := range a {
		if _, both := c.pairs[i]; both || isSystem(a, i) {
			continue
		}
		f := &a[i].Frame
		c.explain(*f, 0)
		c.over = append(c.over, &cover{name: callIt(a, i), before: f, of: i, to: -1})
		// What sits inside something that went is part of it.
		if up := a[i].Up; up >= 0 && !isSystem(a, up) {
			if _, both := c.pairs[up]; !both {
				continue
			}
		}
		c.out = append(c.out, &raw{kind: Gone, what: callIt(a, i), names: namesFor(a, i, c.whole), was: sizeOf(*f), before: f, key: keyOf(a, i), says: "It is gone."})
	}
	for j := range b {
		if _, both := c.back[j]; both || isSystem(b, j) {
			continue
		}
		f := &b[j].Frame
		c.explain(*f, 0)
		c.over = append(c.over, &cover{name: callIt(b, j), after: f, of: -1, to: j})
		if up := b[j].Up; up >= 0 && !isSystem(b, up) {
			if _, both := c.back[up]; !both {
				continue
			}
		}
		c.out = append(c.out, &raw{kind: New, what: callIt(b, j), names: namesFor(b, j, c.whole), now: sizeOf(*f), after: f, key: keyOf(b, j), says: "It is new."})
	}
}

// moved lists what is the same in another place.
func (c *pair) moved() {
	a, b := c.a.Tree, c.b.Tree
	for _, m := range c.moves {
		p, q := &a[m.i], &b[m.j]
		c.explain(p.Frame, 0)
		c.explain(q.Frame, 0)
		// It is already in the list for another reason: its move is said there.
		key := keyOf(a, m.i)
		if n := slices.IndexFunc(c.out, func(r *raw) bool { return r.key == key && r.kind != Moved }); n >= 0 {
			c.out[n].says += " " + went(m.dx, m.dy)
			continue
		}
		// Moving with its parent is the parent's move.
		if p.Up >= 0 && slices.ContainsFunc(c.moves, func(k move) bool {
			return k.i == p.Up && math.Abs(k.dx-m.dx) < 0.6 && math.Abs(k.dy-m.dy) < 0.6
		}) {
			continue
		}
		c.out = append(c.out, &raw{kind: Moved, what: callIt(b, m.j), names: append(namesFor(a, m.i, c.whole), namesFor(b, m.j, c.whole)...),
			now: shift(m.dx, m.dy), before: &p.Frame, after: &q.Frame, key: key, says: went(m.dx, m.dy)})
	}
}

// cell is the side of the squares in which pixels nobody explains are counted.
const cell = 8

// rest is what differs on the screen and belongs to no element that changed.
func (c *pair) rest() {
	ways := c.ways()
	cw, ch := (c.w+cell-1)/cell, (c.h+cell-1)/cell
	cells := make([]int, cw*ch)
	for k := range c.w * c.h {
		if !c.explained[k] && apart(c.a.Picture, k, c.b.Picture, k) && !c.along(ways, k) {
			cells[k/c.w/cell*cw+k%c.w/cell]++
		}
	}
	seen := make([]bool, cw*ch)
	for at := range cells {
		if seen[at] || cells[at] < 2 {
			continue
		}
		queue, n := []int{at}, 0
		seen[at] = true
		x0, y0, x1, y1 := cw, ch, 0, 0
		for len(queue) > 0 {
			q := queue[len(queue)-1]
			queue = queue[:len(queue)-1]
			x, y := q%cw, q/cw
			n += cells[q]
			x0, y0, x1, y1 = min(x0, x), min(y0, y), max(x1, x), max(y1, y)
			for v := max(0, y-1); v <= min(ch-1, y+1); v++ {
				for u := max(0, x-1); u <= min(cw-1, x+1); u++ {
					if next := v*cw + u; !seen[next] && cells[next] >= 1 {
						seen[next] = true
						queue = append(queue, next)
					}
				}
			}
		}
		if n >= 6 {
			c.place(Frame{float64(x0 * cell), float64(y0 * cell), float64((x1 - x0 + 1) * cell), float64((y1 - y0 + 1) * cell)})
		}
	}
}

// ways are the directions in which something moved, each once.
func (c *pair) ways() [][2]int {
	out := make([][2]int, 0, len(c.moves))
	for _, m := range c.moves {
		if way := [2]int{int(round(m.dx)), int(round(m.dy))}; !slices.Contains(out, way) {
			out = append(out, way)
		}
	}
	return out[:min(len(out), 12)]
}

// along is whether pixel k moved along with something: what was here is now over there, and what is here now came from there.
func (c *pair) along(ways [][2]int, k int) bool {
	x, y := k%c.w, k/c.w
	in := func(x, y int) bool { return x >= 0 && y >= 0 && x < c.w && y < c.h }
	return slices.ContainsFunc(ways, func(d [2]int) bool {
		tx, ty, fx, fy := x+d[0], y+d[1], x-d[0], y-d[1]
		return in(tx, ty) && in(fx, fy) && !apart(c.a.Picture, k, c.b.Picture, ty*c.w+tx) && !apart(c.a.Picture, fy*c.w+fx, c.b.Picture, k)
	})
}

// place lists a spot that no element explains, by the element it is in or near.
func (c *pair) place(f Frame) {
	b := c.b.Tree
	cx, cy := f[0]+f[2]/2, f[1]+f[3]/2
	in, beside, least := -1, -1, math.Inf(1)
	for i := range b {
		if isSystem(b, i) || b[i].Label == "" && b[i].ID == "" {
			continue
		}
		g := b[i].Frame
		d := distance(max(g[0]-cx, 0, cx-g.right()), max(g[1]-cy, 0, cy-g.bottom()))
		if d == 0 && (in < 0 || g.area() < b[in].Frame.area()) {
			in = i
		}
		if d < least {
			beside, least = i, d
		}
	}
	what := "Something without a name"
	switch {
	case in >= 0:
		what = "Something in " + theWord.ReplaceAllString(callIt(b, in), "the ")
	case beside >= 0:
		what = "Something near " + theWord.ReplaceAllString(callIt(b, beside), "the ")
	}
	c.out = append(c.out, &raw{kind: Area, what: what, now: "looks different", says: "It looks different.", before: &f, after: &f,
		key: fmt.Sprintf("area %d %d", int(round(cx/40)), int(round(cy/40)))})
}

package review

import (
	"slices"

	"frostline/domain/lazyre"
)

var barClass = lazyre.New(`NavigationBar$`) //nolint:gochecknoglobals // a constant pattern

// A page that slides in shows all it has at another place in every picture, and a busy computer now and then holds one of these pictures.
// So a picture on the way is compared in the page's own places: how far the page still is from where it ends is read from the picture itself.
const (
	leastDetail = 24   // blocks with an edge in them that are in sight: fewer fit anywhere
	inSight     = 4    // one part in so many of a page's blocks with an edge has to be there
	itFits      = 0.6  // of them have to look as they do on the page at its place
	itStands    = 0.99 // of them look as they should: no need to look for the page elsewhere
	mostEdges   = 200  // are looked at, evenly over the page
	clearly     = 0.05 // so much more of them than at any other place
	around      = 12   // points around a place that are no other place: words are as wide
	nearly      = 3    // points
	corner      = 6    // blocks: a page that slides is a card with round corners
)

// sums are a picture's colours added up from its top left corner, so the mean of a block at any place takes four looks.
type sums struct {
	at   []int32
	w, h int
}

func sumsOf(p *Picture) *sums {
	s := &sums{w: p.W, h: p.H, at: make([]int32, (p.W+1)*(p.H+1)*3)}
	row := (p.W + 1) * 3
	for y := range p.H {
		var line [3]int32
		for x := range p.W {
			for c, sum := range line {
				sum += int32(p.rgb[(y*p.W+x)*3+c])
				to := (y+1)*row + (x+1)*3 + c
				s.at[to], line[c] = s.at[to-row]+sum, sum // #nosec G602 -- to is one row below to-row, and c is one of line's three
			}
		}
	}
	return s
}

// mean is the mean colour of the block whose upper left corner is at x, y.
func (s *sums) mean(x, y int) (out [3]uint8) {
	row := (s.w + 1) * 3
	top, low := y*row, (y+blockSide)*row
	left, right := x*3, (x+blockSide)*3
	for c := range 3 {
		out[c] = uint8((s.at[low+right+c] - s.at[low+left+c] - s.at[top+right+c] + s.at[top+left+c]) / (blockSide * blockSide)) // #nosec G115 -- a mean of bytes
	}
	return out
}

// mosaic is the picture in blocks, read dx points further right and dy points further down. What lies outside is not in sight.
func (s *sums) mosaic(dx, dy int) *mosaic {
	m := &mosaic{w: s.w / blockSide, h: s.h / blockSide}
	m.mean = make([]uint8, m.w*m.h*3)
	if dx != 0 || dy != 0 {
		m.out = make([]bool, m.w*m.h)
	}
	for block := range m.w * m.h {
		x, y := block%m.w*blockSide+dx, block/m.w*blockSide+dy
		if x < 0 || y < 0 || x+blockSide > s.w || y+blockSide > s.h {
			m.out[block] = true
			continue
		}
		mean := s.mean(x, y)
		copy(m.mean[block*3:], mean[:])
	}
	return m
}

func (m *mosaic) sees(block int) bool { return len(m.out) == 0 || !m.out[block] }

// edges are the blocks below row top that differ from the next one to the right or below: only these say where a page is.
func (m *mosaic) edges(top int) []int {
	var out []int
	for block := top * m.w; block < m.w*m.h; block++ {
		if (block+1)%m.w != 0 && !m.alike(block, block+1) || block+m.w < m.w*m.h && !m.alike(block, block+m.w) {
			out = append(out, block)
		}
	}
	return out
}

func (m *mosaic) alike(a, b int) bool {
	for c := range 3 {
		if abs(int(m.mean[a*3+c])-int(m.mean[b*3+c])) > blockOff {
			return false
		}
	}
	return true
}

// slid is a picture of a page that is not at its place yet, or not any more.
type slid struct {
	near   [3]*mosaic // the page at its own places, read a point short, as far as it is, and a point further: it stands between two points
	leaves bool       // the page before slides away, and what is under it is another matter
	dx, dy int        // how far the page is from its place
}

// slidBy is how far the page that ends as m is from its place in a picture. Nothing when it is not to be seen there, or stands at its place.
func (s *sums) slidBy(m *mosaic, top int) (dx, dy int) {
	edges := m.edges(top)
	if every := len(edges) / mostEdges; every > 1 {
		sample := make([]int, 0, len(edges)/every+1)
		for i := 0; i < len(edges); i += every {
			sample = append(sample, edges[i])
		}
		edges = sample
	}
	// fits is the share of the edges in sight that look as they should when the page is that far off. Too few in sight say nothing.
	fits := func(x, y int) (float64, bool) {
		seen, fit := 0, 0
		for _, block := range edges {
			at, low := block%m.w*blockSide+x, block/m.w*blockSide+y
			if at+blockSide > s.w || low+blockSide > s.h {
				continue
			}
			if seen++; m.is(block, s.mean(at, low)) {
				fit++
			}
		}
		return float64(fit) / float64(max(seen, 1)), seen >= max(leastDetail, len(edges)/inSight)
	}
	stands, _ := fits(0, 0)
	if stands > itStands {
		return 0, 0
	}
	type place struct {
		share  float64
		dx, dy int
	}
	best, all := place{share: max(itFits, stands)}, []place{{share: stands}}
	for _, way := range [][2]int{{1, 0}, {0, 1}} {
		for d := 1; d < max(s.w, s.h); d++ {
			share, enough := fits(d*way[0], d*way[1])
			if !enough {
				break
			}
			p := place{share, d * way[0], d * way[1]}
			if all = append(all, p); share > best.share {
				best = p
			}
		}
	}
	// A few points from its place, nearly all of the page looks as if it stood there. Further away it has to fit there and nowhere else.
	if far := best.dx + best.dy; far > nearly && slices.ContainsFunc(all, func(p place) bool {
		return (p.dx+p.dy == 0 || abs(p.dx-best.dx) > around || abs(p.dy-best.dy) > around) && p.share > best.share-clearly
	}) {
		return 0, 0
	}
	return best.dx, best.dy
}

func (m *mosaic) is(block int, mean [3]uint8) bool {
	for c, shade := range mean {
		if abs(int(m.mean[block*3+c])-int(shade)) > blockOff {
			return false
		}
	}
	return true
}

// barRows are the rows of blocks down to the bottom of the bar over a page. What is in it moves and fades by itself while the page slides.
func barRows(tree []Element) int {
	rows := statusBlocks
	for i := range tree {
		if f := tree[i].Frame; barClass.MatchString(tree[i].Class) && f.area() > 0 {
			rows = max(rows, int(f.bottom()+blockSide)/blockSide)
		}
	}
	return rows
}

// slidOf is where the page is in a picture on the way: the one the take ends with, or else the one it began with. Nil when it stands.
func (t *Take) slidOf(k int, s *sums) *slid {
	first, last := t.mosaics[0], t.mosaics[len(t.shots)-1]
	if first == nil || last == nil || last.w != s.w/blockSide || last.h != s.h/blockSide || first.w != last.w || first.h != last.h {
		return nil
	}
	if slices.Equal(first.mean, t.mosaics[k].mean) {
		return nil // nothing has happened yet
	}
	out := &slid{}
	if out.dx, out.dy = s.slidBy(last, barRows(t.close)); out.dx+out.dy == 0 {
		if out.dx, out.dy = s.slidBy(first, barRows(t.open)); out.dx+out.dy == 0 {
			return nil
		}
		out.leaves = true
	}
	for i := range out.near {
		out.near[i] = s.mosaic(out.dx+(i-1)*min(out.dx, 1), out.dy+(i-1)*min(out.dy, 1))
	}
	return out
}

// page is what a picture shows of the page at the page's own places, in up to three readings.
func (t *Take) page(k int) []*mosaic {
	if s := t.slides[k]; s != nil {
		if s.leaves {
			return nil
		}
		return s.near[:]
	}
	return []*mosaic{t.mosaics[k]}
}

func anySame(list []*mosaic, q *mosaic, block int) bool {
	return slices.ContainsFunc(list, func(m *mosaic) bool {
		return m.w == q.w && m.h == q.h && m.sees(block) && q.sees(block) && m.same(q, block)
	})
}

// strange are the blocks of a page on its way, in picture k, that neither the page at its place has there, nor any picture of the old version, at whatever
// place the page was in it. stays is what does not slide with the page: a block that looks as it did before or as it will.
func (t *Take) strange(k int, s *slid, old []*Take, other func(int) bool) []int {
	mid, plain, first, last := s.near[1], t.mosaics[k], t.mosaics[0], t.mosaics[len(t.shots)-1]
	stays := func(x, y int) bool {
		if x >= plain.w || y >= plain.h {
			return true
		}
		block := y*plain.w + x
		return plain.same(first, block) || plain.same(last, block)
	}
	var out []int
	for block := barRows(t.close) * mid.w; block < mid.w*mid.h; block++ {
		x, y := block%mid.w, block/mid.w
		if !mid.sees(block) || y >= mid.h-corner && (x < corner || x >= mid.w-corner) || other(block) || anySame(s.near[:], last, block) {
			continue
		}
		if sx, sy := (x*blockSide+s.dx)/blockSide, (y*blockSide+s.dy)/blockSide; stays(sx, sy) && stays(sx+min(s.dx, 1), sy+min(s.dy, 1)) {
			continue
		}
		if !slices.ContainsFunc(old, func(o *Take) bool {
			for n := range o.shots {
				if page := o.page(n); anySame(page, mid, block) || len(page) > 0 && anySame(s.near[:], page[len(page)/2], block) {
					return true
				}
			}
			return false
		}) {
			out = append(out, block)
		}
	}
	// A page is read a point or two off its place now and then: over it lies a keyboard, or it stands between two points. Then the long edges of a
	// card or a button are strange, one block thick in the way that the page goes. Words are thicker.
	next, thick := mid.w, 0
	if s.dx > 0 {
		next = 1
	}
	for _, block := range out {
		if slices.Contains(out, block-next) || slices.Contains(out, block+next) {
			thick++
		}
	}
	if thick*2 < len(out) {
		return nil
	}
	return out
}

// stands is whether picture k shows a state's foreign part, as far as it is in sight there.
func (t *Take) stands(k int, s *state) bool {
	page := t.page(k)
	seen, n := 0, 0
	for _, block := range s.foreign {
		if len(page) == 0 || !page[len(page)/2].sees(block) {
			continue
		}
		if seen++; anySame(page, s.mosaic, block) {
			n++
		}
	}
	return seen >= leastForeign && float64(n) >= sameFlash*float64(seen)
}

// passing is what stands longest on a page while it slides in and neither is there when the page has come nor is ever shown by the old version:
// another item's words. No picture of it is held, but it is in all of them.
func (t *Take) passing(old []*Take, other func(int) bool) *state {
	var out *state
	ground := t.mosaics[len(t.shots)-1].ground()
	for k := 1; k+1 < len(t.shots); k++ {
		page := t.slides[k]
		if page == nil || page.leaves {
			continue
		}
		s := &state{mosaic: page.near[1], shot: k, slides: true}
		s.foreign = slices.DeleteFunc(t.strange(k, page, old, other), func(block int) bool { return s.mosaic.bare(ground, block) })
		if len(s.foreign) < leastForeign {
			continue
		}
		from, to := k, k
		for from > 1 && t.stands(from-1, s) {
			from--
		}
		for to+2 < len(t.shots) && t.stands(to+1, s) {
			to++
		}
		if s.held = t.shots[to+1].ms - t.shots[from].ms; s.held >= leastHeld && (out == nil || s.held > out.held) {
			out, s.shot = s, to // to show it: then most of the page is in sight
		}
	}
	return out
}

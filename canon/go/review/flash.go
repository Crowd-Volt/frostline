package review

import (
	"fmt"
	"math"
	"slices"
	"strconv"
)

// A flash is a picture that stands on the screen for a moment between a tap and the page, and that the old version never shows: an empty
// list, a wrong page, a page without its colours. The pictures on the way are compared in blocks, and each block with the same place in
// every picture of the old version, so a page that comes in another order of its parts is none.
const (
	blockSide    = 8     // points
	blockOff     = 14    // of 255, how far a block's mean colour may be off and still be the same
	leastHeld    = 100.0 // ms: what is there for a shorter time is a movement on a busy computer that drops frames
	leastForeign = 12    // blocks: about one short word
	leastEmpty   = 0.2   // of the screen, when all that is there is the page's own bare ground: parts of a page come one after another
	statusBlocks = 7     // rows from the top that are the phone's own
	sameFlash    = 0.8   // of a flash's blocks that another play must show too
	mostHeld     = 6     // states of one take that are looked at
	onTheWay     = "way" // the start of the names of these pictures
)

type mosaic struct {
	mean []uint8 // red, green and blue of each block, row by row
	out  []bool  // blocks that are not in sight, nil when all are
	w, h int
}

func (t *Take) mosaicOf(k int) (*mosaic, error) {
	if t.mosaics == nil {
		t.mosaics, t.slides = make([]*mosaic, len(t.shots)), make([]*slid, len(t.shots))
	}
	if t.mosaics[k] != nil {
		return t.mosaics[k], nil
	}
	p, err := decode(t.shots[k].png)
	if err != nil {
		return nil, err
	}
	s := sumsOf(p)
	t.mosaics[k] = s.mosaic(0, 0)
	if k > 0 && k+1 < len(t.shots) {
		for _, end := range []int{0, len(t.shots) - 1} {
			if _, err := t.mosaicOf(end); err != nil {
				return nil, err
			}
		}
		t.slides[k] = t.slidOf(k, s)
	}
	return t.mosaics[k], nil
}

func (m *mosaic) same(q *mosaic, block int) bool {
	for c := block * 3; c < block*3+3; c++ {
		if abs(int(m.mean[c])-int(q.mean[c])) > blockOff {
			return false
		}
	}
	return true
}

// ground is the colour most blocks have, the page's own.
func (m *mosaic) ground() [3]uint8 {
	count := map[[3]uint8]int{}
	var best [3]uint8
	for at := 0; at+2 < len(m.mean); at += 3 {
		c := [3]uint8{m.mean[at] &^ 3, m.mean[at+1] &^ 3, m.mean[at+2] &^ 3}
		if count[c]++; count[c] > count[best] {
			best = c
		}
	}
	return best
}

func (m *mosaic) bare(ground [3]uint8, block int) bool {
	for c, shade := range ground {
		if abs(int(m.mean[block*3+c])-int(shade)) > blockOff {
			return false
		}
	}
	return true
}

// state is one picture that stood for a while, and the blocks of it that nobody knows.
type state struct {
	mosaic  *mosaic
	foreign []int
	shot    int
	held    float64
	slides  bool // it stands on a page that slides in, and mosaic has it at the page's own places
}

// states are the pictures of a take that stood for a while on the way: not the screen it began with, and not the last one.
func (t *Take) states() []state {
	out := make([]state, 0, mostHeld)
	for k := 1; k+1 < len(t.shots); k++ {
		if held := t.shots[k+1].ms - t.shots[k].ms; held >= leastHeld {
			out = append(out, state{shot: k, held: held})
		}
	}
	slices.SortStableFunc(out, func(p, q state) int { return compare(q.held, p.held) })
	return out[:min(len(out), mostHeld)]
}

// all are the mosaics of a take.
func (t *Take) all() ([]*mosaic, error) {
	out := make([]*mosaic, len(t.shots))
	for k := range t.shots {
		m, err := t.mosaicOf(k)
		if err != nil {
			return nil, err
		}
		out[k] = m
	}
	return out, nil
}

// flashOf is the longest state of the new version's take that has a part neither the old version's takes nor this take's own first and
// last pictures have at that place. Where the two versions begin or end with another picture, the way between differs too and is no flash.
// Nor does the keyboard: it comes and goes over every page, and keys is where it lies. A page that slides in is compared at its own places, wherever
// a busy computer held it, and there what stands on it is looked for in every picture. Nil when there is none.
func flashOf(take *Take, old []*Take, keys *Frame) (*state, error) {
	states := take.states()
	known := make([]*mosaic, 0, 2)
	for _, k := range []int{0, len(take.shots) - 1} {
		m, err := take.mosaicOf(k)
		if err != nil {
			return nil, err
		}
		known = append(known, m)
	}
	for _, t := range old {
		list, err := t.all()
		if err != nil {
			return nil, err
		}
		known = append(known, list...)
	}
	ground := known[1].ground()
	other := func(block int) bool { // the page itself is another one there
		if keys != nil && holds(keys, block%known[1].w*blockSide+blockSide/2, block/known[1].w*blockSide+blockSide/2) {
			return true
		}
		last := known[1+len(old[0].shots)]
		return last.w != known[1].w || last.h != known[1].h || !last.same(known[1], block)
	}
	begins := func(block int) bool { // or the one before
		first := known[2]
		return first.w != known[0].w || first.h != known[0].h || !first.same(known[0], block)
	}
	if _, err := take.all(); err != nil {
		return nil, err
	}
	for i := range states {
		s := &states[i]
		m := take.mosaics[s.shot]
		s.mosaic = m
		if page := take.slides[s.shot]; page != nil {
			if page.leaves {
				continue // the page before, on its way out
			}
			m, s.slides = page.near[1], true
			s.mosaic, s.foreign = m, take.strange(s.shot, page, old, other)
		} else {
			for block := statusBlocks * m.w; block < m.w*m.h; block++ {
				if !anySame(known, m, block) && !other(block) && !begins(block) {
					s.foreign = append(s.foreign, block)
				}
			}
		}
		drawn := 0
		for _, block := range s.foreign {
			if !m.bare(ground, block) {
				drawn++
			}
		}
		if drawn >= leastForeign || float64(len(s.foreign)) >= leastEmpty*float64(m.w*m.h) {
			return s, nil
		}
	}
	return take.passing(old, other), nil
}

// shows is whether a take shows most of a state's foreign part in one of its pictures.
func (t *Take) shows(s *state) (bool, error) {
	list, err := t.all()
	if err != nil {
		return false, err
	}
	if s.slides {
		for k := range list {
			if t.stands(k, s) {
				return true, nil
			}
		}
		return false, nil
	}
	return slices.ContainsFunc(list, func(m *mosaic) bool {
		n := 0
		for _, block := range s.foreign {
			if m.w == s.mosaic.w && m.h == s.mosaic.h && m.same(s.mosaic, block) {
				n++
			}
		}
		return float64(n) >= sameFlash*float64(len(s.foreign))
	}), nil
}

// box is where the foreign part of a state is.
func (s *state) box() *Frame {
	left, top, right, bottom := s.mosaic.w, s.mosaic.h, 0, 0
	for _, block := range s.foreign {
		x, y := block%s.mosaic.w, block/s.mosaic.w
		left, top, right, bottom = min(left, x), min(top, y), max(right, x+1), max(bottom, y+1)
	}
	return &Frame{float64(left * blockSide), float64(top * blockSide), float64((right - left) * blockSide), float64((bottom - top) * blockSide)}
}

// flashes looks at the pictures on the way of every input. Frame by frame the app has time to finish between two frames, so only a play
// as it comes can show a flash; the old version's plays frame by frame still count as what is known. It answers the inputs that need
// another play before anybody can say so.
func (j *judge) flashes(before, after []*side) ([]string, error) {
	var seem []string
	for i, in := range before[0].Inputs {
		if i+1 >= len(j.out.Screens) {
			break
		}
		old := takesAt(before, i, false)
		plays := takesAt(after, i, true)
		if len(old) == 0 || len(plays) == 0 || !slices.Contains([]string{"tap", "swipe", "openUrl", "open"}, in.Verb) {
			continue
		}
		comes, err := j.comesEmpty(i, takesAt(before, i, true), plays)
		if err != nil {
			return nil, err
		}
		if comes == seemsEmpty {
			seem = append(seem, strconv.Itoa(i))
		}
		if comes != notEmpty {
			continue
		}
		s, err := flashOf(plays[0], old, keysOf(before[0], after[0], i))
		if err != nil {
			return nil, err
		}
		if s == nil {
			continue
		}
		if len(plays) < 2 {
			seem = append(seem, strconv.Itoa(i))
			continue
		}
		again := false
		for _, t := range plays[1:] {
			shows, err := t.shows(s)
			if err != nil {
				return nil, err
			}
			again = again || shows
		}
		says := "Another picture stands there for " + seconds(s.held) + " before the page does. The old version never shows it."
		if s.slides {
			says = "Something else stands on the page for " + seconds(s.held) + " while it slides in. The old version never shows it."
		}
		j.add(0, &found{at: i + 1, restless: !again, once: !again, raw: raw{kind: Flash, what: "A flash on the way to “" + clipped(j.out.Screens[i+1].Title, 60) + "”", was: "never there", now: "there for " + seconds(s.held),
			key: "flash " + strconv.Itoa(i), after: s.box(), says: says}})
		if again {
			j.show(i, plays[0].shots[s.shot].png)
		}
	}
	return seem, nil
}

// show gives the difference that was just listed the picture that stood on the way to the screen after input i.
func (j *judge) show(i int, png []byte) {
	name := fmt.Sprintf("pictures/%s%d.png", onTheWay, i+1)
	if j.out.way == nil {
		j.out.way = map[string][]byte{}
	}
	j.out.way[name] = png
	j.out.Differences[len(j.out.Differences)-1].Shown = &name
}

type emptiness int

const (
	notEmpty emptiness = iota
	seemsEmpty
	listedEmpty
)

// comesEmpty lists a page that comes in empty now and gets its content later, when it does so in two plays and is empty for clearly longer
// than ever on the old side. A page that hardly differs from the one before draws too little to tell, and what was not measured on the old side is no
// "never".
func (j *judge) comesEmpty(i int, old, now []*Take) (emptiness, error) {
	if len(old) == 0 {
		return notEmpty, nil
	}
	most, least, longest := 0.0, math.Inf(1), 0
	for _, t := range old {
		ms, _, known, err := t.empty()
		if err != nil || !known {
			return notEmpty, err
		}
		most = max(most, ms)
	}
	for n, t := range now {
		ms, shot, _, err := t.empty()
		if err != nil {
			return notEmpty, err
		}
		if least = min(least, ms); n == 0 {
			longest = shot
		}
	}
	if least < 2*most+clearlyEmpty {
		return notEmpty, nil
	}
	if len(old) < 2 || len(now) < 2 {
		return seemsEmpty, nil
	}
	title := clipped(j.out.Screens[i+1].Title, 60)
	j.add(0, &found{at: i + 1, raw: raw{kind: Flash, what: "“" + title + "” comes in empty", names: []string{title}, was: "bare for " + seconds(most), now: "bare for " + seconds(least), key: "empty " + strconv.Itoa(i),
		says: "The page is there first, and what is on it comes " + seconds(least-most) + " later."}})
	j.show(i, now[0].shots[longest].png)
	return listedEmpty, nil
}

// keysOf is where the keyboard lies on the screens before and after input i, on either side. Nil when it is on none.
func keysOf(a, b *side, i int) *Frame {
	for _, s := range []*side{a, b} {
		for n := i; n <= i+1 && n < len(s.screens); n++ {
			page := s.screens[n]
			for k := range page.Tree {
				if e := &page.Tree[k]; keyboard.MatchString(e.Class) && e.Frame.area() > 0 {
					return &Frame{0, e.Frame[1] - 60, float64(page.Picture.W), float64(page.Picture.H)} // with the bar over it
				}
			}
		}
	}
	return nil
}

// takesAt are the recordings of one input, of every play or only of those as they come.
func takesAt(plays []*side, input int, normal bool) []*Take {
	var out []*Take
	for _, p := range plays {
		if input+1 < len(p.Takes) && (!normal || !p.SteppedAt(input)) && !p.Takes[input+1].cut && len(p.Takes[input+1].shots) > 1 {
			out = append(out, p.Takes[input+1])
		}
	}
	return out
}

// Where a page has its words and pictures, it is bare while it comes in empty: nothing but the page's own ground. Most of such a page has
// to be bare for a state to count, and only blocks that the page draws and that did not stand there before.
const (
	leastDrawn = 40  // blocks that the page draws
	mostlyBare = 0.6 // of them
	// clearlyEmpty is ms: a busy computer brings a page's content a tenth of a second late now and then.
	clearlyEmpty = 150.0
)

// empty is how long most of the place of a page's content is bare on the way to it, in ms, and the longest of these pictures. It is
// not known for a page that draws next to nothing the one before did not have.
func (t *Take) empty() (ms float64, shot int, known bool, err error) {
	list, err := t.all()
	if err != nil || len(list) == 0 {
		return 0, 0, false, err
	}
	first, last := list[0], list[len(list)-1]
	if first.w != last.w || first.h != last.h {
		return 0, 0, false, nil
	}
	ground := last.ground()
	var drawn []int
	for block := statusBlocks * last.w; block < last.w*last.h; block++ {
		if !last.bare(ground, block) && !last.same(first, block) {
			drawn = append(drawn, block)
		}
	}
	if len(drawn) < leastDrawn {
		return 0, 0, false, nil
	}
	longest := 0.0
	for k := 1; k+1 < len(list); k++ {
		bare := 0
		for _, block := range drawn {
			if list[k].w == last.w && list[k].h == last.h && list[k].bare(ground, block) {
				bare++
			}
		}
		if float64(bare) < mostlyBare*float64(len(drawn)) {
			continue
		}
		held := t.shots[k+1].ms - t.shots[k].ms
		ms += held
		if held > longest {
			longest, shot = held, k
		}
	}
	return ms, shot, true, nil
}

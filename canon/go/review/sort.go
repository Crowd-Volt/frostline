package review

import (
	"cmp"
	"fmt"
	"math"
	"slices"
	"strconv"
	"strings"
)

// Kind is what differs about a thing.
type Kind string

// The kinds of difference.
const (
	Text    Kind = "text"
	Look    Kind = "look"
	Size    Kind = "size"
	New     Kind = "new"
	Gone    Kind = "gone"
	Moved   Kind = "moved"
	Timing  Kind = "timing"
	Area    Kind = "area" // a place that differs and belongs to no element
	Stopped Kind = "stopped"
	// Spacing is told to the outside as moved: it is one, only nobody can say what moved it.
	Spacing Kind = "spacing"
)

// raw is one difference as it was found.
type raw struct {
	before, after *Frame
	kind          Kind
	what          string
	was, now      string
	key           string // the same thing gets the same key on every screen and in every run
	says          string // one sentence for a person
	names         []string
	squeezed      bool // the same words have less width and no more height than before
	faint         bool // it could be read, and now it has nearly the colour of its ground: nobody asks for that
	along         bool // it came with something that was asked for, in the same row
}

// off is how far a colour may be from another one, of 255 for each part, and still be the same.
const off = 12

func apart(a *Picture, i int, b *Picture, j int) bool {
	i, j = i*3, j*3
	for k := range 3 {
		if d := int(a.rgb[i+k]) - int(b.rgb[j+k]); d > off || d < -off {
			return true
		}
	}
	return false
}

type colour struct {
	r, g, b int
	ok      bool
}

func (c colour) String() string {
	if !c.ok {
		return ""
	}
	return fmt.Sprintf("#%02x%02x%02x", c.r, c.g, c.b)
}

func colourAt(p *Picture, i int) colour {
	r, g, b := p.at(i)
	return colour{r, g, b, true}
}

func abs(v int) int { return max(v, -v) }

func near(a, b colour) bool {
	return !a.ok || !b.ok || abs(a.r-b.r) <= off && abs(a.g-b.g) <= off && abs(a.b-b.b) <= off
}

// mainColour is the colour most of these pixels have.
func mainColour(p *Picture, at []int) colour {
	n := map[colour]int{}
	var order []colour
	for _, i := range at {
		c := colourAt(p, i)
		if n[c] == 0 {
			order = append(order, c)
		}
		n[c]++
	}
	var best colour
	for _, c := range order {
		if n[c] > n[best] {
			best = c
		}
	}
	return best
}

// inkColour is the colour that stands out from the ground: ink on a button, or the line of an icon.
func inkColour(p *Picture, at []int, ground colour) colour {
	var best colour
	far := 60
	for _, i := range at {
		c := colourAt(p, i)
		if d := abs(c.r-ground.r) + abs(c.g-ground.g) + abs(c.b-ground.b); d > far {
			best, far = c, d
		}
	}
	return best
}

// Text that can be read has at least three times the light of its ground, or a third of it. Below about one and a half nobody reads it.
const (
	readable = 3.0
	faint    = 1.6
)

// contrast is how far the clearest colour stands out from the ground, from 1 to 21, as the rules for readable text on the web count it.
func contrast(p *Picture, at []int, ground colour) float64 {
	most, under := 1.0, ground.light()+0.05
	for _, i := range at {
		c := colourAt(p, i).light() + 0.05
		most = max(most, c/under, under/c)
	}
	return most
}

// fades is whether something that could be read has nearly the colour of its ground now. What is not there at all any more, or lies under
// something else, does not count: its old lines have to be there, only faint.
func (c *pair) fades(mine, there []int, sx, sy int, groundA, groundB colour) bool {
	if contrast(c.a.Picture, mine, groundA) < readable || contrast(c.b.Picture, there, groundB) >= faint {
		return false
	}
	lines, left := 0, 0
	for _, k := range mine {
		x, y := k%c.w+sx, k/c.w+sy
		if x < 0 || y < 0 || x >= c.w || y >= c.h || contrast(c.a.Picture, []int{k}, groundA) < readable {
			continue
		}
		lines++
		if q := colourAt(c.b.Picture, y*c.w+x); max(abs(q.r-groundB.r), abs(q.g-groundB.g), abs(q.b-groundB.b)) > 4 {
			left++
		}
	}
	return left*2 > lines
}

// light is how bright a colour is, from 0 to 1.
func (c colour) light() float64 {
	part := func(v int) float64 {
		x := float64(v) / 255
		if x <= 0.04045 {
			return x / 12.92
		}
		return math.Pow((x+0.055)/1.055, 2.4)
	}
	return 0.2126*part(c.r) + 0.7152*part(c.g) + 0.0722*part(c.b)
}

// pairElements pairs the elements of two trees: by id, then by words, then by place in the tree.
func pairElements(a, b []Element) map[int]int {
	out, taken := map[int]int{}, map[int]bool{}
	byKey := func(key func([]Element, int) string) {
		left, right := map[string][]int{}, map[string][]int{}
		for i := range a {
			if _, has := out[i]; !has {
				if k := key(a, i); k != "" {
					left[k] = append(left[k], i)
				}
			}
		}
		for j := range b {
			if !taken[j] {
				if k := key(b, j); k != "" {
					right[k] = append(right[k], j)
				}
			}
		}
		for k, is := range left {
			// The same name several times over, as in a list, pairs in reading order while the counts agree.
			if js := right[k]; len(js) == len(is) {
				for n, i := range is {
					out[i], taken[js[n]] = js[n], true
				}
			}
		}
	}
	byKey(func(t []Element, i int) string {
		if t[i].ID == "" {
			return ""
		}
		return t[i].Class + " " + t[i].ID
	})
	byKey(func(t []Element, i int) string {
		if t[i].words() == "" {
			return ""
		}
		return t[i].Class + " " + t[i].words()
	})
	byKey(placeOf)
	// Counts differ in a list that grew: keep the ones whose words and size still agree, nearest first.
	for i := range a {
		if _, has := out[i]; has {
			continue
		}
		best, least := -1, math.Inf(1)
		for j := range b {
			if taken[j] || b[j].Class != a[i].Class || b[j].words() != a[i].words() || b[j].ID != a[i].ID {
				continue
			}
			if d := distance(b[j].Frame[0]-a[i].Frame[0], b[j].Frame[1]-a[i].Frame[1]); d < least {
				best, least = j, d
			}
		}
		if best >= 0 {
			out[i], taken[best] = best, true
		}
	}
	return out
}

// placeOf is where an element sits in its tree, up to the nearest one with an id.
func placeOf(t []Element, i int) string {
	var out strings.Builder
	for k := i; k >= 0; k = t[k].Up {
		same := 0
		for q := range k {
			if t[q].Up == t[k].Up && t[q].Class == t[k].Class {
				same++
			}
		}
		out.WriteString(t[k].Class + " " + strconv.Itoa(same) + "/")
		if t[k].ID != "" {
			out.WriteString(t[k].ID)
			break
		}
	}
	return out.String()
}

// owners is which element each pixel belongs to: the deepest one that covers it. -1 is nobody.
func owners(tree []Element, w, h int) []int {
	out := slices.Repeat([]int{-1}, w*h)
	order := byDepth(tree)
	for _, i := range order {
		f := tree[i].Frame
		x0, x1 := max(0, int(round(f[0]))), min(w, int(round(f.right())))
		for y := max(0, int(round(f[1]))); y < min(h, int(round(f.bottom()))); y++ {
			for x := x0; x < x1; x++ {
				out[y*w+x] = i
			}
		}
	}
	return out
}

func byDepth(tree []Element) []int {
	order := make([]int, len(tree))
	for i := range order {
		order[i] = i
	}
	slices.SortStableFunc(order, func(p, q int) int { return cmp.Compare(tree[p].Depth, tree[q].Depth) })
	return order
}

func points(v float64) string { return number(tenth(math.Abs(v))) + " pt" }

// shift is a move in words for an agent: "8 pt down, 3 pt left".
func shift(dx, dy float64) string {
	var out []string
	if math.Abs(dy) >= 0.5 {
		out = append(out, points(dy)+pick(dy < 0, " up", " down"))
	}
	if math.Abs(dx) >= 0.5 {
		out = append(out, points(dx)+pick(dx < 0, " left", " right"))
	}
	return strings.Join(out, ", ")
}

func pick(yes bool, a, b string) string {
	if yes {
		return a
	}
	return b
}

func grown(a, b Frame) string {
	var out []string
	if d := b[2] - a[2]; math.Abs(d) > 0.6 {
		out = append(out, points(d)+pick(d > 0, " wider", " narrower"))
	}
	if d := b[3] - a[3]; math.Abs(d) > 0.6 {
		out = append(out, points(d)+pick(d > 0, " taller", " shorter"))
	}
	return strings.Join(out, ", ")
}

func spoken(little bool, words ...string) string {
	words = slices.DeleteFunc(words, func(s string) bool { return s == "" })
	return sentence(pick(little, "a little ", "") + strings.Join(words, " and "))
}

func sentence(text string) string {
	if text == "" {
		return ""
	}
	return capital(text) + "."
}

func capital(text string) string {
	for i := range text {
		if i > 0 {
			return strings.ToUpper(text[:i]) + text[i:]
		}
	}
	return strings.ToUpper(text)
}

func grew(a, b Frame) string {
	w, h := b[2]-a[2], b[3]-a[3]
	return spoken(math.Abs(w) < a[2]*0.12 && math.Abs(h) < a[3]*0.12,
		pick(math.Abs(w) > 0.6, pick(w > 0, "wider", "narrower"), ""), pick(math.Abs(h) > 0.6, pick(h > 0, "taller", "shorter"), ""))
}

func went(dx, dy float64) string {
	return spoken(distance(dx, dy) < 12,
		pick(math.Abs(dy) >= 0.5, pick(dy > 0, "lower", "higher"), ""), pick(math.Abs(dx) >= 0.5, pick(dx > 0, "further right", "further left"), ""))
}

// behaves says what a thing does now that it did not do before, and the other way round.
func behaves(was, now string) string {
	known := func(state string) (on, off string) {
		switch state {
		case "noint":
			return "It cannot be tapped now.", "It can be tapped now."
		case "axhidden":
			return "A screen reader skips it now.", "A screen reader reads it now."
		case "button":
			return "It is a button now.", "It is no longer a button."
		case "disabled":
			return "It is switched off now.", "It can be used now."
		}
		return "Now " + state + ".", "No longer " + state + "."
	}
	list := func(s string) []string {
		return slices.DeleteFunc(strings.Split(s, ", "), func(s string) bool { return s == "" })
	}
	p, q := list(was), list(now)
	var out []string
	for _, s := range q {
		if !slices.Contains(p, s) {
			on, _ := known(s)
			out = append(out, on)
		}
	}
	for _, s := range p {
		if !slices.Contains(q, s) {
			_, off := known(s)
			out = append(out, off)
		}
	}
	return strings.Join(out, " ")
}

func sizeOf(f Frame) string { return number(tenth(f[2])) + " by " + number(tenth(f[3])) + " pt" }

// touch is whether two places overlap.
func touch(f *Frame, g Frame) bool {
	return f != nil && f[0] < g.right() && g[0] < f.right() && f[1] < g.bottom() && g[1] < f.bottom()
}

// shares is whether most of the first place lies in the second.
func shares(f, g *Frame) bool {
	if f == nil || g == nil {
		return false
	}
	x := max(0, min(f.right(), g.right())-max(f[0], g[0]))
	y := max(0, min(f.bottom(), g.bottom())-max(f[1], g[1]))
	return x*y >= f.area()*0.6
}

func shape(text string) string { return digitRuns.ReplaceAllString(text, "0") }

// alreadyDoes is whether the old version differs from itself in this way.
func alreadyDoes(r *raw, self []*raw) bool {
	return slices.ContainsFunc(self, func(q *raw) bool {
		switch {
		case q.kind != r.kind:
			return false
		case r.kind == Area:
			return shares(r.before, q.before)
		case q.key != r.key:
			return false
		case r.kind == Text:
			// A clock that ticks is restless. The same line saying something else entirely is not, unless the old version does that too.
			return shape(q.was) != shape(q.now) || shape(q.was) == shape(r.now) || shape(q.now) == shape(r.now)
		case r.kind == Moved || r.kind == Size:
			return q.now == r.now || q.was == r.now
		}
		return true
	})
}

// sameThing is whether two differences say the same about the same element. One that is named by its own words is known by its place.
func sameThing(r, q *raw) bool {
	if q.kind != r.kind {
		return false
	}
	if r.kind != Area && q.key == r.key {
		return true
	}
	return shares(first(r.after, r.before), first(q.after, q.before))
}

func first(a, b *Frame) *Frame {
	if a != nil {
		return a
	}
	return b
}

// found is one difference on one screen.
type found struct {
	raw
	at int // which screen, from 0
	// restless: it is not the change's doing. The old version differs from itself here, or a second look did not show it.
	restless bool
	// once: a second look did not show it, and this page is the same in all plays of the old version. It may be a fault that comes now and then.
	once bool
}

// sortScreens is every difference between the two versions, screen by screen. Each list holds one or more plays of the same version.
// The old version is also compared with itself, and a second pair of plays must show the difference again.
func sortScreens(before, after [][]*Screen) []*found {
	var out []*found
	for i := range min(len(before[0]), len(after[0])) {
		one := before[0][i]
		var self []*raw
		var others []*Screen
		for _, play := range before[1:] {
			if i < len(play) {
				others = append(others, play[i])
				self = append(self, differences(one, play[i])...)
			}
		}
		now := differences(one, after[0][i])
		var again []*raw
		twice := len(before) > 1 && len(after) > 1 && i < len(before[1]) && i < len(after[1])
		if twice {
			again = differences(before[1][i], after[1][i])
		}
		for _, r := range now {
			once := twice && !slices.ContainsFunc(again, func(q *raw) bool { return q.key == r.key || sameThing(r, q) })
			out = append(out, &found{raw: *r, at: i, restless: alreadyDoes(r, self) || once, once: once && len(self) == 0})
		}
		for _, r := range again {
			if !slices.ContainsFunc(now, func(q *raw) bool { return sameThing(r, q) }) {
				out = append(out, &found{raw: *r, at: i, restless: true, once: len(self) == 0})
			}
		}
		// Said only when both looks show the same shift and the old version has no such shift of its own. If not, what moved is
		// listed anyway.
		s := spacing(one, after[0][i], now)
		if s == nil || twice && !steady(s, spacing(before[1][i], after[1][i], again)) || slices.ContainsFunc(others, func(p *Screen) bool {
			own := spacing(one, p, differences(one, p))
			return own != nil && own.key == s.key
		}) {
			continue
		}
		out = append(out, &found{raw: *s, at: i})
	}
	atRandom(out, before[0], after[0])
	return out
}

// atRandom finds the things of which there are several on a screen and that come out differently by themselves, such as a picture that a list
// draws by chance for each of its rows. Two plays of each side can agree by chance on one of them, and it still says nothing.
func atRandom(list []*found, before, after []*Screen) {
	shows := func(f *found) bool { return f.kind == New || f.kind == Gone || f.kind == Look }
	several := func(f *found) bool {
		for _, s := range []*Screen{before[f.at], after[f.at]} {
			n := 0
			for i := range s.Tree {
				if callIt(s.Tree, i) == f.what {
					n++
				}
			}
			if n > 1 {
				return true
			}
		}
		return false
	}
	wild := map[string]bool{}
	for _, f := range list {
		if f.restless && shows(f) && !wild[f.what] {
			wild[f.what] = several(f)
		}
	}
	for _, f := range list {
		if shows(f) && wild[f.what] { // also where only one of them is left
			f.restless = true
		}
	}
}

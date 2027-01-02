package review

import (
	"cmp"
	"errors"
	"fmt"
	"maps"
	"math"
	"slices"
	"strconv"
	"strings"

	"frostline/domain/lazyre"
)

// Input is one step that changes the phone.
type Input struct {
	At     *[2]float64 `json:"at,omitempty"` // where a tap landed, in points
	Verb   string      `json:"verb"`
	Target string      `json:"target"`
}

// into is an input in words: "tap Cart".
func (i Input) into() string { return strings.TrimSpace(i.Verb + " " + i.Target) }

// Trouble is what a side reported by itself during a play: the app ended, or an error the app showed or wrote down.
type Trouble struct {
	Kind Kind   `json:"kind"` // Crash or Failed
	Says string `json:"says"`
}

// Played is one play of one version. Takes holds one recording for the first screen, one for each input, and one for the last screen when
// the steps got that far.
type Played struct {
	Stopped  *Stop      `json:"stopped"`
	Takes    []*Take    `json:"-"`
	Inputs   []Input    `json:"inputs"`
	Effect   []float64  `json:"effect"` // for each input, ms from the input to the first change on the screen; below zero when nobody knows
	Troubles []Trouble  `json:"troubles"`
	Ran      [][]string `json:"ran,omitempty"` // what the app itself says ran (README: what ran), before the first input and after each
	StepsAt  []bool     `json:"steps_at"`      // of a stepped play, for each input in turn; none: all of them
	Stepped  bool       `json:"stepped"`       // the screen's clock was moved on one frame at a time
	Short    bool       `json:"short"`         // it ended on purpose after the input it was played for: it says nothing about the screens
	Recorded bool       `json:"recorded"`      // a script's own recordings: one for each step and none beside them
	Kept     int        `json:"kept"`          // how many recordings it has; none when the app ended before its first screen
}

// Round is one way to look at both versions: as the app comes, in the dark, with large text, on a slow connection.
type Round struct {
	Name   string    `json:"name"`
	Before []*Played `json:"before"`
	After  []*Played `json:"after"`
}

// Want is what has to be played once more before anybody reads the answer.
type Want struct {
	Inputs string // only these inputs count, their numbers from 0 with a space between: a play may end after the last of them
	Round  int
	Times  bool // for the time from a tap to the page, as ever; false: frame by frame at Inputs, or without any the whole steps again
}

// ErrPlays is a set of plays that is no review: one side has none, or its recordings do not belong to its steps.
var ErrPlays = errors.New("each version has to be played at least once")

type side struct {
	*Played
	screens []*Screen
}

// screens are the screens between the inputs. The screen after each input is what the next take opens on, so a slow answer is in it.
func (p *Played) screens() ([]*Screen, error) {
	if p.Recorded {
		return p.recorded()
	}
	if len(p.Takes) == 0 && p.Stopped != nil { // it did not come to its first screen
		return nil, nil
	}
	if p.Short {
		return nil, nil
	}
	n := len(p.Takes) - 1
	if n < 1 && p.Stopped == nil || n < 0 {
		return nil, ErrPlays
	}
	count := n
	if p.Stopped != nil {
		count++
	}
	out := make([]*Screen, count)
	for i := range out {
		var err error
		if i < n-1 || p.Stopped == nil {
			out[i], err = p.Takes[i+1].Opens()
		} else {
			out[i], err = p.Takes[i].Closes()
		}
		if err != nil {
			return nil, err
		}
	}
	return out, nil
}

// recorded are the screens of a script's own recordings: what the first one opens on, and what each closes on.
func (p *Played) recorded() ([]*Screen, error) {
	if len(p.Takes) == 0 {
		return nil, ErrPlays
	}
	out := make([]*Screen, 1, len(p.Takes)+1)
	var err error
	if out[0], err = p.Takes[0].Opens(); err != nil {
		return nil, err
	}
	for _, t := range p.Takes {
		s, err := t.Closes()
		if err != nil {
			return nil, err
		}
		out = append(out, s)
	}
	return out, nil
}

// SteppedAt is whether an input went frame by frame.
func (p *Played) SteppedAt(input int) bool {
	if len(p.StepsAt) == 0 { // the whole play
		return p.Stepped
	}
	return p.Stepped && input < len(p.StepsAt) && p.StepsAt[input]
}

// Unsettled are the inputs whose movement has to be read frame by frame: all but those that move in neither version, and those that move
// the same in both as they come. An agreement of two plays at their own pace is no chance; a difference between them mostly is.
// all is said of sides that did not do the same inputs.
func Unsettled(before, after *Played) (inputs string, all bool) {
	if !slices.EqualFunc(before.Inputs, after.Inputs, func(a, b Input) bool { return a.Verb == b.Verb }) || len(before.Takes) != len(after.Takes) {
		return "", true
	}
	var out []string
	for i := range before.Inputs {
		if i+1 >= len(before.Takes) {
			break
		}
		p, q := before.Takes[i+1], after.Takes[i+1]
		if p.cut || q.cut || !settledBy(p.motion, q.motion) {
			out = append(out, strconv.Itoa(i))
		}
	}
	return strings.Join(out, " "), false
}

func settledBy(p, q *Moving) bool {
	if p == nil || q == nil {
		return p == q
	}
	if p.Glide == 0 && q.Glide == 0 {
		return true
	}
	return min(len(p.travel), len(q.travel)) >= 8 && motionDiffers(p, q) == nil
}

// movings are how one input's screen moved in the stepped plays that caught all of it.
func movings(plays []*side, take int) []*Moving {
	var out []*Moving
	for _, p := range plays {
		if p.SteppedAt(take-1) && take < len(p.Takes) && p.Takes[take].motion != nil && !p.Takes[take].cut {
			m := *p.Takes[take].motion
			m.take = p.Takes[take].ID
			out = append(out, &m)
		}
	}
	return out
}

// judge puts one answer together.
type judge struct {
	out   *Answer
	merge map[string]int // a difference that was seen already, by what it is
	wants []Want
	meant []string
}

// Judge sorts everything that differs between the two versions, over all rounds, and says what it wants to see once more. The first
// round is the app as it comes, and the first play of each side in it is a normal one. Judge writes no file: a screen's picture is
// named by Pictures.
func Judge(meant []string, rounds []*Round) (*Answer, []Want, error) {
	j := &judge{meant: meant, merge: map[string]int{}, out: &Answer{Format: Format, Meant: orEmpty(meant), Unchanged: []string{}, Rounds: []string{},
		Screens: []ScreenRow{}, Differences: []Difference{}, Motions: []MotionRow{}, Times: []TimeRow{}, NotLooked: []string{}, Unsure: []string{}}}
	for n, r := range rounds {
		j.out.Rounds = append(j.out.Rounds, r.Name)
		if err := j.round(n, r); err != nil {
			return nil, nil, err
		}
	}
	j.ran(rounds)
	if len(rounds) > 0 { // a script's own recordings are always one of each side, and it knows
		j.out.single = len(rounds[0].Before) == 1 && len(rounds[0].After) == 1 && !rounds[0].After[0].Recorded
	}
	for _, m := range meant {
		if !slices.ContainsFunc(j.out.Differences, func(d Difference) bool { return covers(m, d.Names) }) {
			j.out.Unchanged = append(j.out.Unchanged, m)
		}
	}
	order := map[Group]int{Surprise: 0, Asked: 1, OnlyMoved: 2, Restless: 3, SameGroup: 4}
	slices.SortStableFunc(j.out.Differences, func(p, q Difference) int {
		if d := order[p.Group] - order[q.Group]; d != 0 {
			return d
		}
		return cmp.Or(first3(p.Kind)-first3(q.Kind), p.Screen-q.Screen, cmp.Compare(furthest(&q), furthest(&p)), letter(p.What)-letter(q.What))
	})
	for i := range j.out.Differences {
		j.out.Differences[i].ID = fmt.Sprintf("d%d", i+1)
	}
	return j.out, j.wants, nil
}

// ran gathers what the new version says ran, by the screen it ran on the way to, over all plays. Without a word of it the answer has none.
func (j *judge) ran(rounds []*Round) {
	for _, r := range rounds {
		for _, p := range r.After {
			for i, names := range p.Ran {
				for len(j.out.Ran) <= i {
					j.out.Ran = append(j.out.Ran, []string{})
				}
				j.out.Ran[i] = unique(append(j.out.Ran[i], names...))
			}
		}
	}
}

// furthest is how far something only moved. What went furthest comes first: it is mostly the cause, and the rest made room for it.
func furthest(d *Difference) float64 {
	if d.Group != OnlyMoved || d.Before == nil || d.After == nil {
		return 0
	}
	return round(gone(d.Before[:], d.After[:]))
}

func orEmpty(list []string) []string {
	if list == nil {
		return []string{}
	}
	return list
}

// first3 puts first what nobody may miss: the app ended, an error, a button that does nothing. What only became larger, smaller or
// closer comes last: mostly something else pushed it.
func first3(k Kind) int {
	if n := slices.Index([]Kind{Crash, Failed, NoEffect, Stopped}, k); n >= 0 {
		return n
	}
	if k == Size || k == Moved {
		return 5
	}
	return 4
}

func sidesOf(plays []*Played) ([]*side, error) {
	if len(plays) == 0 {
		return nil, ErrPlays
	}
	out := make([]*side, len(plays))
	for i, p := range plays {
		screens, err := p.screens()
		if err != nil {
			return nil, err
		}
		out[i] = &side{p, screens}
	}
	return out, nil
}

// Main is the play of a side whose screens are compared and shown: the first that got to the end, or the first when none did.
func Main(plays []*Played) *Played {
	for _, p := range plays {
		if p.Stopped == nil && !p.Short {
			return p
		}
	}
	return plays[0]
}

// once leaves out the plays of a side that stopped while another got to the end: nobody can say that the version did it. It says so, and
// wants another play when one is left to look at.
func (j *judge) once(round int, name string, plays []*side) []*side {
	good := slices.DeleteFunc(slices.Clone(plays), func(p *side) bool { return p.Stopped != nil })
	if len(good) == 0 || len(good) == len(plays) {
		return plays
	}
	for _, p := range plays {
		if p.Stopped != nil {
			j.unsure(fmt.Sprintf("The %s version stopped at %s once and got to the end another time.", name, p.Stopped.Step))
		}
	}
	if len(good) == 1 {
		j.wants = append(j.wants, Want{Round: round})
	}
	return good
}

func (j *judge) unsure(said string) {
	if said = Plain(said, 300); !slices.Contains(j.out.Unsure, said) {
		j.out.Unsure = append(j.out.Unsure, said)
	}
}

// nowAndThen says, page by page, what the new version did in one play and not in another while the old one was the same each time. It is no
// surprise, since chance does that too. A fault that comes now and then looks just so, and nobody could know of it otherwise.
func (j *judge) nowAndThen(a *side, list []*found) {
	for i := range a.screens {
		var whats []string
		for _, f := range list {
			if f.once && f.at == i && f.kind != Moved {
				whats = unique(append(whats, "“"+clipped(f.what, 40)+"”"))
			}
		}
		if len(whats) > 0 {
			more := pick(len(whats) > 2, fmt.Sprintf(" and %d more", len(whats)-2), "")
			j.unsure(fmt.Sprintf("On “%s” the new version did not look the same in each play, and the old one did: %s%s.", clipped(a.screens[i].Called, 60), strings.Join(whats[:min(len(whats), 2)], ", "), more))
		}
	}
}

// completeFirst are all plays, those that went through all the steps before the others: the first one says which inputs there are.
func completeFirst(plays []*side) []*side {
	out := slices.Clone(plays)
	slices.SortStableFunc(out, func(p, q *side) int {
		return cmp.Compare(pick(p.Short || p.Stopped != nil, "1", "0"), pick(q.Short || q.Stopped != nil, "1", "0"))
	})
	return out
}

// whole are the plays that went through all the steps, or as far as they got.
func whole(plays []*side) []*side {
	return slices.DeleteFunc(slices.Clone(plays), func(p *side) bool { return p.Short })
}

func screensOf(plays []*side) [][]*Screen {
	out := make([][]*Screen, len(plays))
	for i, p := range plays {
		out[i] = p.screens
	}
	return out
}

func (j *judge) round(n int, r *Round) error {
	before, err := sidesOf(r.Before)
	if err != nil {
		return err
	}
	after, err := sidesOf(r.After)
	if err != nil {
		return err
	}
	allBefore, allAfter := completeFirst(before), completeFirst(after)
	before, after = whole(before), whole(after)
	if len(before) == 0 || len(after) == 0 {
		return ErrPlays
	}
	reports := after
	before, after = j.once(n, "old", before), j.once(n, "new", after)
	a, b := before[0], after[0]
	if n == 0 {
		j.titles(a, b)
	}
	// After a button that does nothing, or an app that ended, every screen differs for that one reason. It is said once.
	end := j.troubles(n, before, reports)
	end = min(end, j.effects(n, before, after, end))
	list := slices.DeleteFunc(sortScreens(screensOf(before), screensOf(after)), func(f *found) bool { return f.at >= end })
	list = partOfWords(list)
	j.nowAndThen(a, list)
	if n == 0 && a.Stopped == nil && b.Stopped == nil && len(a.screens) != len(b.screens) {
		j.unsure(fmt.Sprintf("The old version came by %d screens and the new one by %d: one of them left out a step that may be left out, so from there on other pages may stand beside each other.",
			len(a.screens), len(b.screens)))
	}
	j.along(list)
	for _, f := range j.fold(before[0], after[0], list, end) {
		j.add(n, f)
	}
	j.stopped(n, before, after)
	if n == 0 {
		j.motions(allBefore, allAfter)
		late := j.times(allBefore, allAfter)
		flash, err := j.flashes(allBefore, allAfter)
		if err != nil {
			return err
		}
		if seem := unique(append(late, flash...)); len(seem) > 0 {
			j.wants = append(j.wants, Want{Times: true, Inputs: strings.Join(seem, " ")})
		}
	} else if len(before) == 1 && slices.ContainsFunc(j.out.Differences, func(d Difference) bool {
		// Something shows in this round only. It has to show twice, and the old version must not do it by itself.
		return d.Group != Restless && d.Group != OnlyMoved && !slices.Contains(d.Rounds, 0)
	}) {
		j.wants = append(j.wants, Want{Round: n})
	}
	return nil
}

// mostWords is how many of a screen's words an answer keeps.
const mostWords = 80

// reads is every text of a screen once, without the phone's own.
func (s *Screen) reads() []string {
	out := []string{}
	for i := range s.Tree {
		if w := Plain(s.Tree[i].words(), 160); w != "" && len(out) < mostWords && !isSystem(s.Tree, i) && !slices.Contains(out, w) {
			out = append(out, w)
		}
	}
	return out
}

// touched is the thing a tap landed on: the smallest one with words of its own under the finger.
func touched(p *side, input int) *Touch {
	if input >= len(p.Inputs) || input >= len(p.screens) || p.Inputs[input].At == nil {
		return nil
	}
	at, tree := p.Inputs[input].At, p.screens[input].Tree
	out := &Touch{Point: *at}
	least := math.Inf(1)
	for i := range tree {
		f := &tree[i].Frame
		if at[0] < f[0] || at[0] > f.right() || at[1] < f[1] || at[1] > f.bottom() || f.area() >= least || tree[i].words() == "" && tree[i].ID == "" || isSystem(tree, i) {
			continue
		}
		least, out.Frame, out.Label = f.area(), f, Plain(tree[i].words(), 120)
	}
	return out
}

func (j *judge) titles(a, b *side) {
	for i := range max(len(a.screens), len(b.screens)) {
		row := ScreenRow{}
		switch {
		case i < len(a.screens):
			row.Title = a.screens[i].Called
		default:
			row.Title = b.screens[i].Called
		}
		if i > 0 {
			inputs := a.Inputs
			if i > len(inputs) {
				inputs = b.Inputs
			}
			if i <= len(inputs) {
				row.Into = inputs[i-1].into()
				row.By = touched(a, i-1)
				if by := touched(b, i-1); by != nil {
					row.By = by
				}
			}
		}
		for n, s := range []*side{a, b} {
			row.Words[n] = []string{}
			if i < len(s.screens) {
				row.Words[n] = s.screens[i].reads()
			}
		}
		j.out.Screens = append(j.out.Screens, row)
	}
	if first := slices.Concat(b.screens, a.screens); len(first) > 0 {
		j.out.Points = [2]int{first[0].Picture.W, first[0].Picture.H}
	}
}

// add lists one difference, or adds a screen or a round to one that is listed already.
func (j *judge) add(round int, f *found) {
	kind := f.kind
	if kind == Spacing {
		kind = Moved // only nobody can say what moved it
	}
	key := fmt.Sprintf("%s %s %s %t", f.kind, f.key, f.now, f.restless)
	if n, has := j.merge[key]; has {
		d := &j.out.Differences[n]
		if !slices.Contains(d.Screens, f.at) {
			d.Screens = append(d.Screens, f.at)
		}
		if !slices.Contains(d.Rounds, round) {
			d.Rounds = append(d.Rounds, round)
		}
		return
	}
	group := Surprise
	switch {
	case f.restless:
		group = Restless
	case j.isMeant(f):
		group = Asked
	case f.kind == Moved:
		group = OnlyMoved
	}
	if f.squeezed && !strings.HasSuffix(f.says, mayBeCut) {
		f.says += mayBeCut
	}
	j.merge[key] = len(j.out.Differences)
	j.out.Differences = append(j.out.Differences, Difference{Group: group, Kind: kind, What: Plain(f.what, 120), Says: Plain(f.says, 300), Was: Plain(f.was, 200),
		Now: Plain(f.now, 400), Names: plainNames(f.names), Screen: f.at, Screens: []int{f.at}, Rounds: []int{round}, Before: f.before, After: f.after, Once: f.restless && f.once})
}

func plainNames(names []string) []string {
	out := make([]string, 0, len(names))
	for _, n := range names {
		out = append(out, Plain(n, 200))
	}
	return unique(out)
}

// Plain is a text from an app or a file, safe to print: one line, no control characters and none that turn the writing around.
func Plain(text string, most int) string {
	return cut(trim(strings.Map(func(r rune) rune {
		if r < 0x20 || r >= 0x7f && r <= 0x9f || r == 0x200e || r == 0x200f || r >= 0x202a && r <= 0x202e || r >= 0x2066 && r <= 0x2069 {
			return ' '
		}
		return r
	}, text)), most)
}

// acts is whether an input changed anything a person sees.
func acts(p *side, i int) bool {
	return i+1 < len(p.screens) && len(differences(p.screens[i], p.screens[i+1])) > 0
}

// never is a place behind every screen.
const never = math.MaxInt

// effects lists the taps that change the screen of the old version in every play and that of the new one in none. It answers the first
// screen that such a tap keeps from coming. From the screen end on, something else did.
func (j *judge) effects(round int, before, after []*side, end int) int {
	a, b := before[0], after[0]
	for i, in := range a.Inputs {
		if in.Verb != "tap" || i >= len(b.Inputs) || b.Inputs[i].Verb != "tap" || i+1 >= min(len(a.screens), len(b.screens), end) {
			continue
		}
		if slices.ContainsFunc(after, func(p *side) bool { return acts(p, i) }) || slices.ContainsFunc(before, func(p *side) bool { return !acts(p, i) }) {
			continue
		}
		r := raw{kind: NoEffect, what: in.Target, names: []string{in.Target}, was: "changes the screen", now: "nothing happens",
			key: fmt.Sprintf("noeffect %d", i), says: "Tapping it does nothing now. Before, it changed the screen."}
		if r.what == "" {
			r.what = "The button"
		}
		if to := a.screens[i+1].Called; to != a.screens[i].Called {
			r.was, r.says = "opens “"+to+"”", "Tapping it does nothing now. Before, “"+to+"” came."
		}
		r.before = placeNamed(a.screens[i].Tree, in.Target)
		r.after = placeNamed(b.screens[i].Tree, in.Target)
		j.add(round, &found{at: i, raw: r})
		return i + 1
	}
	return never
}

// placeNamed is where the element of this name is, nil when none has it.
func placeNamed(tree []Element, name string) *Frame {
	for i := range tree {
		if name != "" && (tree[i].Label == name || tree[i].ID == name) {
			return &tree[i].Frame
		}
	}
	return nil
}

// foldFrom is how many things of one kind on one screen are one line: a list that did not come is one thing to a person, not ten.
const foldFrom = 4

// foldWords is the same for words that are others.
const foldWords = 6

// partOfWords leaves out what a difference in the words of a row or a button says already: "Basil, Kitchen, Today" is now "Basil, Kitchen,
// 2 days ago", so inside it "Today" is gone, "2 days ago" is new, and the words beside them have another width.
func partOfWords(list []*found) []*found {
	return slices.DeleteFunc(slices.Clone(list), func(f *found) bool {
		if f.kind != Gone && f.kind != New && f.kind != Size && f.kind != Moved {
			return false
		}
		return slices.ContainsFunc(list, func(of *found) bool {
			if of == f || of.kind != Text || of.at != f.at || of.restless != f.restless || !sits(f.before, of.before) || !sits(f.after, of.after) ||
				!strings.Contains(of.was, f.what) && !strings.Contains(of.now, f.what) {
				return false
			}
			of.names = unique(append(of.names, f.names...))
			return true
		})
	})
}

// sits is whether a frame, if there is one, lies in another.
func sits(f, in *Frame) bool {
	return f == nil || in != nil && f[0] >= in[0]-1 && f[1] >= in[1]-1 && f.right() <= in.right()+1 && f.bottom() <= in.bottom()+1
}

// fold makes, for the screens before end, one line of a whole screen that is another one, and one of many things that came or went together.
func (j *judge) fold(a, b *side, list []*found, end int) []*found {
	other := map[int]bool{}
	var out []*found
	for i := range min(len(a.screens), len(b.screens), end) {
		if f := anotherScreen(a.screens[i], b.screens[i], i); f != nil && !slices.ContainsFunc(list, func(q *found) bool { return q.at == i && q.restless && (q.kind == Gone || q.kind == New) }) {
			other[i] = true
			out = append(out, f)
		}
	}
	type group struct {
		kind Kind
		says string // many things that got larger or got another colour in the same way
		at   int
	}
	groupOf := func(f *found) group {
		if f.kind == Size || f.kind == Look {
			return group{f.kind, fmt.Sprint(f.says, f.squeezed), f.at}
		}
		return group{kind: f.kind, at: f.at}
	}
	many := map[group][]*found{}
	for _, f := range list {
		if !other[f.at] && !f.restless && slices.Contains([]Kind{Gone, New, Text, Size, Look}, f.kind) && !j.isMeant(f) {
			many[groupOf(f)] = append(many[groupOf(f)], f)
		}
	}
	for _, f := range list {
		g := many[groupOf(f)]
		from := foldFrom
		if f.kind == Text {
			from = foldWords
		}
		switch {
		case other[f.at] && !f.restless:
		case len(g) < from || !slices.Contains(g, f):
			out = append(out, f)
		case g[0] == f:
			out = append(out, together(g))
		}
	}
	return out
}

// along finds the words that came with something new that was asked for: who asks for a line "Stands in" gets the room's name in the same row,
// and does not name it. The old version had neither. A button in that row did not come by itself, so it stays a surprise.
func (j *judge) along(list []*found) {
	fresh := func(f *found) bool { return f.kind == New && f.before == nil && f.after != nil && !f.restless }
	row := func(p, q *Frame) bool {
		return min(p.bottom(), q.bottom())-max(p[1], q[1]) >= 0.8*max(p[3], q[3])
	}
	for _, f := range list {
		if !fresh(f) || j.isMeant(f) || sortWord.MatchString(tidy(f.what)) {
			continue
		}
		n := slices.IndexFunc(list, func(m *found) bool {
			return m.at == f.at && fresh(m) && !m.along && j.isMeant(m) && row(m.after, f.after)
		})
		if n >= 0 {
			f.along, f.says = true, "It is new, beside “"+clipped(list[n].what, 40)+"”."
		}
	}
}

func (j *judge) isMeant(f *found) bool {
	return asks(f.kind) && !f.faint && (f.along || slices.ContainsFunc(j.meant, func(m string) bool { return covers(m, f.names) }))
}

// together is many things that came or went or changed in the same way on one screen, as one line that has the names of all.
func together(g []*found) *found {
	g = slices.Clone(g)
	slices.SortStableFunc(g, func(p, q *found) int { return cmp.Compare(letter(p.what), letter(q.what)) })
	first := *g[0]
	place := func(r *raw) *Frame { return pickFrame(first.kind == Gone, r.before, r.after) }
	box := *place(&first.raw)
	said, whats := []string{}, make([]string, 0, len(g))
	first.names = nil
	for _, f := range g {
		whats = append(whats, f.what)
		q := place(&f.raw)
		x, y := min(box[0], q[0]), min(box[1], q[1])
		box = Frame{x, y, max(box.right(), q.right()) - x, max(box.bottom(), q.bottom()) - y}
		first.names = append(first.names, f.names...)
		if len(said) < 3 {
			said = append(said, "“"+clipped(f.what, 40)+"”")
		}
	}
	first.names = unique(first.names)
	first.what = fmt.Sprintf("%d things", len(g))
	all := first.what
	are := "look different"
	if first.kind == Gone {
		are, first.before = "are gone", &box
	}
	if first.kind == New {
		are, first.after = "are new", &box
	}
	if first.faint {
		are = "can hardly be seen any more: they have nearly the colour of their ground"
	}
	if first.kind == Size {
		are = "are " + strings.ToLower(strings.TrimSuffix(first.says, "."))
	}
	first.says = fmt.Sprintf("%s and %d more %s.", strings.Join(said, ", "), len(g)-len(said), are)
	first.was, first.now = pick(first.kind == Gone, all, ""), pick(first.kind == New, all, "")
	first.key = fmt.Sprintf("together %s %s %s", first.kind, are, strings.Join(whats, "|"))
	if first.squeezed {
		first.says += mayBeCut
	}
	if first.kind == Text {
		top := g[0]
		first.what, first.was, first.now = top.what, top.was, top.now
		first.says = fmt.Sprintf("%s %d more texts on this page are others too.", top.says, len(g)-1)
	}
	return &first
}

const mayBeCut = " Some words may be cut off."

// letter is 1 for a name of a single letter, such as the one in a round picture: it says little, so it comes after the others.
func letter(name string) int {
	if len([]rune(name)) < 2 {
		return 1
	}
	return 0
}

func pickFrame(yes bool, a, b *Frame) *Frame {
	if yes {
		return a
	}
	return b
}

// anotherScreen: the new version shows another screen here, when hardly anything with a name is on both.
func anotherScreen(a, b *Screen, at int) *found {
	named := func(t []Element) map[string]bool {
		out := map[string]bool{}
		for i := range t {
			if w := t[i].words(); w != "" && !isSystem(t, i) {
				out[w] = true
			}
		}
		return out
	}
	p, q := named(a.Tree), named(b.Tree)
	both := 0
	for w := range p {
		if q[w] {
			both++
		}
	}
	if a.Title == b.Title || len(p) < 3 || len(q) < 3 || both*5 > min(len(p), len(q)) {
		return nil
	}
	whole := Frame{0, 0, float64(a.Picture.W), float64(a.Picture.H)}
	names := append(slices.Sorted(maps.Keys(p)), slices.Sorted(maps.Keys(q))...)
	return &found{at: at, raw: raw{kind: Gone, what: a.Called, names: unique(append([]string{a.Called, b.Called}, names[:min(len(names), 60)]...)), was: a.Called, now: b.Called,
		before: &whole, after: &whole, key: "another screen", says: "Another screen comes here: “" + b.Called + "”, and not “" + a.Called + "”."}}
}

// causes is an error as the languages write it, with its name first.
var causes = lazyre.New(`[A-Z][A-Za-z]*(?:Error|Exception): `) //nolint:gochecknoglobals // a constant pattern

// cause is the innermost error in a text: React Native writes one three times, each time with more around it.
func cause(text string) string {
	all := causes.FindAllStringIndex(text, -1)
	if len(all) == 0 {
		return text
	}
	return strings.TrimRight(text[all[len(all)-1][0]:], " ]}")
}

// troubles lists what the new version reported and the old one never does: the app ended, an error on the screen or in its own log. What
// came in one play of several came by itself.
// It answers the first screen an app that ended kept from coming.
func (j *judge) troubles(round int, before, after []*side) int {
	named := func(t Trouble) string { return string(t.Kind) + shape(cause(t.Says)) }
	had := map[string]bool{}
	for _, p := range before {
		for _, t := range p.Troubles {
			had[named(t)] = true
		}
	}
	end, count, ended := never, map[string]int{}, map[string]bool{}
	for _, p := range after {
		own := map[string]bool{}
		for _, t := range p.Troubles {
			if key := named(t); !own[key] {
				own[key] = true
				count[key]++
			}
			ended[shape(cause(t.Says))] = ended[shape(cause(t.Says))] || t.Kind == Crash
		}
	}
	for _, p := range after {
		for _, t := range p.Troubles {
			if t.Kind != Crash && ended[shape(cause(t.Says))] {
				continue // the same error ended the app: that is said
			}
			key, says := named(t), t.Says
			what, at, own := "The app reports an error", max(len(p.screens)-1, 0), had[key] || len(after) > 1 && count[key] < 2
			if t.Kind == Crash {
				what = "The app ends by itself"
				if !own {
					end = min(end, max(at, 1))
				}
				if when, _, more := strings.Cut(says, ". "); more && cause(says) != says { // the first words say when, and what ended it stands at the end
					says = when + ". " + cause(says)
				}
			} else {
				says = cause(says)
			}
			j.add(round, &found{at: at, restless: own, once: !had[key], raw: raw{kind: t.Kind, what: what, was: "does not", now: says,
				key: "trouble " + shape(cause(t.Says)), says: Plain(says, 300)}})
		}
	}
	return end
}

// stopped says which side did not get to the end of the steps.
func (j *judge) stopped(round int, before, after []*side) {
	a, b := before[0], after[0]
	if j.out.Stopped != nil {
		return
	}
	switch {
	case a.Stopped != nil:
		j.out.Stopped = a.Stopped
		j.out.Stopped.Side, j.out.Stopped.Screen = "before", len(a.screens)-1
	case b.Stopped != nil:
		j.out.Stopped = b.Stopped
		j.out.Stopped.Side, j.out.Stopped.Screen = "after", max(len(b.screens)-1, 0)
		if slices.ContainsFunc(j.out.Differences, func(d Difference) bool {
			return d.Group == Surprise && (d.Kind == Crash || d.Kind == NoEffect && slices.Contains(d.Screens, j.out.Stopped.Screen-1))
		}) {
			return // said already, and better
		}
		j.add(round, &found{at: j.out.Stopped.Screen, raw: raw{kind: Stopped, what: "The new version stops at " + b.Stopped.Step, was: "goes on", now: b.Stopped.Says,
			key: "stopped", says: "The same steps still work on the old version."}})
	}
}

// asItComes are the motions of one input in the plays that did not go frame by frame.
func asItComes(plays []*side, take int) *Moving {
	for _, p := range plays {
		if !p.SteppedAt(take-1) && take < len(p.Takes) && p.Takes[take].motion != nil && !p.Takes[take].cut {
			m := *p.Takes[take].motion
			m.take = p.Takes[take].ID
			return &m
		}
	}
	return nil
}

// motions compares how each tap's screen moves, in the plays that went frame by frame. Two motions that are the same as they come need no
// such play.
func (j *judge) motions(before, after []*side) {
	var seem []string
	for i, in := range before[0].Inputs {
		p, q := movings(before, i+1), movings(after, i+1)
		if i+1 >= len(j.out.Screens) || in.Verb != "tap" {
			continue
		}
		read := len(p) > 0 && len(q) > 0
		j.out.looked = j.out.looked || read
		if !read {
			a, b := asItComes(before, i+1), asItComes(after, i+1)
			if a == nil && b == nil {
				j.out.looked = true
				continue
			}
			if a == nil || b == nil || !settledBy(a, b) {
				j.out.unread = true
				continue
			}
			j.out.looked = true
			if a.Glide == 0 {
				continue
			}
			p, q = []*Moving{a}, []*Moving{b}
		}
		title := j.out.Screens[i+1].Title
		row := MotionRow{Screen: i + 1, What: Plain(q[0].What, 80), Group: SameGroup, Before: motionSideOf(p[0]), After: motionSideOf(q[0]), Stepped: read}
		if row.What == "" {
			row.What = "The screen"
		}
		if f := sortMotion(p, q, title, i+1); f != nil {
			j.add(0, f)
			if !f.restless {
				row.Group = j.out.Differences[len(j.out.Differences)-1].Group
				if len(p) < 2 || len(q) < 2 {
					seem = append(seem, strconv.Itoa(i))
				}
			}
		}
		j.out.Motions = append(j.out.Motions, row)
	}
	if len(seem) > 0 { // a motion that seems to differ is stepped once more on both versions before anyone reads about it
		j.wants = append(j.wants, Want{Inputs: strings.Join(seem, " ")})
	}
}

func motionSideOf(m *Moving) *MotionSide {
	return &MotionSide{Frames: []MotionFrame{}, Curve: m.Curve, Glide: m.Glide, Settles: tenth(m.Settled - m.Start), Recording: m.take, Starts: m.Start, Ends: m.Settled}
}

// The time from a tap to the page: how many plays it takes to say that it is slower, and how much slower it has to be. A play on a busy
// computer is late now and then, so one late play decides nothing.
const (
	timePlays = 5
	leastLate = 120.0
	leastPart = 0.25
	// One play of each is worth more plays only when it is late by more than chance often is.
	seemsLate = 250.0
	seemsPart = 0.4
)

// arrival is ms from an input until the page it leads to stands: until the picture is the last one, but for a few spots.
func arrival(t *Take, effect float64) (float64, bool) {
	if t.cut || effect < 0 || len(t.shots) < 2 {
		return 0, false
	}
	last, err := decode(t.shots[len(t.shots)-1].png)
	if err != nil {
		return 0, false
	}
	at := len(t.shots) - 1
	for at > 1 {
		p, err := decode(t.shots[at-1].png)
		if err != nil || !alike(p, last) {
			break
		}
		at--
	}
	return effect + t.shots[at].ms - t.shots[1].ms, true
}

// alike is whether at most one spot in fifty differs between two pictures.
func alike(a, b *Picture) bool {
	if a.W != b.W || a.H != b.H {
		return false
	}
	n := 0
	for i := range a.W * a.H {
		if apart(a, i, b, i) {
			n++
		}
	}
	return n*50 < a.W*a.H
}

// effectOf is ms from an input until its first effect showed, below 0 when nobody knows. The phone looks for it for a second. What comes
// later is read from the recording: the input comes a short time after the recording begins, and that time is nearly the same in a play.
func (p *Played) effectOf(input int) float64 {
	if p.Effect[input] >= 0 || p.Inputs[input].Verb != "tap" {
		return p.Effect[input]
	}
	first := func(i int) (float64, bool) {
		if i+1 >= len(p.Takes) || len(p.Takes[i+1].shots) < 2 {
			return 0, false
		}
		return p.Takes[i+1].shots[1].ms - p.Takes[i+1].shots[0].ms, true
	}
	var begins []float64
	for i, ms := range p.Effect {
		if at, moved := first(i); moved && ms >= 0 && p.Inputs[i].Verb == "tap" && !p.SteppedAt(i) {
			begins = append(begins, at-ms)
		}
	}
	at, moved := first(input)
	if !moved || len(begins) == 0 {
		return -1
	}
	return max(0, at-middle(begins))
}

func arrivals(plays []*side, take int) []float64 {
	var out []float64
	for _, p := range plays {
		if p.SteppedAt(take-1) || take >= len(p.Takes) || take-1 >= len(p.Effect) || take-1 >= len(p.Inputs) {
			continue
		}
		if ms, ok := arrival(p.Takes[take], p.effectOf(take-1)); ok {
			out = append(out, tenth(ms))
		}
	}
	return out
}

func spreadOf(list []float64) Spread {
	return Spread{Middle: tenth(middle(list)), Low: slices.Min(list), High: slices.Max(list), Plays: len(list)}
}

// times compares how long each tap takes to bring its page. It answers the inputs that need more plays before anybody can say so.
func (j *judge) times(before, after []*side) []string {
	var seem []string
	for i, in := range before[0].Inputs {
		if in.Verb != "tap" || i+1 >= len(j.out.Screens) {
			continue
		}
		p, q := arrivals(before, i+1), arrivals(after, i+1)
		if len(p) == 0 || len(q) == 0 {
			continue
		}
		title := j.out.Screens[i+1].Title
		row := TimeRow{Screen: i + 1, What: title, Before: spreadOf(p), After: spreadOf(q)}
		later := row.After.Middle - row.Before.Middle
		late := later > max(leastLate, row.Before.Middle*leastPart)
		if plays := min(len(p), len(q)); late && plays < timePlays && (plays > 1 || later > max(seemsLate, row.Before.Middle*seemsPart)) {
			seem = append(seem, strconv.Itoa(i))
		}
		// Clearly slower than the old side's own spread: the middle play is later than the old side's latest one, and even the quickest
		// is later than the old side's middle.
		row.Slower = late && min(len(p), len(q)) >= timePlays && row.After.Middle > row.Before.High && row.After.Low > row.Before.Middle
		if row.Slower {
			row.Says = fmt.Sprintf("It takes %s from the tap. It took %s.", seconds(row.After.Middle), seconds(row.Before.Middle))
			j.add(0, &found{at: i + 1, raw: raw{kind: Slower, what: title + " comes later", names: []string{title, in.Target}, was: seconds(row.Before.Middle),
				now: seconds(row.After.Middle), key: fmt.Sprintf("slower %d", i+1), says: row.Says}})
		}
		j.out.Times = append(j.out.Times, row)
	}
	return seem
}

// Pictures are the pictures of every screen of both sides, as Frostline wrote them, by the names the answer gives them.
func (a *Answer) Pictures(before, after *Played) map[string][]byte {
	out := map[string][]byte{}
	for i := range a.Screens {
		if png, ok := before.picture(i); ok {
			name := fmt.Sprintf("pictures/b%d.png", i)
			out[name], a.Screens[i].Before = png, &name
		}
		if png, ok := after.picture(i); ok {
			name := fmt.Sprintf("pictures/a%d.png", i)
			out[name], a.Screens[i].After = png, &name
		}
	}
	maps.Copy(out, a.way)
	return out
}

// picture is the picture of one screen, as screens takes it.
func (p *Played) picture(i int) ([]byte, bool) {
	n := len(p.Takes) - 1
	switch {
	case p.Recorded && i == 0:
		return p.Takes[0].shots[0].png, true
	case p.Recorded && i <= len(p.Takes):
		shots := p.Takes[i-1].shots
		return shots[len(shots)-1].png, true
	case p.Recorded:
		return nil, false
	case i < n && (i < n-1 || p.Stopped == nil):
		return p.Takes[i+1].shots[0].png, true
	case i == n && p.Stopped != nil, i == n-1 && p.Stopped != nil:
		shots := p.Takes[i].shots
		return shots[len(shots)-1].png, true
	}
	return nil, false
}

// Reviewed is whether a kind of look was asked for, for the list of what was not looked at.
func (a *Answer) skipped(names map[string]string) {
	for _, round := range slices.Sorted(maps.Keys(names)) {
		if !slices.Contains(a.Rounds, round) {
			a.NotLooked = append(a.NotLooked, names[round])
		}
	}
}

// Finish lists what this review did not look at, in words a person reads.
func (a *Answer) Finish() {
	a.skipped(map[string]string{Dark: "Dark mode", LargeText: "Large text", Slow: "A slow connection"})
	switch {
	case !a.looked:
		a.NotLooked = append(a.NotLooked, "How the screens move")
	case a.unread:
		a.NotLooked = append(a.NotLooked, "How some screens move")
	}
	if len(a.Times) == 0 {
		a.NotLooked = append(a.NotLooked, "How long a tap takes")
	}
	if a.single {
		a.NotLooked = append(a.NotLooked, "What comes only now and then: each version was played once")
	}
}

// The further rounds a caller can ask for.
const (
	Dark      = "dark"
	LargeText = "large text"
	Slow      = "a slow connection"
)

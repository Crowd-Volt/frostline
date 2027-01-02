package control

import (
	"errors"
	"fmt"
	"math"
	"slices"
	"strconv"
	"strings"
	"time"
)

// Touch is one touch of a finger: a tap at From, or a drag from there to To, which rests before it lifts.
type Touch struct {
	From, To [2]float64
	Drag     bool
}

// DragMS is how long a drag of Next takes before it rests.
const DragMS = 250

const (
	touchesMost = 60 // for one value: an hour wheel needs one, a wheel of sixty minutes up to four
	rowsMost    = 8  // of one drag
	slop        = 10 // points that a scroll waits for before it follows the finger
	// MEASURED 2027-01-02, iOS 26.5, drags of DragMS from 12 to 238 points: a thumb stays behind the finger by 9 points and a tenth of the way.
	sliderLoss  = 9
	sliderShare = 0.1
	sliderTries = 10  // drags of one slider
	edge        = 12  // points that a drag stays away from the ends of the screen
	overshoot   = 30  // points past the end of a track, for 0 and 100 %
	lookAhead   = 4   // rows of a drum that are in sight on one side
	exact       = 0.5 // of the last digit that a slider shows
)

// ErrValue is a value that the control does not take; its text says what it takes.
var ErrValue = errors.New("value")

func refuse(format string, args ...any) error {
	return fmt.Errorf("%w: "+format, append([]any{ErrValue}, args...)...)
}

// Reason is the text of an error of Next without its kind.
func Reason(err error) string { return strings.TrimPrefix(err.Error(), ErrValue.Error()+": ") }

// Aim brings one control to what is wanted, a touch at a time.
type Aim struct { //nolint:govet // read order
	want   []string // one value; of a picker one for each of its wheels, "" or "-" for one that stays
	marks  [][2]float64
	width  float64 // of the screen
	height float64
	need   float64 // what the last drag of a slider was to move, and from where
	from   float64
	loss   float64 // by how many points a thumb stays behind the finger, as the drags so far say
	was    string
	turned int
	back   bool
	Count  int // touches made
}

// New is an aim at want on a screen of this size, in points.
func New(want []string, width, height float64) *Aim {
	return &Aim{want: want, width: width, height: height, loss: sliderLoss}
}

// Next is the touch that brings c nearer. done says that it has the value.
func (a *Aim) Next(c *Control) (touch Touch, done bool, err error) {
	if len(a.want) == 0 {
		return Touch{}, false, refuse("it needs a value")
	}
	if c.Kind != Wheels && len(a.want) > 1 {
		return Touch{}, false, refuse("a %s has one value, not %d", c.Kind, len(a.want))
	}
	switch c.Kind {
	case Switch:
		touch, done, err = a.flip(c)
	case Slider:
		touch, done, err = a.slide(c)
	case Stepper:
		touch, done, err = a.step(c)
	case Wheels:
		touch, done, err = a.turn(c)
	default:
		err = refuse("it is no switch, slider, stepper or picker")
	}
	if err != nil || done {
		return Touch{}, done, err
	}
	if a.Count++; a.Count > touchesMost {
		return Touch{}, false, refuse("it did not get there with %d touches", touchesMost)
	}
	return touch, false, nil
}

func tap(x, y float64) Touch { return Touch{From: [2]float64{x, y}, To: [2]float64{x, y}} }

func (a *Aim) flip(c *Control) (Touch, bool, error) {
	on, known := map[string]string{"on": "1", "1": "1", "true": "1", "yes": "1", "off": "0", "0": "0", "false": "0", "no": "0"}[strings.ToLower(a.want[0])]
	if !known {
		return Touch{}, false, refuse("a switch is on or off, not %q", a.want[0])
	}
	if c.Value == on {
		return Touch{}, true, nil
	}
	if a.Count >= 2 {
		return Touch{}, false, refuse("the switch did not take it: two taps, and it still is %s", map[string]string{"1": "on", "0": "off"}[c.Value])
	}
	return tap(c.Point[0], c.Point[1]), false, nil
}

func (a *Aim) step(c *Control) (Touch, bool, error) {
	want, err := strconv.ParseFloat(strings.TrimSpace(a.want[0]), 64)
	if err != nil || math.IsNaN(want) || math.IsInf(want, 0) {
		return Touch{}, false, refuse("a stepper takes a number, not %q", a.want[0])
	}
	now, ok := number(c.Value)
	if !ok {
		return Touch{}, false, refuse("it does not say its value")
	}
	if now == want {
		return Touch{}, true, nil
	}
	if a.Count > 0 && c.Value == a.was {
		return Touch{}, false, refuse("it stays at %s", c.Value)
	}
	up := want > now
	if a.Count > 0 && up == a.back { // it stood on the other side before this tap
		return Touch{}, false, refuse("it goes from %s to %s and has no %s", a.was, c.Value, a.want[0])
	}
	a.was, a.back = c.Value, !up
	x := c.Frame[0] + c.Frame[2]/4
	if up {
		x = c.Frame[0] + 3*c.Frame[2]/4
	}
	return tap(x, c.Frame[1]+c.Frame[3]/2), false, nil
}

func (a *Aim) slide(c *Control) (Touch, bool, error) {
	text := strings.TrimSpace(a.want[0])
	want, err := strconv.ParseFloat(strings.TrimSuffix(text, "%"), 64)
	if err != nil || math.IsNaN(want) {
		return Touch{}, false, refuse("a slider takes a number or a percentage, not %q", a.want[0])
	}
	way, left := c.Frame[2]-c.Width, c.Frame[0]+c.Width/2
	if way <= 0 {
		return Touch{}, false, refuse("it is too narrow")
	}
	shown, ok := number(c.Value)
	if !ok {
		return Touch{}, false, refuse("it does not say its value")
	}
	inPercent := strings.HasSuffix(strings.TrimSpace(c.Value), "%")
	at := (c.Thumb - left) / way
	if c.Thumb == 0 {
		if !inPercent {
			return Touch{}, false, refuse("its thumb cannot be seen")
		}
		at = shown / 100
	}
	to := want / 100
	switch {
	case inPercent:
		if want < 0 || want > 100 {
			return Touch{}, false, refuse("it goes from 0 to 100 %%")
		}
		if math.Abs(shown-want) <= exact {
			return Touch{}, true, nil
		}
	case strings.HasSuffix(text, "%"):
		if want < 0 || want > 100 {
			return Touch{}, false, refuse("it goes from 0 to 100 %%")
		}
		if math.Abs(at-to) < 0.01 {
			return Touch{}, true, nil
		}
	default:
		if shown == want {
			return Touch{}, true, nil
		}
		to = a.where(at, shown, want)
	}
	if a.Count >= sliderTries {
		return Touch{}, false, refuse("it stops at %s", c.Value)
	}
	if a.Count > 0 {
		moved := math.Abs(at*way - a.from)
		if missed := math.Abs(a.need) - moved; math.Abs(missed) < 40 {
			a.loss += missed
			if moved == 0 {
				a.loss += 3 // it waits for more, and did not say how much more
			}
			a.loss = min(max(a.loss, 0), 40)
		}
	}
	a.need, a.from = (to-at)*way, at*way
	x, y := left+at*way, c.Frame[1]+c.Frame[3]/2
	end := x + (a.need+math.Copysign(a.loss, a.need))/(1-sliderShare)
	return Touch{Drag: true, From: [2]float64{x, y}, To: [2]float64{min(max(end, c.Frame[0]-overshoot, 1), c.Frame[0]+c.Frame[2]+overshoot, a.width-1), y}}, false, nil
}

// where is the place on the track, 0 to 1, that has the value want: the slider does not say its ends, so each look adds what it shows here.
func (a *Aim) where(at, shown, want float64) float64 {
	if !slices.ContainsFunc(a.marks, func(m [2]float64) bool { return m[1] == shown }) {
		a.marks = append(a.marks, [2]float64{at, shown})
	}
	slices.SortFunc(a.marks, func(p, q [2]float64) int { return int(math.Copysign(1, p[1]-q[1])) })
	if n := len(a.marks); n > 1 {
		low, high := a.marks[0], a.marks[n-1]
		return min(max(low[0]+(want-low[1])*(high[0]-low[0])/(high[1]-low[1]), 0), 1)
	}
	if want > shown { // nothing known: half of the way that is left
		return at + (1-at)/2
	}
	return at / 2
}

func (a *Aim) turn(c *Control) (Touch, bool, error) {
	want := a.want
	if len(want) == 1 && len(c.Wheels) > 1 && c.In >= 0 {
		want = make([]string, len(c.Wheels))
		want[c.In] = a.want[0]
	}
	if len(want) != len(c.Wheels) {
		now := make([]string, len(c.Wheels))
		for i := range c.Wheels {
			now[i] = strconv.Quote(c.Wheels[i].Value)
		}
		return Touch{}, false, refuse("it has %d wheels, now %s: give a value for each, from the left (- leaves one as it is)", len(now), strings.Join(now, ", "))
	}
	for i := range want {
		if w := &c.Wheels[i]; want[i] != "" && want[i] != "-" && !Means(w.Value, want[i]) {
			return a.roll(c, i, want[i])
		}
	}
	return Touch{}, true, nil
}

// roll turns wheel i of c toward want.
func (a *Aim) roll(c *Control, i int, want string) (Touch, bool, error) {
	w := &c.Wheels[i]
	if a.turned != i {
		a.turned, a.was, a.back = i, "", false
	}
	rows, found := 0, false
	for _, r := range w.Rows {
		if r.Off != 0 && slices.ContainsFunc(r.Names, func(name string) bool { return Means(name, want) }) && (!found || abs(r.Off) < abs(rows)) {
			rows, found = r.Off, true
		}
	}
	stuck := a.was == w.Value && a.Count > 0
	a.was = w.Value
	if !found {
		if w.Whole {
			return Touch{}, false, refuse("the wheel has no %q; it has %s", want, names(w))
		}
		if stuck && a.back {
			return Touch{}, false, refuse("the wheel stops at %q and %q did not come", w.Value, want)
		}
		a.back = a.back || stuck
		rows = away(w, want)
		if a.back {
			rows = -rows
		}
	}
	rows = min(max(rows, -rowsMost), rowsMost)
	x, _ := middle(w.Frame)
	_, y := middle(c.Frame)
	for ; rows != 0; rows -= sign(rows) {
		way := float64(rows)*w.Pitch + math.Copysign(slop, float64(rows)) // the rows below come up with the finger
		from := y + min(max(way/2, -0.4*c.Frame[3]), 0.4*c.Frame[3])
		if to := from - way; to >= edge && to <= a.height-edge {
			return Touch{Drag: true, From: [2]float64{x, from}, To: [2]float64{x, to}}, false, nil
		}
	}
	return Touch{}, false, refuse("there is no room on the screen to turn the wheel")
}

// away is how many rows want is from what w shows, as far as their words say it: two numbers, or two days. Else it looks on ahead.
func away(w *Wheel, want string) int {
	here, number1 := number(w.Value)
	there, number2 := number(want)
	if number1 && number2 {
		step := 1.0
		for _, r := range w.Rows {
			if r.Off == 1 && len(r.Names) != 0 {
				if next, ok := number(r.Names[0]); ok && next != here && math.Abs(next-here) < math.Abs(there-here) {
					step = math.Abs(next - here)
				}
			}
		}
		if n := int(math.Round((there - here) / step)); n != 0 && abs(n) < 10_000 {
			return n
		}
	}
	if a, ok1 := day(w.Value); ok1 {
		if b, ok2 := day(want); ok2 && a != b {
			return b - a
		}
	}
	return lookAhead
}

// day is the day of the year that the last words of text are ("Fri, Jan 15").
func day(text string) (int, bool) {
	_, last, cut := strings.Cut(text, ", ")
	if !cut {
		last = text
	}
	t, err := time.Parse("2006 Jan 2", "2028 "+strings.TrimSpace(last))
	return t.YearDay(), err == nil
}

func names(w *Wheel) string {
	out := []string{}
	for _, r := range w.Rows {
		if len(r.Names) != 0 {
			out = append(out, r.Names[0])
		}
	}
	if len(out) > 12 {
		return strings.Join(out[:12], ", ") + " and " + strconv.Itoa(len(out)-12) + " more"
	}
	return strings.Join(out, ", ")
}

func abs(n int) int { return max(n, -n) }

func sign(n int) int {
	if n < 0 {
		return -1
	}
	return 1
}

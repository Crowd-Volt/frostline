package control_test

import (
	_ "embed"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"slices"
	"strings"
	"testing"

	"frostline/domain/control"
	"frostline/domain/observe"
)

// setTree is the tree of an app of ours with two sliders, a toggle, a stepper, a wheel picker, a compact and a wheel date picker, as a phone
// with iOS 26.5 wrote it.
//
//go:embed testdata/set-tree.json
var setTree []byte

func screen(t *testing.T) []observe.Node {
	t.Helper()
	var tree struct{ Nodes []observe.Node }
	if err := json.Unmarshal(setTree, &tree); err != nil {
		t.Fatal(err)
	}
	return tree.Nodes
}

func find(t *testing.T, nodes []observe.Node, label string) control.Control {
	t.Helper()
	for i := range nodes {
		n := &nodes[i]
		if (n.Label == label || n.Text == label || n.Value == label) && len(n.Frame) == 4 && n.Visible != nil && *n.Visible {
			c, ok := control.Find(nodes, i)
			if !ok {
				t.Fatalf("%q stands for no control", label)
			}
			return c
		}
	}
	t.Fatalf("no %q", label)
	return control.Control{}
}

func TestALabelFindsItsControlInTheTreeOfAPhone(t *testing.T) {
	t.Parallel()
	nodes := screen(t)
	for label, want := range map[string]string{
		"Volume": "slider 30%", "Stars": "slider 2", "Wifi": "switch off", "Count": "stepper 1", "Count, Increment": "stepper 1",
		"Pear": "picker Pear", "Hours": "picker Fri, Jan 15|8 o’clock|00 minutes|AM",
	} {
		c := find(t, nodes, label)
		if got := string(c.Kind) + " " + strings.Join(c.Shown(), "|"); got != want {
			t.Errorf("%s: %s, not %s", label, got, want)
		}
	}
	if c := find(t, nodes, "Volume"); c.Thumb != 134.5 || c.Width != 37 {
		t.Errorf("the thumb is %v, %v wide", c.Thumb, c.Width)
	}
	if c := find(t, nodes, "Hours"); c.In != 1 {
		t.Errorf("Hours is in wheel %d", c.In)
	}
	minutes := find(t, nodes, "Hours").Wheels[2].Rows
	if len(minutes) != 9 || minutes[0].Names[0] != "56 minutes" || minutes[8].Off != 4 || minutes[8].Names[0] != "04 minutes" {
		t.Errorf("the minutes in sight are %v", minutes)
	}
	c := find(t, nodes, "Pear")
	rows := []string{}
	for _, r := range c.Wheels[0].Rows {
		rows = append(rows, fmt.Sprint(r.Off, r.Names))
	}
	if got := strings.Join(rows, " "); got != "-7 [Apple] -6 [Banana] -5 [Cherry] -4 [Date] -3 [Elderberry] -2 [Fig] -1 [Grape] 0 [Pear] 1 [Quince]" || !c.Wheels[0].Whole || c.Wheels[0].Pitch != 30 {
		t.Errorf("the rows are %s, whole %v, pitch %v", got, c.Wheels[0].Whole, c.Wheels[0].Pitch)
	}
	for i := range nodes {
		if nodes[i].Class == "_UIDatePickerIOSCompactView" {
			if c, ok := control.Find(nodes, i); ok {
				t.Errorf("a date picker that is a button was taken for %v", c)
			}
		}
	}
}

func TestAControlIsFoundAgainWhenItsLabelIsAnotherOne(t *testing.T) {
	t.Parallel()
	nodes := screen(t)
	pear := find(t, nodes, "Pear")
	stars := find(t, nodes, "Stars")
	for i := range nodes {
		if nodes[i].Value == "Pear" {
			nodes[i].Value = "Apple"
		}
		if nodes[i].Label == "Stars" {
			nodes[i].Frame[1] += 8 // a line above it came
		}
	}
	if c, ok := control.Again(nodes, &pear); !ok || c.Shown()[0] != "Apple" || c.Wheels[0].Rows[1].Off != 1 {
		t.Errorf("the wheel is now %v, %v", c, ok)
	}
	if c, ok := control.Again(nodes, &stars); !ok || c.Value != "2" {
		t.Errorf("the second slider is now %v, %v", c, ok)
	}
	if c, ok := control.Again(nodes[:20], &pear); ok {
		t.Errorf("a wheel that is gone is %v", c)
	}
}

// phone moves one control as iOS does.
type phone struct { //nolint:govet // read order
	show   func(at float64) string // of a slider: at is 0 to 1
	rows   []string                // of a wheel
	c      control.Control
	at     float64 // of the thumb
	row    int
	step   float64 // of a slider with steps, as a part of its track
	lost   float64 // points that a slider loses, and the part of the way
	share  float64
	seen   int // rows that the tree names on each side, 0: all
	round  bool
	frozen bool
}

func (p *phone) look() *control.Control {
	switch p.c.Kind {
	case control.Slider:
		p.c.Value = p.show(p.at)
		p.c.Thumb = p.c.Frame[0] + p.c.Width/2 + p.at*(p.c.Frame[2]-p.c.Width)
	case control.Wheels:
		w := control.Wheel{Value: p.rows[p.row], Frame: p.c.Frame, Pitch: 32, Whole: p.seen == 0}
		for i := range p.rows {
			off := i - p.row
			if p.round {
				off = (off+len(p.rows)+len(p.rows)/2)%len(p.rows) - len(p.rows)/2
			}
			if p.seen == 0 || off <= p.seen && off >= -p.seen {
				w.Rows = append(w.Rows, control.Row{Names: []string{p.rows[i]}, Off: off})
			}
		}
		p.c.Wheels = []control.Wheel{w}
	case control.Switch, control.Stepper:
	}
	return &p.c
}

func (p *phone) touch(t *testing.T, touch control.Touch) {
	t.Helper()
	off := func(x, y float64) bool { return x < 0 || x > 402 || y < 0 || y > 874 }
	if off(touch.From[0], touch.From[1]) || off(touch.To[0], touch.To[1]) {
		t.Fatalf("a finger off the screen: %v", touch)
	}
	if p.frozen {
		return
	}
	switch p.c.Kind {
	case control.Slider:
		way := touch.To[0] - touch.From[0]
		moved := math.Copysign(max(math.Abs(way)*(1-p.share)-p.lost, 0), way)
		p.at = min(max(p.at+moved/(p.c.Frame[2]-p.c.Width), 0), 1)
		if p.step != 0 {
			p.at = math.Round(p.at/p.step) * p.step
		}
	case control.Wheels:
		way := touch.From[1] - touch.To[1]
		rows := int(math.Round(math.Copysign(max(math.Abs(way)-10, 0), way) / 32))
		p.row += rows
		if p.round {
			p.row = (p.row + 10*len(p.rows)) % len(p.rows)
		}
		p.row = min(max(p.row, 0), len(p.rows)-1)
	case control.Switch:
		p.c.Value = map[string]string{"0": "1", "1": "0"}[p.c.Value]
	case control.Stepper:
		var v int
		_, _ = fmt.Sscan(p.c.Value, &v)
		if touch.From[0] > p.c.Frame[0]+p.c.Frame[2]/2 {
			v++
		} else {
			v--
		}
		p.c.Value = fmt.Sprint(min(max(v, 0), 20))
	}
}

func (p *phone) set(t *testing.T, want ...string) (touches int, err error) {
	t.Helper()
	aim := control.New(want, 402, 874)
	for touches = 0; touches < 100; touches++ {
		touch, done, err := aim.Next(p.look())
		if done || err != nil {
			return touches, err
		}
		p.touch(t, touch)
	}
	t.Fatalf("%v: no end", want)
	return 0, nil
}

func slider(show func(float64) string) *phone {
	return &phone{c: control.Control{Kind: control.Slider, Frame: [4]float64{16, 231, 370, 31}, Width: 37}, show: show, at: 0.3, lost: 9, share: 0.1}
}

func percent(at float64) string { return fmt.Sprintf("%.0f%%", at*100) }

func TestASliderComesToEveryPercentInOneDrag(t *testing.T) {
	t.Parallel()
	p := slider(percent)
	for _, want := range []int{80, 12, 50, 51, 100, 33, 0, 32, 99} {
		n, err := p.set(t, fmt.Sprint(want)+"%")
		if err != nil || p.show(p.at) != fmt.Sprint(want)+"%" || n != 1 {
			t.Errorf("%d%%: %s after %d drags, %v", want, p.show(p.at), n, err)
		}
	}
	if n, err := p.set(t, "99"); n != 0 || err != nil {
		t.Errorf("a slider that stands there was touched %d times, %v", n, err)
	}
}

func TestASliderThatLosesMoreOfADragStillComesThere(t *testing.T) {
	t.Parallel()
	p := slider(percent)
	p.lost, p.share = 22, 0.02
	for _, want := range []int{80, 12, 50, 51} {
		if n, err := p.set(t, fmt.Sprint(want)); err != nil || p.show(p.at) != fmt.Sprint(want)+"%" || n > 7 {
			t.Errorf("%d%%: %s after %d drags, %v", want, p.show(p.at), n, err)
		}
	}
}

func TestASliderThatDoesNotSayItsEndsComesToAValue(t *testing.T) {
	t.Parallel()
	p := slider(func(at float64) string { return fmt.Sprintf("%.0f", at*5) })
	p.at, p.step = 0.4, 0.2
	for _, want := range []string{"5", "1", "4", "0", "3"} {
		if n, err := p.set(t, want); err != nil || p.show(p.at) != want || n > 4 {
			t.Errorf("%s: %s after %d drags, %v", want, p.show(p.at), n, err)
		}
	}
	p = slider(func(at float64) string { return fmt.Sprintf("%.0f", at*40-20) })
	if n, err := p.set(t, "-13"); err != nil || p.show(p.at) != "-13" || n > 6 {
		t.Errorf("-13: %s after %d drags, %v", p.show(p.at), n, err)
	}
	if n, err := p.set(t, "75%"); err != nil || math.Abs(p.at-0.75) > 0.01 || n > 3 {
		t.Errorf("75%% of the track: %v after %d drags, %v", p.at, n, err)
	}
}

func numbers(from, to int, form string) []string {
	out := []string{}
	for i := from; i <= to; i++ {
		out = append(out, fmt.Sprintf(form, i))
	}
	return out
}

func TestAWheelComesToARowThatIsFarOutOfSight(t *testing.T) {
	t.Parallel()
	wheel := func(rows []string, at, seen int, round bool) *phone {
		return &phone{c: control.Control{Kind: control.Wheels, Frame: [4]float64{268, 535.5, 50, 291}, In: -1}, rows: rows, row: at, seen: seen, round: round}
	}
	for _, c := range []struct {
		p    *phone
		want string
		most int
	}{
		{wheel([]string{"Apple", "Banana", "Cherry", "Fig", "Pear"}, 4, 0, false), "apple", 1},
		{wheel(numbers(0, 59, "%02d minutes"), 0, 4, true), "47", 6},
		{wheel(numbers(0, 59, "%02d minutes"), 47, 4, true), "3", 6},
		{wheel(numbers(1900, 2100, "%d"), 127, 4, false), "1984", 7},
		{wheel([]string{"a", "b", "c", "d", "e", "f", "g", "h", "i", "j", "k", "l"}, 9, 2, false), "b", 6}, // it goes to the end first, and then back
	} {
		n, err := c.p.set(t, c.want)
		if got := c.p.rows[c.p.row]; err != nil || !control.Means(got, c.want) || n > c.most {
			t.Errorf("%s: %s after %d drags, %v", c.want, got, n, err)
		}
	}
}

func TestWhatAControlDoesNotTakeIsSaid(t *testing.T) {
	t.Parallel()
	size := [4]float64{16, 231, 370, 31}
	fruit := func(seen int) *phone {
		return &phone{c: control.Control{Kind: control.Wheels, Frame: [4]float64{16, 424, 370, 130}, In: -1}, rows: []string{"Apple", "Fig", "Pear"}, row: 1, seen: seen}
	}
	stuck := slider(percent)
	stuck.frozen = true
	hours := find(t, screen(t), "Count")
	hours.Kind, hours.Wheels = control.Wheels, []control.Wheel{{Value: "8 o’clock"}, {Value: "AM"}}
	for _, c := range []struct { //nolint:govet // read order
		p    *phone
		want []string
		says string
	}{
		{slider(percent), []string{"loud"}, `a slider takes a number or a percentage, not "loud"`},
		{slider(percent), []string{"120%"}, "it goes from 0 to 100 %"},
		{slider(percent), []string{"1", "2"}, "a slider has one value, not 2"},
		{slider(percent), []string{"NaN"}, `a slider takes a number or a percentage, not "NaN"`},
		{stuck, []string{"80"}, "it stops at 30%"},
		{&phone{c: control.Control{Kind: control.Switch, Value: "0", Frame: size}}, []string{"maybe"}, `a switch is on or off, not "maybe"`},
		{&phone{c: control.Control{Kind: control.Switch, Value: "0", Frame: size}, frozen: true}, []string{"on"}, "the switch did not take it: two taps, and it still is off"},
		{&phone{c: control.Control{Kind: control.Stepper, Value: "18", Frame: size}}, []string{"25"}, "it stays at 20"},
		{&phone{c: control.Control{Kind: control.Stepper, Value: "18", Frame: size}}, []string{"19.5"}, "it goes from 19 to 20 and has no 19.5"},
		{fruit(0), []string{"Mango"}, `the wheel has no "Mango"; it has Apple, Fig, Pear`},
		{fruit(1), []string{"Mango"}, `the wheel stops at "Apple" and "Mango" did not come`},
	} {
		if _, err := c.p.set(t, c.want...); !errors.Is(err, control.ErrValue) || control.Reason(err) != c.says {
			t.Errorf("%v: %v, not %q", c.want, err, c.says)
		}
	}
	_, _, err := control.New([]string{"9"}, 402, 874).Next(&hours)
	if want := `it has 2 wheels, now "8 o’clock", "AM": give a value for each, from the left (- leaves one as it is)`; err == nil || control.Reason(err) != want {
		t.Errorf("one value of two: %v", err)
	}
	hours.Wheels[0].Value = ""
	if _, done, err := control.New([]string{"-", "AM"}, 402, 874).Next(&hours); !done || err != nil {
		t.Errorf("a wheel that may stay: %v, %v", done, err)
	}
}

func TestAStepperAndASwitchTakeTaps(t *testing.T) {
	t.Parallel()
	p := &phone{c: control.Control{Kind: control.Stepper, Value: "1", Frame: [4]float64{292, 345, 94, 32}}}
	for _, want := range []string{"4", "0"} {
		if n, err := p.set(t, want); err != nil || p.c.Value != want || n > 4 {
			t.Errorf("%s: %s after %d taps, %v", want, p.c.Value, n, err)
		}
	}
	p = &phone{c: control.Control{Kind: control.Switch, Value: "0", Point: [2]float64{356.5, 323}}}
	for _, want := range []string{"on", "off", "TRUE"} {
		if n, err := p.set(t, want); err != nil || n != 1 {
			t.Errorf("%s: %s after %d taps, %v", want, p.c.Value, n, err)
		}
	}
}

func TestWordsThatMeanARow(t *testing.T) {
	t.Parallel()
	for _, c := range []struct {
		text, want string
		means      bool
	}{
		{"8 o’clock", "8", true},
		{"8 o’clock", "18", false},
		{"18 o’clock", "8", false},
		{"05 minutes", "5", true},
		{"Sat, Jan 16", "Jan 16", true},
		{"Sat, Jan 16", "Jan 1", false},
		{"Sat, Jan 16", "sat", true},
		{"Pineapple", "Apple", false},
		{"Apple", " apple ", true},
		{"Apple", "", false},
		{"8:00\u202fAM", "8:00 AM", true},
	} {
		if got := control.Means(c.text, c.want); got != c.means {
			t.Errorf("%q means %q: %v", c.text, c.want, got)
		}
	}
}

// An app writes its numbers as its region does.
func TestANumberIsReadAsTheAppsRegionWritesIt(t *testing.T) {
	t.Parallel()
	for text, want := range map[string]string{"1,000": "1000", "1,234,567": "1234567", "12,34,567": "1234567", "1.234.567": "1234567", "-1,000": "-1000", "16, Jan": "16", "1,000.0 km": "1000"} {
		if !control.Means(text, want) {
			t.Errorf("%q is not %s", text, want)
		}
	}
	for text, want := range map[string]string{"12,5": "12", "1,000": "1", "0,500": "500", "16.01.2027": "16", "1,2,3": "1", "1,0000": "10000"} {
		if control.Means(text, want) {
			t.Errorf("%q is %s", text, want)
		}
	}

	comma := func(at float64) string { return strings.Replace(fmt.Sprintf("%.1f %%", at*100), ".", ",", 1) }
	thousands := func(at float64) string { return fmt.Sprintf("1,%03.0f", at*999) }
	for _, c := range []struct {
		show       func(float64) string
		want, ends string
	}{{comma, "12,5 %", "12,"}, {comma, "62.5", "62,"}, {thousands, "1,000", "1,000"}, {thousands, "1000", "1,000"}} {
		p := slider(c.show)
		if n, err := p.set(t, c.want); err != nil || !strings.HasPrefix(p.look().Value, c.ends) && math.Abs(p.at*100-62.5) > 0.5 {
			t.Errorf("%s: %q after %d touches, %v", c.want, p.look().Value, n, err)
		}
	}

	size := [4]float64{16, 231, 370, 31}
	still := &phone{c: control.Control{Kind: control.Stepper, Value: "1,000", Frame: size}}
	if n, err := still.set(t, "1000"); n != 0 || err != nil {
		t.Errorf("a stepper at 1,000 took %d touches to 1000: %v", n, err)
	}
	for _, text := range []string{"5-3", "1,2,3", "12,5x", "5%", "1.", "-", ""} {
		if _, err := still.set(t, text); !errors.Is(err, control.ErrValue) {
			t.Errorf("a stepper takes %q: %v", text, err)
		}
	}
}

func TestATreeThatTheAppMadeUpIsNoTrouble(t *testing.T) {
	t.Parallel()
	nan := math.NaN()
	nodes := []observe.Node{
		{ID: 1, Class: "UISlider", Label: "a", Value: "x", Frame: []float64{nan, 0, nan, 1}},
		{ID: 2, Class: "UISlider", Label: "b", Value: "nan%", Frame: []float64{0, 0, 10, 10}},
		{ID: 3, Class: "UIAccessibilityPickerComponent", Frame: []float64{0, 0, 10, 10}},
		{ID: 4, Parent: 4, Class: "UIPickerView", Label: "c", Frame: []float64{0, 0, 10, 10}},
	}
	for i := range nodes {
		c, ok := control.Find(nodes, i)
		if !ok {
			continue
		}
		if touch, done, err := control.New([]string{"5"}, 402, 874).Next(&c); err == nil {
			t.Errorf("%d: %v, %v", i, touch, done)
		}
	}
	if _, ok := control.Find(slices.Repeat(nodes, 10_000), 1); ok {
		t.Error("a tree without an end was read")
	}
}

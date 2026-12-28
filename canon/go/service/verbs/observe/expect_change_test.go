package observeverbs

// RN-CORPUS-1207 cause 2 (Joplin FAB): `tap "Add new" --expect-change` answered "the screen changes: not met" while the same reply
// said effect.screen_changed: true. The expectation's activity watch was fed only after the input's settle, and the display's
// record keeps only the last update's box: when that last update is one the watch never counts (an update that marked no region,
// a caret-sized box, the status rows), the change the settle watched was lost and nothing later moved the count. The watch now
// also judges each record the settle read.

import (
	"encoding/json"
	"slices"
	"testing"
	"time"

	"frostline/domain/observe"
	"frostline/ports"
	"frostline/service"
)

// settleRead is a record the input's settle read, ago before the input answered.
func settleRead(ago time.Duration, count uint64, box observe.Box) service.ActivitySample {
	return service.ActivitySample{Read: observe.ActivityRead{Count: count, Box: box}, Ago: ago}
}

func TestExpectChangeJudgesWhatTheSettleRead(t *testing.T) {
	t.Parallel()
	// the Joplin "Add new" button's box on a 402 x 874 display (under 2 % of the screen: a spinner's size), the menu it opens,
	// and boxes the watch never counts as a change
	fab, menu := observe.Box{318, 762, 56, 56}, observe.Box{40, 500, 340, 300}
	caret, statusRows := observe.Box{330, 790, 2, 20}, observe.Box{0, 20, 402, 40}
	for _, tc := range []struct {
		name   string
		settle []service.ActivitySample // what the input's settle read
		after  []observe.ActivityRead   // the records the check reads, one per feed (the last stays)
		met    bool
	}{
		// the brief's guess: the icon animating in place is taken for a spinner. It is not what failed: the first advance counts
		// before any loop is proven, and the check stops feeding once the change counted, so nothing takes it back.
		{name: "icon animates in place", after: []observe.ActivityRead{{Count: 3, Box: fab}, {Count: 5, Box: fab}, {Count: 7, Box: fab},
			{Count: 9, Box: fab}}, met: true},
		// the menu drew during the settle; the last update before the check is one the watch never counts
		{name: "last update marked no region", settle: []service.ActivitySample{settleRead(400*time.Millisecond, 3, menu),
			settleRead(300*time.Millisecond, 6, observe.Box{})}, after: []observe.ActivityRead{{Count: 6}}, met: true},
		{name: "last update caret-sized", settle: []service.ActivitySample{settleRead(400*time.Millisecond, 3, menu),
			settleRead(300*time.Millisecond, 6, caret)}, after: []observe.ActivityRead{{Count: 6, Box: caret}}, met: true},
		{name: "last update in the status rows", settle: []service.ActivitySample{settleRead(400*time.Millisecond, 3, menu),
			settleRead(300*time.Millisecond, 6, statusRows)}, after: []observe.ActivityRead{{Count: 6, Box: statusRows}}, met: true},
		// what the watch never counts stays uncounted when the settle read it (review of #2362: a caret blink, the status bar)
		{name: "nothing changed", after: []observe.ActivityRead{{Count: 1}}, met: false},
		{name: "a caret blinked during the settle", settle: []service.ActivitySample{settleRead(600*time.Millisecond, 2, caret),
			settleRead(100*time.Millisecond, 3, caret)}, after: []observe.ActivityRead{{Count: 4, Box: caret}}, met: false},
		{name: "only the status rows drew", settle: []service.ActivitySample{settleRead(300*time.Millisecond, 2, statusRows)},
			after: []observe.ActivityRead{{Count: 2, Box: statusRows}}, met: false},
		// a spinner turned through the settle: three updates of one small box over more than a second prove a loop, which takes
		// its earlier updates back. The reads keep the times they were read at (on main the single feed after the settle counted it).
		{name: "a spinner turned during the settle", settle: []service.ActivitySample{settleRead(1400*time.Millisecond, 2, fab),
			settleRead(900*time.Millisecond, 3, fab), settleRead(300*time.Millisecond, 4, fab)},
			after: []observe.ActivityRead{{Count: 4, Box: fab}}, met: false},
		{name: "updates that marked no region", settle: []service.ActivitySample{settleRead(300*time.Millisecond, 2, observe.Box{})},
			after: []observe.ActivityRead{{Count: 3}}, met: false},
	} {
		o := &fakeObserver{screens: []ports.Screen{screenOf()}, records: []observe.ActivityRead{{Count: 1}}}
		a := newAround(o, "tap")
		expecting, refused := a.verbs.Arm(t.Context(), &a.call, o.clock.now, &service.Conditions{Change: true, Timeout: seconds(2)})
		if refused != nil || expecting == nil {
			t.Fatalf("%s: %+v %s", tc.name, refused, a.stdout.String())
		}
		// the input and its settle happen here
		o.clock.now = o.clock.now.Add(2 * time.Second)
		o.records, o.recordAt = tc.after, 0
		found := expecting.Check(t.Context(), &service.InputDone{Activity: tc.settle})
		if met := found.Failed == nil; met != tc.met {
			t.Fatalf("%s: met %v, want %v: %s", tc.name, met, tc.met, a.stdout.String())
		}
	}
}

// A caret stands for half a second: half of a limit of one second is no longer than that. What stands is a change all the same. And beside
// a label the picture is still looked at between two reads of the labels, which are too far apart to see that anything stands.
func TestExpectChangeBesideACaretWithAShortLimitOrALabel(t *testing.T) {
	t.Parallel()
	var blink [][]uint32
	for i := range 400 {
		frame := tiles(1)
		if i%20 < 11 {
			frame[20] = 9
		}
		blink = append(blink, frame)
	}
	other := tiles(1)
	other[20] = 7
	var moving []observe.ActivityRead
	for i := range uint64(800) {
		moving = append(moving, observe.ActivityRead{Count: i + 2, Box: observe.Box{0, 13, 402, 861}})
	}
	label := ports.Screen{Nodes: []observe.Node{on(1, "Save", 200, 300)}, RunMS: 30}
	for _, tc := range []struct { //nolint:govet // read order
		name    string
		timeout float64
		visible []string
		frames  [][]uint32
		met     bool
	}{
		{"a caret, 0.3 s", 0.3, nil, blink, false},
		{"a caret, 0.8 s", 0.8, nil, blink, false},
		{"a caret, 1 s", 1, nil, blink, false},
		{"a caret, 1.2 s", 1.2, nil, blink, false},
		{"another picture, 1 s", 1, nil, [][]uint32{other}, true},
		{"another picture and a label", 4, []string{"Save"}, [][]uint32{other}, true},
		{"a caret and a label", 4, []string{"Save"}, blink, false},
	} {
		o := &fakeObserver{screens: []ports.Screen{label}, frames: blink, age: 30 * time.Millisecond, records: []observe.ActivityRead{{Count: 1}}}
		a := newAround(o, "tap")
		expecting, refused := a.verbs.Arm(t.Context(), &a.call, o.clock.now, &service.Conditions{Change: true, Visible: tc.visible, Timeout: seconds(tc.timeout)})
		if refused != nil || expecting == nil {
			t.Fatalf("%s: %+v %s", tc.name, refused, a.stdout.String())
		}
		o.records, o.recordAt, o.frames, o.frame = moving, 0, tc.frames, 0
		if met := expecting.Check(t.Context(), &service.InputDone{}).Failed == nil; met != tc.met {
			t.Errorf("%s: met %v, want %v", tc.name, met, tc.met)
		}
	}
}

// `expect --change` sends no input: it waits for a change "from now". One that comes while the picture is looked at first is a change
// too, a caret or a spinner is none, and the looks are a part of its time.
func TestExpectChangeFromNowCountsWhatComesDuringTheLooks(t *testing.T) {
	t.Parallel()
	page := slices.Repeat([][]uint32{tiles(1)}, 5) // it changes a quarter of a second after the command began
	var blink, spin [][]uint32
	var moving []observe.ActivityRead
	for i := range 400 {
		on, turn := tiles(1), tiles(1)
		if i%20 < 11 {
			on[20] = 9
		}
		turn[20] = uint32(i%8 + 2) //nolint:gosec // small
		blink, spin = append(blink, on), append(spin, turn)
		moving = append(moving, observe.ActivityRead{Count: uint64(i + 2), Box: observe.Box{0, 13, 402, 861}}) //nolint:gosec // small
	}
	for _, tc := range []struct {
		name   string
		frames [][]uint32
		met    bool
	}{
		{"the page changes during the looks", append(page, tiles(2)), true},
		{"it changes after them", append(slices.Repeat([][]uint32{tiles(1)}, 30), tiles(2)), true},
		{"a caret", blink, false},
		{"a spinner", spin, false},
		{"nothing", [][]uint32{tiles(1)}, false},
	} {
		o := &fakeObserver{screens: []ports.Screen{screenOf()}, frames: tc.frames, age: 200 * time.Millisecond, records: moving}
		got := serve(t, o, "expect", `{"change":true,"timeout":4}`)
		if got.flag("ok") != tc.met {
			t.Errorf("%s: met %v, want %v: %s", tc.name, !tc.met, tc.met, got.stdout)
		}
		if took := o.clock.now.Sub(time.Unix(1000, 0)); !tc.met && (took < 4*time.Second || took > 4100*time.Millisecond) {
			t.Errorf("%s: a limit of 4 s took %v", tc.name, took)
		}
	}
}

// Without a display there is no frame to wait for.
func TestExpectChangeDoesNotWaitForADisplayThatIsNotThere(t *testing.T) {
	t.Parallel()
	for _, gone := range []bool{true, false} {
		o := &fakeObserver{screens: []ports.Screen{screenOf()}, noDisplay: gone}
		a := newAround(o, "tap")
		if _, refused := a.verbs.Arm(t.Context(), &a.call, o.clock.now, &service.Conditions{Change: true, Timeout: seconds(4)}); refused != nil {
			t.Fatal(a.stdout.String())
		}
		if waited := o.clock.now.Sub(time.Unix(1000, 0)); (waited == 0) != gone || waited > lookPatience {
			t.Errorf("no display %v: waited %v", gone, waited)
		}
	}
}

// A tap on an empty place of a page with a tab bar: the bar's glass moves under every touch and damages the whole screen for more than a
// second, without changing a pixel. "The screen changes" was met by that alone, beside effect.screen_changed: false. The damage says
// when to look, the picture whether anything changed.
func TestExpectChangeIsJudgedByThePicture(t *testing.T) {
	t.Parallel()
	glass, caret := observe.Box{0, 13, 402, 861}, observe.Box{70, 300, 2, 20}
	before, after := tiles(1), tiles(2)
	at := func(i int) []uint32 { // the picture with another tile i
		out := tiles(1)
		out[i] = 9
		return out
	}
	grid := observe.Grid{Width: 402, Height: 874, StartRow: observe.StatusRows}
	var caretTile, spinnerTile int
	for i := range grid.TilesIn([4]float64{70, 300, 2, 20}) {
		caretTile = i
	}
	for i := range grid.TilesIn([4]float64{210, 400, 20, 20}) {
		spinnerTile = i
	}
	bar := []observe.ActivityRead{{Count: 5, Box: glass}, {Count: 9, Box: glass}, {Count: 14, Box: glass}}
	var moving []observe.ActivityRead // the glass never rests: a look every time
	var blinking, both, typed, gone [][]uint32
	turning := make([][]uint32, 0, 400)
	carets := []observe.ActivityRead{bar[0]} // the glass came to rest, and the record names the caret
	spinner := observe.Box{210, 400, 20, 20}
	var spins []observe.ActivityRead // no glass: the record names the spinner
	for i := range 400 {
		count := uint64(i + 2) //nolint:gosec // small
		moving = append(moving, observe.ActivityRead{Count: count, Box: glass})
		spins = append(spins, observe.ActivityRead{Count: count + 10, Box: spinner})
		carets = append(carets, observe.ActivityRead{Count: count + 10, Box: caret})
		blink, turn := tiles(1), at(spinnerTile)
		if i/10%2 == 0 { // half a second on, half a second off
			blink[caretTile] = 9
		}
		turn[spinnerTile] += uint32(i % 8) //nolint:gosec // small
		two := append([]uint32(nil), blink...)
		two[spinnerTile] = turn[spinnerTile]
		letter, label := slices.Clone(blink), slices.Clone(turn) // another picture under the caret, and under the spinner
		letter[caretTile] += 20
		label[spinnerTile] += 20
		typed, gone = append(typed, letter), append(gone, label)
		blinking, turning, both = append(blinking, blink), append(turning, turn), append(both, two)
	}
	onCaret := tiles(1)
	onCaret[caretTile] = 7
	clock := []observe.ActivityRead{{Count: 9, Box: observe.Box{55, 13, 292, 38}}}
	late := append([][]uint32{nil, nil}, turning...) // the first frames do not come
	still := [][]uint32{before}
	few := [][]uint32{before, before, nil}        // no frame comes any more, too early to tell what moves
	half := append(slices.Repeat(still, 10), nil) // after half a second: a spinner would have been seen, a caret not
	halfSpun := append(slices.Clone(turning[:10]), nil)
	const quiet, now = time.Minute, 30 * time.Millisecond // how long before the input the screen last moved
	spinning := service.InputDone{Effect: json.RawMessage(`{"screen_changed":false}`), Moving: []int64{210, 400, 20, 20}}
	everywhere := service.InputDone{Effect: json.RawMessage(`{"screen_changed":false}`), Moving: []int64{0, 100, 402, 774}}
	changed := service.InputDone{Effect: json.RawMessage(`{"screen_changed":true}`)}
	proven := spinning // the settle's own reads prove the spinner a loop
	proven.Activity = []service.ActivitySample{settleRead(1400*time.Millisecond, 3, spinner), settleRead(900*time.Millisecond, 4, spinner),
		settleRead(300*time.Millisecond, 5, spinner)}
	for _, tc := range []struct { //nolint:govet // read order
		name    string
		rest    time.Duration // 0: it cannot be told
		starved bool          // rest is only because the machine was too busy to draw
		was     [][]uint32    // the looks before the input
		frames  [][]uint32    // those after it
		after   []observe.ActivityRead
		done    service.InputDone
		met     bool
	}{
		{name: "an empty place beside a tab bar", rest: quiet, was: still, frames: still, after: bar, done: service.InputDone{Effect: json.RawMessage(`{"screen_changed":false}`)}},
		{name: "the same, and no settle", rest: quiet, was: still, frames: still, after: bar},
		{name: "the same while the glass still moves from the last touch", rest: now, was: still, frames: still, after: moving},
		{name: "another tab", rest: quiet, was: still, frames: [][]uint32{after}, after: bar, met: true},
		{name: "one tile changed: a switch", rest: quiet, was: still, frames: [][]uint32{at(40)}, after: bar, met: true},
		{name: "the page changes late", rest: quiet, was: still, frames: [][]uint32{before, before, after}, after: bar, met: true},
		{name: "it changed and changed back, as the settle saw", rest: quiet, was: still, frames: still, after: bar, done: changed, met: true},
		{name: "a spinner appears on a still page", rest: quiet, was: still, frames: turning, after: moving, done: spinning, met: true},
		{name: "the same, and the record names it", rest: quiet, was: still, frames: turning, after: spins, done: proven, met: true},
		{name: "a spinner appears beside a blinking caret", rest: now, was: blinking, frames: both, after: moving, done: everywhere, met: true},
		{name: "a caret appears", rest: quiet, was: still, frames: blinking, after: carets[1:], met: true},
		{name: "only a spinner that turned before", rest: now, was: turning, frames: turning, after: moving, done: spinning},
		{name: "the same, and the machine was too busy to draw it for a while", rest: quiet, starved: true, was: turning, frames: turning, after: moving, done: spinning},
		{name: "the same, and the first frames did not come", rest: now, was: late, frames: turning, after: moving, done: spinning},
		{name: "a caret, and too few frames came to know it", rest: now, was: few, frames: blinking, after: moving, done: changed},
		{name: "a spinner, and too few frames came to know it", rest: now, was: few, frames: turning, after: moving, done: spinning},
		{name: "a switch, and too few frames came", rest: now, was: few, frames: [][]uint32{at(40)}, after: moving, met: true},
		{name: "a spinner appears, and frames came for half a second only", rest: now, was: half, frames: both, after: moving, done: everywhere, met: true},
		{name: "a caret, and frames came for half a second only", rest: now, was: half, frames: blinking, after: moving, done: changed},
		{name: "a spinner that turned in that half second", rest: now, was: halfSpun, frames: turning, after: moving, done: spinning},
		{name: "a caret and a spinner that moved before", rest: now, was: both, frames: both, after: moving, done: everywhere},
		{name: "the same, and how long it was still cannot be told", was: both, frames: both, after: moving, done: everywhere},
		{name: "that spinner goes, and the last update is the clock's", rest: now, was: turning, frames: still, after: clock, met: true},
		{name: "only the clock drew", rest: quiet, was: still, frames: still, after: clock},
		{name: "a switch beside a spinner that turned before", rest: now, was: turning, frames: [][]uint32{at(40)}, after: bar, done: spinning, met: true},
		{name: "a caret that blinked before, named by the record", rest: now, was: blinking, frames: blinking, after: carets},
		{name: "a caret blinks under the glass, and the settle took it for a change", rest: now, was: blinking, frames: blinking, after: moving, done: changed},
		{name: "a switch beside that caret", rest: now, was: blinking, frames: [][]uint32{at(40)}, after: moving, done: everywhere, met: true},
		{name: "a switch in the same tile as that caret", rest: now, was: blinking, frames: [][]uint32{onCaret}, after: moving, met: true},
		{name: "a letter typed beside that caret, which goes on blinking", rest: now, was: blinking, frames: typed, after: moving, done: changed, met: true},
		{name: "another picture under a spinner: it cannot be told from its turning", rest: now, was: turning, frames: gone, after: moving, done: spinning},
		{name: "another tab beside that caret", rest: now, was: blinking, frames: [][]uint32{after}, after: moving, met: true},
		{name: "no picture: the record alone judges", rest: quiet, after: bar, met: true},
	} {
		o := &fakeObserver{screens: []ports.Screen{screenOf()}, frames: tc.was, age: tc.rest, records: []observe.ActivityRead{{Count: 1}}}
		if tc.starved {
			o.drawnAge = now
		}
		a := newAround(o, "tap")
		expecting, refused := a.verbs.Arm(t.Context(), &a.call, o.clock.now, &service.Conditions{Change: true, Timeout: seconds(4)})
		if refused != nil || expecting == nil {
			t.Fatalf("%s: %+v %s", tc.name, refused, a.stdout.String())
		}
		if once := tc.rest == quiet && !tc.starved; tc.was != nil && (o.frame == 1) != once {
			t.Errorf("%s: %d looks before the input, one is enough: %v", tc.name, o.frame, once)
		}
		o.records, o.recordAt, o.frames, o.frame = tc.after, 0, tc.frames, 0
		if tc.rest == quiet { // the input itself drew
			o.age = now
		}
		found := expecting.Check(t.Context(), &tc.done)
		if met := found.Failed == nil; met != tc.met {
			t.Errorf("%s: met %v, want %v", tc.name, met, tc.met)
		}
	}
}

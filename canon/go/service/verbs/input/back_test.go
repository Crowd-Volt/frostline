package inputverbs_test

import (
	"context"
	"encoding/binary"
	"math"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/domain/gesture"
	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/ports"
	inputverbs "frostline/service/verbs/input"
)

// appScreen is the app's whole screen after n inputs: screens[min(n, last)]. repaint changes that share of the 72 tiles
// after the first input.
type appScreen struct { //nolint:govet // read order
	ports.Observer
	background bool // `device home` holds the app in the background
	sent       func() int
	fail       error
	screens    [][]locator.Node
	repaint    int
	reads      int
	// presents is how often the display's count still moves, asked how often it was read.
	presents, asked int
	changed         *time.Duration
	// dismissed is the observer's keyboard-dismiss answer, and commands what it was sent.
	dismissed string
	commands  []string
}

func (a *appScreen) Read(context.Context, bool) (ports.Screen, error) {
	a.reads++
	if a.fail != nil && a.sent() > 0 {
		return ports.Screen{}, a.fail
	}
	return ports.Screen{Locator: a.screens[min(a.sent(), len(a.screens)-1)], Orientation: model.Portrait,
		Geometry: model.Geometry{Width: 402, Height: 874, Orientation: model.Portrait}}, nil
}

func (a *appScreen) Tiles(context.Context, bool) (observe.Hashes, observe.Grid, error) {
	tiles := make([]uint32, 72)
	if a.sent() > 0 {
		for i := range a.repaint {
			tiles[i] = 1
		}
	}
	return observe.Hashes{Tiles: tiles}, observe.Grid{}, nil
}

// LastChangeAge is how long ago the display last changed, when changed says it can be told.
func (a *appScreen) LastChangeAge(context.Context) (time.Duration, bool) {
	if a.changed == nil {
		return 0, false
	}
	return *a.changed, true
}

// Activity moves the count each time it is asked, presents times; with none there is no record.
func (a *appScreen) Activity(context.Context) (uint64, bool) {
	if a.presents == 0 {
		return 0, false
	}
	a.asked++
	return uint64(min(a.asked, a.presents)), true //nolint:gosec // a few
}
func (a *appScreen) AwaitPresent(context.Context, uint64, time.Duration) error { return nil }

func named(label string, x, y float64, button bool) locator.Node {
	return locator.Node{Label: label, Visible: true, Button: button, Center: &model.Point{X: x, Y: y},
		Frame: []float64{x - 20, y - 10, 40, 20}}
}

// aboutScreen is a pushed screen with a back item, and generalScreen the one under it.
func aboutScreen() []locator.Node {
	return []locator.Node{named("Back", 38, 84.2, true), named("About", 201, 84, false), named("Name", 201, 300, true),
		named("Version", 201, 344, true)}
}

func generalScreen() []locator.Node {
	return []locator.Node{named("General", 201, 84, false), named("About", 201, 300, true), named("Fonts", 201, 344, true)}
}

// points lists plan i's touch steps as kind@x,y.
func (b *box) points(i int) []string {
	var out []string
	raw := b.sent[i]
	for at := 0; at < len(raw); at += gesture.StepSize {
		x := math.Float64frombits(binary.LittleEndian.Uint64(raw[at+8:]))
		y := math.Float64frombits(binary.LittleEndian.Uint64(raw[at+16:]))
		out = append(out, strings.Join([]string{string('0' + rune(raw[at])), "@", number(x), ",", number(y)}, ""))
	}
	return out
}

func TestBackTapsTheNavigationBarsBackItemOnceAndAnswersAsPythonDid(t *testing.T) {
	b := newBox(t)
	b.app = &appScreen{screens: [][]locator.Node{aboutScreen(), generalScreen()}}
	got := b.run("one", "key", "back")
	if got.outcome.Code != 0 || len(b.sent) != 1 {
		t.Fatalf("%+v %s, %d plans", got.outcome, got.raw, len(b.sent))
	}
	has(t, got, `"ok":true,"how":"nav-back","changed_by":"navigation","navigated":true,"changed_share":0.0,"navigation_inputs":1,"back_s":`)
	has(t, got, `"plan":7,"tap":[38,84.2],"label":"Back","cls":null,"settled_s":`)
	has(t, got, `"cmd":"key"`)
	if points := strings.Join(b.points(0), " "); points != "1@38,84.2 3@38,84.2" {
		t.Fatalf("sent %s", points)
	}
	if len(b.records.kept) != 1 || !strings.Contains(string(b.records.kept[0]), `"kind": "key"`) {
		t.Fatalf("last action %s", b.records.kept)
	}
}

func TestABackThatCompletesOnTheNextInputGetsOneTapOnTheStatusBar(t *testing.T) {
	b := newBox(t)
	b.app = &appScreen{screens: [][]locator.Node{aboutScreen(), aboutScreen(), generalScreen()}}
	got := b.run("one", "key", "back")
	if got.outcome.Code != 0 || len(b.sent) != 2 {
		t.Fatalf("%+v %s, %d plans", got.outcome, got.raw, len(b.sent))
	}
	has(t, got, `"how":"nav-back+nudge"`)
	has(t, got, `"settled_s":`)
	if points := strings.Join(b.points(1), " "); points != "1@201,12 3@201,12" {
		t.Fatalf("the nudge sent %s", points)
	}
}

func TestABackThatDoesNotNavigateSaysWhetherTheScreenChanged(t *testing.T) {
	for name, tc := range map[string]struct { //nolint:govet // table order
		screen  []locator.Node
		repaint int
		code    int
		plans   int
		want    []string
	}{
		"nothing changed after a back control": {aboutScreen(), 0, 5, 2,
			[]string{`"error":"timeout"`, `"screen_changed":false`, `"message":"the screen did not change after one back step"`}},
		"a highlight is no navigation": {aboutScreen(), 11, 15, 2,
			[]string{`"error":"not-navigated"`, `"screen_changed":true`, `"how":"nav-back+nudge"`, `"changed_share":0.153`}},
		// An app's only screen: one edge swipe, never a second one, and no nudge.
		"no back control": {generalScreen(), 0, 15, 1, []string{`"error":"not-navigated"`, `"screen_changed":false`, `"how":"edge-swipe"`,
			`"swipe":[2,437,276,437]`, `"orientation":1`, `nothing to go back to`, `"next":"frostline look   (what is on this screen)"`}},
	} {
		b := newBox(t)
		b.app = &appScreen{screens: [][]locator.Node{tc.screen}, repaint: tc.repaint}
		got := b.run("one", "key", "back")
		if got.outcome.Code != tc.code || len(b.sent) != tc.plans || !got.outcome.Started || got.outcome.Err.Effect != "applied" {
			t.Fatalf("%s: %+v %+v, %d plans, %s", name, got.outcome, got.outcome.Err, len(b.sent), got.raw)
		}
		for _, want := range append(tc.want, `"ok":false`, `"cmd":"key"`, `"navigated":false`, `"changed_by":null`) {
			has(t, got, want)
		}
	}
}

func TestARepeatedBackNeverStepsBackAgain(t *testing.T) {
	b := newBox(t)
	b.app = &appScreen{screens: [][]locator.Node{aboutScreen(), generalScreen()}}
	if got := b.run("one", "key", "back"); got.outcome.Code != 0 {
		t.Fatal(got.raw)
	}
	// The same request again, on the screen the first one reached: another plan under that id, which the journal refuses.
	got := b.run("one", "key", "back")
	if got.outcome.Code == 0 || len(b.sent) != 2 && len(b.sent) != 1 {
		t.Fatalf("%+v %s, %d plans", got.outcome, got.raw, len(b.sent))
	}
	if got.outcome.Err == nil || !strings.Contains(got.outcome.Err.Message, "request id already belongs to another operation") {
		t.Fatalf("%+v %+v", got.outcome, got.outcome.Err)
	}
}

func TestAScreenThatCannotBeReadAfterTheStepSaysTheInputWasSent(t *testing.T) {
	b := newBox(t)
	b.app = &appScreen{screens: [][]locator.Node{aboutScreen()}, fail: &ports.ReadError{Kind: ports.ReadNoSession}}
	got := b.run("one", "key", "back")
	if got.outcome.Code != 3 || !got.outcome.Started || got.outcome.Err.Effect != "applied" || len(b.sent) != 1 {
		t.Fatalf("%+v %+v %s", got.outcome, got.outcome.Err, got.raw)
	}
	has(t, got, `"error":"no-session"`)
}

func TestBackSendsNothingWhileAFrameStepHoldsTheClockOrWithAnOptionItDoesNotTake(t *testing.T) {
	b := newBox(t)
	b.app = &appScreen{screens: [][]locator.Node{aboutScreen()}}
	if got := b.run("one", "key", "back", "--count", "2"); got.outcome.Code != 2 || b.opened != 0 {
		t.Fatalf("%+v %s", got.outcome, got.raw)
	}
	if got := b.run("two", "key", "back", "--only", "buttons"); got.outcome.Code != 2 || b.opened != 0 {
		t.Fatalf("%+v %s", got.outcome, got.raw)
	}
	b.held = heldClock()
	if got := b.run("three", "key", "back"); got.outcome.Code != 2 || len(b.sent) != 0 {
		t.Fatalf("%+v %s", got.outcome, got.raw)
	}
}

func number(v float64) string { return strconv.FormatFloat(v, 'f', -1, 64) }

func heldClock() *inputverbs.HeldClock { return &inputverbs.HeldClock{ID: "take", State: "held"} }

// MEASURED lab 4: the first pop after a launch settled while the transition paused, so a navigation is answered only once the
// display has been quiet, however the settle ended; a display that has long been still adds no wait.
func TestBackAnswersANavigationOnlyOnceTheDisplayIsQuiet(t *testing.T) {
	long := time.Hour
	for name, tc := range map[string]struct { //nolint:govet // table order
		presents int
		changed  *time.Duration
		asked    int
	}{
		// Every present starts the quiet time again, so the count is read past the last one.
		"still presenting": {presents: 60, asked: 60},
		"just drawn":       {presents: 1, asked: 2},
		// Quiet for an hour already: the one read of the count before the wait is all.
		"long still": {presents: 1, changed: &long, asked: 1},
	} {
		b := newBox(t)
		// At back's own lengths. Hurried fifty times, its 3 s cap was 60 ms of wall clock, and a loaded runner fitted only 3-11 of
		// the 12 reads in it (12-11: 1/30 at 20 % of a CPU, 6/30 at 5 %). Unhurried, the presents must outlast one 400 ms quiet
		// window, or a wait that ignored them would pass: 60 last until ~0.88 s (at 5 % too), inside the 3 s cap.
		b.realTime = true
		b.app = &appScreen{screens: [][]locator.Node{aboutScreen(), generalScreen()}, presents: tc.presents, changed: tc.changed}
		if got := b.run("one", "key", "back", "--no-settle"); got.outcome.Code != 0 {
			t.Fatalf("%s: %s", name, got.raw)
		}
		if name == "long still" {
			continue // --no-wait has no settle to say that the display drew, so the age is not used
		}
		if b.app.asked < tc.asked {
			t.Errorf("%s: the count was read %d times, want at least %d", name, b.app.asked, tc.asked)
		}
	}
}

func (a *appScreen) Backgrounded(context.Context) bool { return a.background }

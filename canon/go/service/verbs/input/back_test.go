package inputverbs_test

import (
	"context"
	"encoding/binary"
	"math"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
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
	// covered names the labels the app's hit test says a touch cannot reach, and the view that takes it instead (coveredIDs the
	// node ids, for identical labels); hitAsks counts the hit tests.
	covered    map[string]ports.Hit
	coveredIDs map[observe.NodeID]ports.Hit
	hitAsks    int
	// coverAsks, when set, is how many hit tests see covered and coveredIDs: a screen still sliding in over the one it replaces.
	coverAsks int
	// pushed, when set, is the screen a tap just before back pushed: the first read still sees screens[0], later reads before
	// any input see it.
	pushed []locator.Node
	// cuts is what was not read of the screen after n inputs, as screens has it.
	cuts []*observe.TreeCut
	// firstAfter and lastAfter are the host times of the first and the last read after the first input.
	firstAfter, lastAfter time.Time
}

// guestNodes are the observer's nodes the locator nodes were made from, with ids from 1.
func guestNodes(nodes []locator.Node) []observe.Node {
	out := make([]observe.Node, len(nodes))
	id := observe.NodeID(0)
	for i := range nodes {
		n := &nodes[i]
		id++
		out[i] = observe.Node{ID: id, Label: n.Label, Text: n.Text, Class: n.Class, Center: []float64{n.Center.X, n.Center.Y},
			Frame: n.Frame, Visible: yes(), Button: n.Button}
	}
	return out
}

func (a *appScreen) screen() []locator.Node {
	if a.pushed != nil && a.sent() == 0 && a.reads > 1 {
		return a.pushed
	}
	return a.screens[min(a.sent(), len(a.screens)-1)]
}

func (a *appScreen) Hits(_ context.Context, ids []observe.NodeID) (map[observe.NodeID]ports.Hit, error) {
	a.hitAsks++
	out := map[observe.NodeID]ports.Hit{}
	nodes := a.screen()
	moving := a.coverAsks == 0 || a.hitAsks <= a.coverAsks
	for _, id := range ids {
		if h, ok := a.coveredIDs[id]; ok && moving {
			out[id] = h
		} else if h, ok := a.covered[nodes[id-1].Label]; ok && moving {
			out[id] = h
		} else {
			out[id] = ports.Hit{Hit: yes()}
		}
	}
	return out, nil
}

func (a *appScreen) Read(context.Context, bool) (ports.Screen, error) {
	a.reads++
	if a.sent() > 0 {
		if a.firstAfter.IsZero() {
			a.firstAfter = time.Now()
		}
		a.lastAfter = time.Now()
	}
	if a.fail != nil && a.sent() > 0 {
		return ports.Screen{}, a.fail
	}
	var cut *observe.TreeCut
	if len(a.cuts) != 0 {
		cut = a.cuts[min(a.sent(), len(a.cuts)-1)]
	}
	return ports.Screen{Locator: a.screen(), Nodes: guestNodes(a.screen()), Orientation: model.Portrait, Cut: cut,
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
func (a *appScreen) Search(ctx context.Context, _ uint32) (ports.Screen, error) {
	return a.Read(ctx, false)
}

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
			[]string{`"error":"timeout"`, `"screen_changed":false`, `"message":"the screen did not change in `,
				` s after one back step (a tap on 'Back', then one on the status bar); the back input had been sent: check the screen before you repeat it"`}},
		"a highlight is no navigation": {aboutScreen(), 11, 15, 2,
			[]string{`"error":"not-navigated"`, `"screen_changed":true`, `"how":"nav-back+nudge"`, `"changed_share":0.153`}},
		// An app's only screen: one edge swipe, never a second one, and no nudge.
		"no back control": {generalScreen(), 0, 15, 1, []string{`"error":"not-navigated"`, `"screen_changed":false`, `"how":"edge-swipe"`,
			`"swipe":[2,437,276,437]`, `"orientation":1`, `nothing to go back to`, `"hint":"what is on this screen"`, `"next":"frostline look"`}},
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
		// At back's own lengths. At the default pace (fifty times shorter) its 3 s cap was 60 ms of wall clock, and a loaded
		// runner fitted only 3-11 of the 12 reads in it (12-11: 1/30 at 20 % of a CPU, 6/30 at 5 %). At full length the presents
		// must outlast one 400 ms quiet window, or a wait that ignored them would pass: 60 last until ~0.88 s (at 5 % too), inside
		// the 3 s cap.
		b.pace = time.Millisecond // back's own lengths
		b.app = &appScreen{screens: [][]locator.Node{aboutScreen(), generalScreen()}, presents: tc.presents, changed: tc.changed}
		if got := b.run("one", "key", "back"); got.outcome.Code != 0 {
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

func (a *appScreen) Scene(context.Context) ports.SceneHold {
	if a.background {
		return ports.SceneHome
	}
	return ports.SceneShown
}

// checkoutScreen is the team box's 12-08 screen: a full-screen sheet over a stack screen whose "Go back" stays in the tree.
func checkoutScreen() []locator.Node {
	back := named("Go back", 38, 92, false)
	back.Class = "RCTViewComponentView"
	sheet := named("checkout-sheet-surface", 201, 437, false)
	sheet.Class, sheet.Frame = "RCTViewComponentView", []float64{0, 0, 402, 874}
	return []locator.Node{back, named("Tinlicker", 201, 300, false), sheet, named("or Make an offer instead", 201, 796, true)}
}

// underSheet is the hit test's answer for a node under the checkout sheet (node 3).
func underSheet() ports.Hit {
	no, by := false, int64(3)
	return ports.Hit{Hit: &no, By: &by, ByCls: "RCTViewComponentView"}
}

// Team box 12-08: `key back` tapped "Go back" under the sheet, the touch went to the sheet, and the call waited 18.4 s before it
// said the screen did not change. A back control the hit test says no touch reaches is never tapped, and with no other back control
// the call sends nothing at once and names what covers it.
func TestABackControlUnderASheetSendsNothingAndNamesTheSheet(t *testing.T) {
	b := newBox(t)
	b.app = &appScreen{screens: [][]locator.Node{checkoutScreen()}, covered: map[string]ports.Hit{"Go back": underSheet()}}
	got := b.run("one", "key", "back")
	if got.outcome.Code == 0 || len(b.sent) != 0 || got.outcome.Started || b.app.hitAsks != 2 {
		t.Fatalf("%+v %+v, %d plans, %d hit tests, %s", got.outcome, got.outcome.Err, len(b.sent), b.app.hitAsks, got.raw)
	}
	for _, want := range []string{`"ok":false`, `"cmd":"key"`, `"error":"occluded"`, `"navigation_inputs":0`, `"how":"nav-back"`,
		`"label":"Go back"`, `"cls":"RCTViewComponentView"`,
		`"covered_by":[{"cls":"RCTViewComponentView","frame":[0,0,402,874],"label":"checkout-sheet-surface"}]`,
		`"message":"the back control 'Go back' is covered by RCTViewComponentView 'checkout-sheet-surface', so a tap there would not reach it; nothing was sent"`,
		`"hint":"see what covers it, then tap that sheet's own close or back control, or swipe it down; --allow-occluded is for a control that you see uncovered"`,
		`"next":"frostline look"`, `"or":["frostline key back --allow-occluded"]`} {
		has(t, got, want)
	}
}

// --allow-occluded is the way past a false "occluded": with every back control covered, back taps its first choice whatever the
// hit test says, and the reply (JSON and text) says the flag was used and what the hit test named.
func TestAllowOccludedTapsTheFirstBackControlWhenEveryOneIsCovered(t *testing.T) {
	b := newBox(t)
	b.app = &appScreen{screens: [][]locator.Node{checkoutScreen(), generalScreen()}, covered: map[string]ports.Hit{"Go back": underSheet()}}
	got := b.run("one", "key", "back", "--allow-occluded")
	if got.outcome.Code != 0 || len(b.sent) != 1 {
		t.Fatalf("%+v %s, %d plans", got.outcome, got.raw, len(b.sent))
	}
	for _, want := range []string{`"allow_occluded":true`, `"tap":[38,92],"label":"Go back"`,
		`"covered_by":[{"cls":"RCTViewComponentView","frame":[0,0,402,874],"label":"checkout-sheet-surface"}]`} {
		has(t, got, want)
	}
	if points := strings.Join(b.points(0), " "); points != "1@38,92 3@38,92" {
		t.Fatalf("sent %s", points)
	}
	text := newBox(t)
	text.human = true
	text.app = &appScreen{screens: [][]locator.Node{checkoutScreen(), generalScreen()}, covered: map[string]ports.Hit{"Go back": underSheet()}}
	if got := text.run("two", "key", "back", "--allow-occluded"); got.raw !=
		"✓ Went back (tapped through RCTViewComponentView 'checkout-sheet-surface', --allow-occluded)" {
		t.Fatalf("text reply %q", got.raw)
	}
}

// With several back controls covered, the refusal names the first one's cover and --allow-occluded taps the first one, as the
// help says: "Go back" (38,92), not the sheet-covered "Back" after it.
func TestEveryBackControlCoveredMeansTheFirstOne(t *testing.T) {
	covered := map[string]ports.Hit{"Go back": underSheet(), "Back": underSheet()}
	refused := newBox(t)
	refused.app = &appScreen{screens: [][]locator.Node{append(checkoutScreen(), named("Back", 60, 500, true))}, covered: covered}
	got := refused.run("one", "key", "back")
	has(t, got, `"error":"occluded"`)
	has(t, got, `"label":"Go back"`)
	forced := newBox(t)
	forced.app = &appScreen{screens: [][]locator.Node{append(checkoutScreen(), named("Back", 60, 500, true)), generalScreen()}, covered: covered}
	got = forced.run("two", "key", "back", "--allow-occluded")
	if got.outcome.Code != 0 || len(forced.sent) != 1 {
		t.Fatalf("%+v %s", got.outcome, got.raw)
	}
	has(t, got, `"tap":[38,92],"label":"Go back"`)
	if points := strings.Join(forced.points(0), " "); points != "1@38,92 3@38,92" {
		t.Fatalf("sent %s", points)
	}
}

// An agent that passes --allow-occluded every time never turns a working back into a timeout: a back control a touch reaches is
// tapped exactly as without the flag (here the sheet's own Back, not the covered "Go back"), and no cover is named.
func TestAllowOccludedTapsAReachableControlAsWithoutTheFlag(t *testing.T) {
	for name, argv := range map[string][]string{"plain": {"key", "back"}, "flag": {"key", "back", "--allow-occluded"}} {
		b := newBox(t)
		b.app = &appScreen{screens: [][]locator.Node{append(checkoutScreen(), named("Back", 60, 500, true)), generalScreen()},
			covered: map[string]ports.Hit{"Go back": underSheet()}}
		got := b.run("one", argv...)
		if got.outcome.Code != 0 || len(b.sent) != 1 || strings.Contains(got.raw, "covered_by") || strings.Contains(got.raw, "allow_occluded") {
			t.Fatalf("%s: %+v %s, %d plans", name, got.outcome, got.raw, len(b.sent))
		}
		has(t, got, `"tap":[60,500],"label":"Back"`)
		if points := strings.Join(b.points(0), " "); points != "1@60,500 3@60,500" {
			t.Fatalf("%s: sent %s", name, points)
		}
	}
}

// A forced tap whose screen cannot be read afterwards, or whose status-bar nudge cannot be sent, still says in its failure that the
// flag was used and what the hit test named; one that changed nothing adds that the hit test had said so.
func TestAForcedTapsFailureSaysItWasForced(t *testing.T) {
	cover := `"covered_by":[{"cls":"RCTViewComponentView","frame":[0,0,402,874],"label":"checkout-sheet-surface"}]`
	unread := newBox(t)
	unread.app = &appScreen{screens: [][]locator.Node{checkoutScreen()}, covered: map[string]ports.Hit{"Go back": underSheet()},
		fail: &ports.ReadError{Kind: ports.ReadNoSession}}
	got := unread.run("one", "key", "back", "--allow-occluded")
	if got.outcome.Code == 0 || !got.outcome.Started || len(unread.sent) != 1 {
		t.Fatalf("%+v %s", got.outcome, got.raw)
	}
	for _, want := range []string{`"error":"no-session"`, `"allow_occluded":true`, cover} {
		has(t, got, want)
	}
	// a nudge the runner refuses keeps its own classification and exit, as without the flag, and adds the two fields
	stale := model.Fail(model.CodeStaleSession, model.StageInject, model.EffectNone, "the device session changed")
	plain := &answer{}
	for _, force := range []bool{false, true} {
		nudged := newBox(t)
		nudged.nudgeErr = stale
		nudged.app = &appScreen{screens: [][]locator.Node{checkoutScreen()}, covered: map[string]ports.Hit{"Go back": underSheet()}}
		argv := []string{"key", "back"}
		if force {
			argv = append(argv, "--allow-occluded")
		}
		if !force { // without the flag the covered control is refused, so the plain run taps a reachable copy of it
			nudged.app.covered = nil
		}
		got = nudged.run("two", argv...)
		if got.outcome.Err == nil || got.outcome.Err.Code != wire.CodeStaleSession || !got.outcome.Started || len(nudged.sent) != 2 {
			t.Fatalf("force %v: %+v %+v %s", force, got.outcome, got.outcome.Err, got.raw)
		}
		data := string(got.outcome.Err.Data) + got.raw
		if !force {
			plain = got
			if strings.Contains(data, "allow_occluded") {
				t.Fatalf("plain: %s", data)
			}
			continue
		}
		if got.outcome.Code != plain.outcome.Code || got.outcome.Err.Message != plain.outcome.Err.Message ||
			!strings.Contains(data, `"allow_occluded":true`) || !strings.Contains(data, cover) || strings.Contains(data, "could not be sent") {
			t.Fatalf("forced %+v %+v %s, plain %+v", got.outcome, got.outcome.Err, data, plain.outcome)
		}
	}
	quiet := newBox(t)
	quiet.app = &appScreen{screens: [][]locator.Node{checkoutScreen()}, covered: map[string]ports.Hit{"Go back": underSheet()}}
	got = quiet.run("three", "key", "back", "--allow-occluded")
	for _, want := range []string{`"allow_occluded":true`, cover,
		"; the hit test had said RCTViewComponentView 'checkout-sheet-surface' covers the back control"} {
		has(t, got, want)
	}
}

// A Code Mode or MCP caller has no --allow-occluded (d.key takes no such option), so its covered refusal never names the flag.
func TestACoveredRefusalNamesTheFlagOnlyToTheCLI(t *testing.T) {
	for _, origin := range []wire.Origin{wire.OriginCodeMode, wire.OriginMCP} {
		b := newBox(t)
		b.origin = origin
		b.app = &appScreen{screens: [][]locator.Node{checkoutScreen()}, covered: map[string]ports.Hit{"Go back": underSheet()}}
		got := b.run("one", "key", "back")
		has(t, got, `"error":"occluded"`)
		if strings.Contains(got.raw, "allow-occluded") {
			t.Fatalf("%s: %s", origin, got.raw)
		}
	}
}

// --allow-occluded is back's alone: any other key, or a timeline, is a usage error and sends nothing.
func TestAllowOccludedGoesWithKeyBackOnly(t *testing.T) {
	b := newBox(t)
	b.app = &appScreen{screens: [][]locator.Node{aboutScreen()}}
	for _, argv := range [][]string{{"key", "return", "--allow-occluded"}, {"key", "--timeline", "up@0-100", "--allow-occluded"},
		{"key", "back", "--timeline", "up@0-100", "--allow-occluded"}} {
		got := b.run("one", argv...)
		if got.outcome.Code != 2 || len(b.sent) != 0 || !strings.Contains(got.raw, "--allow-occluded goes with key back") {
			t.Fatalf("%v: %+v %s", argv, got.outcome, got.raw)
		}
	}
}

// A covered back control gives way to the next one a touch reaches: the sheet's own Back.
func TestACoveredBackControlGivesWayToOneATouchReaches(t *testing.T) {
	b := newBox(t)
	sheetBack := named("Back", 60, 500, true)
	b.app = &appScreen{screens: [][]locator.Node{append(checkoutScreen(), sheetBack), generalScreen()},
		covered: map[string]ports.Hit{"Go back": underSheet()}}
	got := b.run("one", "key", "back")
	if got.outcome.Code != 0 || len(b.sent) != 1 {
		t.Fatalf("%+v %s, %d plans", got.outcome, got.raw, len(b.sent))
	}
	has(t, got, `"tap":[60,500],"label":"Back"`)
	if points := strings.Join(b.points(0), " "); points != "1@60,500 3@60,500" {
		t.Fatalf("sent %s", points)
	}
}

// A step back that changes nothing answers within about two windows of app time (3 s, then 3 s after the nudge), near the tap's
// own settle budget: it took 18.4 s on the team box (12-08), which reads as a hang.
func TestABackThatChangesNothingAnswersWithinTwoWindows(t *testing.T) {
	const pace = 150 * time.Microsecond // one app second is 0.15 s of host time
	for name, screen := range map[string][]locator.Node{"back control": aboutScreen(), "edge swipe": generalScreen()} {
		b := newBox(t)
		b.pace = pace
		b.app = &appScreen{screens: [][]locator.Node{screen}}
		got := b.run("one", "key", "back")
		if got.outcome.Code == 0 || b.app.firstAfter.IsZero() {
			t.Fatalf("%s: %s", name, got.raw)
		}
		// The reads after the input span the waits: two windows are 0.9 s here; the old 3 s + 15 s (or 3 s + 12 s for an edge swipe)
		// took 2.7 s (2.25 s). The bound leaves room for a loaded host.
		took := b.app.lastAfter.Sub(b.app.firstAfter)
		if appS := float64(took) / float64(pace) / 1000; appS > 12 {
			t.Errorf("%s: answered after %.1f s of app time, want about 6", name, appS)
		}
	}
}

// A --deadline that ends while back waits for the screen is a timeout that names the deadline, never "the screen could not be read".
func TestADeadlineThatEndsWhileBackWaitsIsATimeout(t *testing.T) {
	b := newBox(t)
	b.pace = 500 * time.Microsecond // the first window alone is 1.5 s of host time, past the 1 s deadline
	b.app = &appScreen{screens: [][]locator.Node{aboutScreen()}}
	got := b.run("one", "key", "back", "--deadline", "1")
	if got.outcome.Code != 5 || !got.outcome.Started {
		t.Fatalf("%+v %+v %s", got.outcome, got.outcome.Err, got.raw)
	}
	has(t, got, `"error":"timeout"`)
	has(t, got, `"message":"the call's deadline passed while back read the screen (the back input had been sent: check the screen before you repeat it)"`)
}

// A presenter's "Go back" under a sheet and the sheet's own identical "Go back" are two controls, judged apart: the topmost (the
// sheet's) is tapped when reached, the presenter's when only the sheet's is covered, and neither when both are.
func TestIdenticalBackControlsAreJudgedApart(t *testing.T) {
	b := newBox(t)
	screen := checkoutScreen()
	own := screen[0] // the same class, label and centre, drawn on the sheet: after it in observation order, so topmost
	screen = append(screen, own)
	b.app = &appScreen{screens: [][]locator.Node{screen, generalScreen()}, coveredIDs: map[observe.NodeID]ports.Hit{1: underSheet()}}
	got := b.run("one", "key", "back")
	if got.outcome.Code != 0 || len(b.sent) != 1 {
		t.Fatalf("%+v %s, %d plans", got.outcome, got.raw, len(b.sent))
	}
	// The presenter's reachable and the sheet's covered: the sheet's (topmost) gives way to the presenter's.
	b = newBox(t)
	b.app = &appScreen{screens: [][]locator.Node{screen, generalScreen()}, coveredIDs: map[observe.NodeID]ports.Hit{5: underSheet()}}
	if got := b.run("one", "key", "back"); got.outcome.Code != 0 || len(b.sent) != 1 {
		t.Fatalf("sheet's covered: %d plans, %s", len(b.sent), got.raw)
	}
	// Both covered: nothing is sent.
	b = newBox(t)
	b.app = &appScreen{screens: [][]locator.Node{screen}, coveredIDs: map[observe.NodeID]ports.Hit{5: underSheet(), 1: underSheet()}}
	if got := b.run("one", "key", "back"); len(b.sent) != 0 || !strings.Contains(got.raw, `"error":"occluded"`) {
		t.Fatalf("both covered: %d plans, %s", len(b.sent), got.raw)
	}
}

// The presenter's "Go back" is a button under the sheet; the sheet's own is a plain view (no button role). It is still a choice.
func TestACoveredBackButtonGivesWayToAReachableControlWithNoButtonRole(t *testing.T) {
	b := newBox(t)
	screen := checkoutScreen()
	screen[0].Button = true
	own := named("Go back", 38, 92, false)
	own.Class = "RCTViewComponentView"
	screen = append(screen, own)
	b.app = &appScreen{screens: [][]locator.Node{screen, generalScreen()}, coveredIDs: map[observe.NodeID]ports.Hit{1: underSheet()}}
	if got := b.run("one", "key", "back"); got.outcome.Code != 0 || len(b.sent) != 1 {
		t.Fatalf("%+v %s, %d plans", got.outcome, got.raw, len(b.sent))
	}
}

// depthScreen is ParityLab's push-pop screen at depth, its UINavigationController below the app's own header (Wave2Nav.swift):
// the bar is named after its top item's title, and the table is parity.push.table.<depth>.
func depthScreen(depth int) []locator.Node {
	title, at := "Depth "+strconv.Itoa(depth), func(n locator.Node, class string, id locator.Identifier, w, h float64) locator.Node {
		n.Class, n.ID, n.Frame = class, id, []float64{n.Center.X - w/2, n.Center.Y - h/2, w, h}
		return n
	}
	nodes := []locator.Node{named("Home", 40, 84, true), named("Reset", 110, 84, true), named("route=push-pop#3", 320, 84, false),
		at(named("", 201, 160, false), "UINavigationBar", locator.Identifier(title), 402, 96),
		at(named("Back", 38, 140, true), "UIAccessibilityBackButtonElement", "BackButton", 44, 44),
		named("Depth "+strconv.Itoa(depth-1), 90, 140, false), named("Root", 370, 140, true), named(title, 100, 190, false),
		at(named("", 201, 494, false), "UITableView", locator.Identifier("parity.push.table."+strconv.Itoa(depth)), 402, 560),
		named("Push Deeper", 201, 270, true)}
	for i := 1; i <= 10; i++ {
		nodes = append(nodes, named("Filler row "+strconv.Itoa(i), 201, 270+44*float64(i), true))
	}
	return append(nodes, named(`{"depth":`+strconv.Itoa(depth+1)+`,"pops":`+strconv.Itoa(2-depth)+`,"pushes":2}`, 201, 820, false))
}

// 4.38.37 lab: ParityLab push-pop at Depth 2, `back` popped to Depth 1 (receipt pops=1) and failed not-navigated, because the
// bar sits below the title zone and the labels of the two depths overlap.
func TestABackBetweenDepthsOfANavigationControllerBelowTheTitleZoneWentBack(t *testing.T) {
	b := newBox(t)
	b.app = &appScreen{screens: [][]locator.Node{depthScreen(2), depthScreen(1)}, repaint: 40}
	got := b.run("one", "key", "back")
	if got.outcome.Code != 0 || len(b.sent) != 1 {
		t.Fatalf("%+v %s, %d plans", got.outcome, got.raw, len(b.sent))
	}
	has(t, got, `"ok":true,"how":"nav-back","changed_by":"navigation","navigated":true`)
	b = newBox(t) // the same screen after the step is still no navigation
	b.app = &appScreen{screens: [][]locator.Node{depthScreen(2)}, repaint: 40}
	if got = b.run("one", "key", "back"); got.outcome.Code != 15 {
		t.Fatalf("an unchanged depth answered %+v %s", got.outcome, got.raw)
	}
	has(t, got, `"error":"not-navigated"`)
}

// density-6 (12-14): under load, `back` right after a tap that pushed Bluesky's Create account was refused as "covered by
// RCTViewComponentView": the hit test ran while the new screen still slid in over the old one (11 of 18 devices). A cover is
// judged again once the display is quiet; a control a touch then reaches is tapped, and a cover that stays is still refused
// (TestABackControlUnderASheetSendsNothingAndNamesTheSheet).
func TestACoverSeenMidTransitionIsJudgedAgainOnceTheScreenIsQuiet(t *testing.T) {
	b := newBox(t)
	b.app = &appScreen{screens: [][]locator.Node{checkoutScreen(), generalScreen()}, covered: map[string]ports.Hit{"Go back": underSheet()},
		coverAsks: 1}
	got := b.run("one", "key", "back")
	if got.outcome.Code != 0 || len(b.sent) != 1 || b.app.hitAsks != 2 {
		t.Fatalf("%+v %+v, %d plans, %d hit tests, %s", got.outcome, got.outcome.Err, len(b.sent), b.app.hitAsks, got.raw)
	}
	has(t, got, `"ok":true`)
}

// density-6 (12-14, MEASURED lab 8): the other face of the same race. Back read the screen before the pushed one arrived, found
// no back control and swiped from the edge; the push then arriving read as navigation, so back "passed" and left the app on
// Create account (14 of 72 flow runs). With no back control on the first read, back reads again once the display is quiet.
func TestABackReadBeforeThePushedScreenArrivedReadsItAgain(t *testing.T) {
	b := newBox(t)
	b.app = &appScreen{screens: [][]locator.Node{generalScreen(), generalScreen()}, pushed: aboutScreen()}
	got := b.run("one", "key", "back")
	if got.outcome.Code != 0 || len(b.sent) != 1 {
		t.Fatalf("%+v %+v, %d plans, %s", got.outcome, got.outcome.Err, len(b.sent), got.raw)
	}
	has(t, got, `"ok":true`)
	if strings.Contains(got.raw, `"how":"edge-swipe"`) {
		t.Fatalf("swiped from the edge on the screen the push replaced: %s", got.raw)
	}
}

// Two looks at one screen that both run out of time can end at different places. For `back` that is no other screen: it says that it
// cannot tell, and that its input went out.
func TestBackNeedsMoreThanAPartOfTheScreen(t *testing.T) {
	ranOut, slow := &observe.TreeCut{Unfinished: true}, &observe.TreeCut{Slow: true, Parts: []string{"Shop.Map"}}
	about := append(aboutScreen(), named("Copyright", 201, 388, true), named("Legal", 201, 432, true), named("Licence", 201, 476, true))
	for name, tc := range map[string]struct { //nolint:govet // read order
		before, after       []locator.Node
		cutBefore, cutAfter *observe.TreeCut
		says                string // why it cannot tell, "" when the app went back
	}{
		"the same screen, and the second look ends sooner": {about, about[:2], ranOut, ranOut, "there was no time for all of it in one look"},
		"the same screen, and the first look ended sooner": {about[:2], about, ranOut, nil, "there was no time for all of it in one look"},
		"the same screen without its slow part":            {about, about[1:], nil, slow, "Shop.Map answered too slowly"},
		"another title, both cut":                          {about, generalScreen(), ranOut, ranOut, ""},
		"another title, all read before":                   {aboutScreen(), generalScreen()[:1], nil, ranOut, ""},
		"the back control is gone, all read now":           {aboutScreen(), generalScreen(), slow, nil, ""},
	} {
		b := newBox(t)
		b.app = &appScreen{screens: [][]locator.Node{tc.before, tc.after}, cuts: []*observe.TreeCut{tc.cutBefore, tc.cutAfter}}
		got := b.run("one", "key", "back")
		if tc.says == "" {
			if got.outcome.Code != 0 || !strings.Contains(got.raw, `"navigated":true`) {
				t.Errorf("%s: %+v %s", name, got.outcome, got.raw)
			}
			continue
		}
		if got.outcome.Code != 5 || !got.outcome.Started || got.outcome.Err.Effect != "applied" {
			t.Errorf("%s: %+v %s", name, got.outcome, got.raw)
		}
		for _, want := range []string{"cannot say whether the app went back: part of the app was not read: " + tc.says, "the back input had been sent",
			`"navigated":null`, `"truncated":true`} {
			if !strings.Contains(got.raw, want) {
				t.Errorf("%s: no %q in %s", name, want, got.raw)
			}
		}
	}
}

// 12-23 (MEASURED, an app whose pages have no text at all): the edge swipe went back, and the answer said "did not navigate back (its
// back controls, title and labels are the same)" about two screens that have none. The pixels alone prove no step back, so it still
// fails, but as one that nobody can judge. What was not read comes first: a screen that is empty because it was cut is not blank.
func TestABackBetweenPagesWithNothingToReadIsNotJudged(t *testing.T) {
	clock := named("9:41", 60, 30, false)
	clock.StatusBar = true
	blank, ranOut := []locator.Node{clock, named("", 201, 437, false)}, &observe.TreeCut{Unfinished: true}
	const empty, unread = "it had no title, label or list to read", "part of the app was not read"
	for name, tc := range map[string]struct { //nolint:govet // read order
		before, after       []locator.Node
		cutBefore, cutAfter *observe.TreeCut
		repaint, code       int
		says, navigated     string
	}{
		"nothing to read before or after":  {blank, blank, nil, nil, 40, 5, empty, "null"},
		"blank and the first look was cut": {blank, blank, ranOut, nil, 40, 5, unread, "null"},
		"blank and the last look was cut":  {blank, blank, nil, ranOut, 40, 5, unread, "null"},
		"blank and both were cut":          {blank, blank, ranOut, ranOut, 40, 5, unread, "null"},
		"blank, and nothing moved":         {blank, blank, nil, nil, 0, 15, "nothing to go back to", "false"},
		"the same labels are read twice":   {generalScreen(), generalScreen(), nil, nil, 40, 15, "did not navigate back", "false"},
		"blank, and back to labels":        {blank, generalScreen(), nil, nil, 40, 0, `"ok":true`, "true"},
	} {
		b := newBox(t)
		b.app = &appScreen{screens: [][]locator.Node{tc.before, tc.after}, cuts: []*observe.TreeCut{tc.cutBefore, tc.cutAfter}, repaint: tc.repaint}
		got := b.run("one", "key", "back")
		if got.outcome.Code != tc.code || len(b.sent) != 1 {
			t.Errorf("%s: %+v, %d plans, %s", name, got.outcome, len(b.sent), got.raw)
		}
		for _, want := range []string{tc.says, `"navigated":` + tc.navigated} {
			if !strings.Contains(got.raw, want) {
				t.Errorf("%s: no %q in %s", name, want, got.raw)
			}
		}
		if cut := tc.cutBefore != nil || tc.cutAfter != nil; strings.Contains(got.raw, `"truncated":true`) != cut || cut && strings.Contains(got.raw, empty) {
			t.Errorf("%s: cut and blank are mixed up in %s", name, got.raw)
		}
	}
}

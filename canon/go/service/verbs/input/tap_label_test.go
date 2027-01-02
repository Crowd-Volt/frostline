package inputverbs_test

import (
	"context"
	"encoding/json"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/domain/domaintest"
	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/service"
	inputverbs "frostline/service/verbs/input"
	observeverbs "frostline/service/verbs/observe"
)

// labelScreens is the app `tap-label` looks at: screens[min(inputs sent, last)], what its hit test says, and a display that has
// been still for as long as still says.
type labelScreens struct { //nolint:govet // read order
	// sheetBy is the sheet of iOS that the nth look sees.
	sheetBy func(looks int) *observe.SystemSheet
	ports.Observer
	observeverbs.Verbs // find's words for no match and for several
	sent               func() int
	hits               map[observe.NodeID]ports.Hit
	// hitReads counts the hit tests, and holds, when set, is how long the app says its nodes have been at rest, by hit test.
	hitReads int
	holds    []time.Duration
	// present, when set, is told how long each wait for a next frame may last.
	present func(time.Duration)
	// hitsBy, when set, is what the hit test says now.
	hitsBy  func() map[observe.NodeID]ports.Hit
	seeks   []service.SeekQuery
	screens [][]observe.Node
	// byRead, when set, is the screen by how often the app was looked at, not by the inputs sent.
	byRead [][]observe.Node
	reads  int
	// readErr, when set, is what a read fails with by the inputs sent before it.
	readErr func(sent int) error
	// still is how long ago the display last changed; negative: it cannot be told, and the wait for the target's tiles runs.
	still time.Duration
	// stillBy, when set, is how long ago it last changed, by how often the label was looked for.
	stillBy func(looks int) time.Duration
	// takes, when set, is the time a search for the label takes.
	takes func()
	// app, when set, is the app's own tree of every read.
	app ports.AppTree
	// cut, when set, is what every read left out.
	cut *observe.TreeCut
	// bar is the status bar's height in points.
	bar     float64
	pending bool
	// moving is how many more reads of the tiles see the whole display change.
	moving    int
	tileReads uint32
	// elsewhere: the display presents a new frame on every read, and every frame changes every tile and every cell but those of
	// the rectangle around (it stays still while the rest of the screen draws).
	elsewhere *[4]float64
	presents  uint64
	// stillFrom is the first tiles read (1-based) whose cells around elsewhere hold; the reads before it change them too.
	stillFrom uint32
	// drawing, when set, is the only part of the screen that draws (with elsewhere still): a button fading, not a transition.
	drawing *[4]float64
}

func yes() *bool { v := true; return &v }

func pt(id int32, label, class string, x, y float64) observe.Node {
	return observe.Node{ID: observe.NodeID(id), Label: label, Class: class, Visible: yes(), Center: []float64{x, y},
		Frame: []float64{x - 20, y - 10, 40, 20}}
}

func button(id int32, label string, x, y float64) observe.Node {
	n := pt(id, label, "UIButton", x, y)
	n.Button = true
	return n
}

func (l *labelScreens) nodes() []observe.Node {
	if l.byRead != nil {
		l.reads++
		return append([]observe.Node(nil), l.byRead[min(l.reads-1, len(l.byRead)-1)]...)
	}
	return append([]observe.Node(nil), l.screens[min(l.sent(), len(l.screens)-1)]...)
}

func (l *labelScreens) screen() ports.Screen {
	return ports.Screen{Nodes: l.nodes(), App: l.app, Cut: l.cut, Orientation: model.Portrait, Geometry: model.Geometry{Width: 402, Height: 874, Orientation: model.Portrait}}
}

// Read leaves out what the device's observer does: without all, a view that says nothing of itself.
func (l *labelScreens) Read(_ context.Context, all bool) (ports.Screen, error) {
	if l.readErr != nil {
		if err := l.readErr(l.sent()); err != nil {
			return ports.Screen{}, err
		}
	}
	screen := l.screen()
	if !all {
		screen.Nodes = slices.DeleteFunc(slices.Clone(screen.Nodes), func(n observe.Node) bool { return n.Class == "_UILiquidLensView" })
	}
	return screen, nil
}

func (l *labelScreens) Hits(_ context.Context, ids []observe.NodeID) (map[observe.NodeID]ports.Hit, error) {
	out := map[observe.NodeID]ports.Hit{}
	l.hitReads++
	hits := l.hits
	if l.hitsBy != nil {
		hits = l.hitsBy()
	}
	for _, id := range ids {
		if h, said := hits[id]; said {
			if len(l.holds) != 0 {
				h.Held = l.holds[min(l.hitReads, len(l.holds))-1]
			}
			out[id] = h
		}
	}
	return out, nil
}

func (l *labelScreens) Search(ctx context.Context, _ uint32) (ports.Screen, error) {
	return l.Read(ctx, false)
}

func (l *labelScreens) LastChangeAge(context.Context) (time.Duration, bool) {
	if l.stillBy != nil {
		l.still = l.stillBy(len(l.seeks))
	}
	return l.still, l.still >= 0
}
func (l *labelScreens) AnimationPending(context.Context) bool { return l.pending }
func (l *labelScreens) Activity(context.Context) (uint64, bool) {
	if l.elsewhere != nil {
		l.presents++
		return l.presents, true
	}
	return 0, false
}
func (l *labelScreens) AwaitPresent(_ context.Context, _ uint64, wait time.Duration) error {
	if l.present != nil {
		l.present(wait)
	}
	return nil
}

// Tiles is a display that moves on its first `moving` reads, and never after.
func (l *labelScreens) Tiles(context.Context, bool) (observe.Hashes, observe.Grid, error) {
	tiles := make([]uint32, observe.TileColumns*observe.TileRows)
	if l.moving > 0 {
		l.moving--
		l.tileReads++
		for i := range tiles {
			tiles[i] = l.tileReads
		}
	}
	grid := observe.Grid{Width: 402, Height: 874, StartRow: 54}
	if l.elsewhere == nil {
		return observe.Hashes{Tiles: tiles}, grid, nil
	}
	l.tileReads++
	cells := make([]uint32, observe.CellColumns*observe.CellRows)
	for i := range tiles {
		tiles[i] = l.tileReads
	}
	for i := range cells {
		cells[i] = l.tileReads
		if l.drawing != nil {
			cells[i] = 0
		}
	}
	if l.drawing != nil {
		for _, cell := range grid.CellsIn(*l.drawing) {
			cells[cell] = l.tileReads
		}
	}
	for _, cell := range grid.CellsIn(*l.elsewhere) {
		cells[cell] = l.tileReads
		if l.tileReads >= l.stillFrom {
			cells[cell] = 0
		}
	}
	return observe.Hashes{Tiles: tiles, Cells: cells}, grid, nil
}

func (l *labelScreens) Frame(context.Context) (ports.Pixels, error) {
	return ports.Pixels{RGBA: make([]byte, 402*874*4), Width: 402, Height: 874}, nil
}

func (l *labelScreens) Seek(_ context.Context, _ *service.Request, _ ports.Observer, q service.SeekQuery) (service.Found, *service.Failure) {
	l.seeks = append(l.seeks, q)
	screen := l.screen()
	if l.sheetBy != nil {
		screen.Sheet = l.sheetBy(len(l.seeks))
	}
	if l.takes != nil {
		l.takes()
	}
	return service.Found{Screen: screen, Hits: observe.MatchWithSubstring(screen.Nodes, q.Label, q.Contains), Drawn: map[observe.NodeID]bool{}}, nil
}

func labelBox(t *testing.T, screens ...[]observe.Node) (*box, *labelScreens) {
	t.Helper()
	b := newBox(t)
	b.labels = &labelScreens{screens: screens, still: time.Second, hits: map[observe.NodeID]ports.Hit{}}
	return b, b.labels
}

func TestTapLabelTapsTheMatchOnceAndRepliesAsPythonDoes(t *testing.T) {
	b, _ := labelBox(t, []observe.Node{pt(1, "General", "UILabel", 100, 200), pt(2, "About", "UILabel", 100, 300)})
	got := b.run("a", "tap", "General")
	has(t, got, `"ok":true,"label":"General","cls":"UILabel","tap":[100,200],"frame":[80,190,40,20],"candidates":1,"plan":7,"injector":"done"`)
	has(t, got, `"settle":{"stable":null,"waited_ms":0}`)
	has(t, got, `"time":{"base":"app","durations":{"settle_timeout":{"given":"5.0","app_ms":5000,"wall_ms":5000},"wait":{"given":"0","app_ms":0,"wall_ms":0}},"scale":1}`)
	if got.outcome.Code != 0 || len(b.sent) != 1 || strings.Join(b.steps(0), " ") != "1:0 3:0" || b.sent[0][4] != 40 {
		t.Fatalf("outcome %+v, plans %d %v", got.outcome, len(b.sent), b.steps(0))
	}
	if len(b.records.kept) != 1 || !strings.Contains(string(b.records.kept[0]), `"target": [100.0, 200.0], "kind": "tap"`) {
		t.Fatalf("last action %s", b.records.kept)
	}
	// the same request id again is a repeat: the stored receipt answers
	has(t, b.run("a", "tap", "General"), `"plan":7,"injector":"done"`)
}

// A tap that counts the matches needs all of them from one look at the whole screen; one that takes the match that is there does not.
func TestOnlyATapWithoutAnIndexSearchesTheRestOfAScreen(t *testing.T) {
	for _, args := range [][]string{{"tap", "Save"}, {"tap", "Save", "--index", "0"}, {"tap", "Save", "--index", "-1"}} {
		b, screens := labelBox(t, []observe.Node{button(2, "Save", 120, 200), button(3, "Save", 100, 300)})
		b.run("a", args...)
		if len(screens.seeks) == 0 || slices.ContainsFunc(screens.seeks, func(q service.SeekQuery) bool { return q.Indexed != (len(args) > 2) }) {
			t.Errorf("%v: %+v", args, screens.seeks)
		}
	}
}

// "Done" slides when the first look finds it, and the looks after it do not have it: node 1 is another element there, which stands still.
// Where "Done" stood is no place to tap.
func TestTapLabelNeverTapsWhereTheTargetWas(t *testing.T) {
	moving, rest := false, true
	for name, tc := range map[string]struct { //nolint:govet // read order
		cut   *observe.TreeCut
		still time.Duration
		hits  map[observe.NodeID]ports.Hit
		says  string
	}{
		"the app says it moves": {nil, -1, map[observe.NodeID]ports.Hit{1: {Hit: yes(), Rest: &moving}}, "nothing was tapped"},
		"only its pixels move":  {nil, -1, map[observe.NodeID]ports.Hit{}, "nothing was tapped"},
		"a cut look":            {&observe.TreeCut{Unfinished: true}, -1, map[observe.NodeID]ports.Hit{1: {Hit: yes(), Rest: &moving}}, "part of the app was not read"},
	} {
		b, screens := labelBox(t)
		screens.byRead = [][]observe.Node{{button(1, "Done", 100, 700)}, {button(1, "Home", 40, 100)}}
		screens.still, screens.pending, screens.elsewhere, screens.cut = tc.still, true, &[4]float64{80, 550, 40, 20}, tc.cut
		screens.hitsBy = func() map[observe.NodeID]ports.Hit {
			if screens.reads < 2 {
				return tc.hits
			}
			return map[observe.NodeID]ports.Hit{1: {Hit: yes(), Rest: &rest, Held: 1e9}} // the observer answers for its newest read
		}
		got := b.run("a", "tap", "Done")
		if len(b.sent) != 0 || got.outcome.Code != 7 || !strings.Contains(got.raw, tc.says) {
			t.Errorf("%s: %d plans, outcome %+v: %s", name, len(b.sent), got.outcome, got.raw)
		}
	}
	// it comes back within the second that a transition may hide it
	b, screens := labelBox(t)
	screens.byRead = [][]observe.Node{{button(1, "Done", 100, 700)}, {button(1, "Done", 100, 560)}}
	screens.still, screens.pending, screens.elsewhere = -1, true, &[4]float64{80, 550, 40, 20}
	if b.run("a", "tap", "Done"); len(b.sent) != 1 {
		t.Fatalf("%d plans", len(b.sent))
	}
	if b.sent[0] == nil || slices.ContainsFunc(screens.seeks[1:], func(q service.SeekQuery) bool { return q.Wait != 1 }) {
		t.Errorf("looks %+v", screens.seeks)
	}
}

func TestTapLabelWithNoMatchSaysWhatIsVisible(t *testing.T) {
	b, _ := labelBox(t, []observe.Node{pt(1, "General", "UILabel", 100, 200), pt(2, "About", "UILabel", 100, 300)})
	got := b.run("a", "tap", "Nothing")
	has(t, got, `"error":"not-found","message":"no visible node labelled 'Nothing'"`)
	has(t, got, `"visible":["General","About"]`)
	if got.outcome.Code != 7 || len(b.sent) != 0 {
		t.Fatalf("outcome %+v, plans %d", got.outcome, len(b.sent))
	}
}

// A tap with an expected text does not wait for the last input to settle, so its first look can come in the middle of a slide, when the
// page that comes is not in the tree yet: it looks again while the screen moves, and once more when the screen changed after the look had
// begun. A name that comes while the screen moves is tapped where it stands still, not where it was seen first. On a screen at rest a name
// that is not there is refused at once, and on one that never rests after a second.
func TestTapLabelLooksAgainForANameWhileTheScreenMoves(t *testing.T) {
	list, page := []observe.Node{button(1, "Row 5", 100, 500)}, []observe.Node{button(2, "Back", 40, 80)}
	slides, slid := []observe.Node{button(1, "Back", 300, 80)}, false
	both := []observe.Node{button(1, "Back", 20, 80), button(3, "Back", 380, 80)}
	const moving, atRest = 10 * time.Millisecond, time.Hour
	always := func(age time.Duration) func(int) time.Duration { return func(int) time.Duration { return age } }
	restsAfter := func(n int) func(int) time.Duration {
		return func(looks int) time.Duration {
			if looks < n {
				return moving
			}
			return atRest
		}
	}
	for name, tc := range map[string]struct { //nolint:govet // read order
		argv    []string
		stillBy func(looks int) time.Duration
		pending bool
		takes   time.Duration
		reads   [][]observe.Node
		looks   [2]int // the least and the most
		says    string
	}{
		"the slide ends": {argv: []string{"tap", "Back", "--expect-visible", "Row 6"}, stillBy: restsAfter(3),
			reads: [][]observe.Node{list, list, page}, looks: [2]int{3, 3}, says: `"tap":[40,80]`},
		"it comes, and still moves": {argv: []string{"tap", "Back"}, stillBy: always(moving),
			reads: [][]observe.Node{list, slides, slides, page}, looks: [2]int{4, 4}, says: `"tap":[40,80]`},
		"the page that leaves has the name too": {argv: []string{"tap", "Back"}, stillBy: always(moving),
			reads: [][]observe.Node{slides, both, page}, looks: [2]int{3, 3}, says: `"tap":[40,80]`},
		"the page that leaves gets the name on its way out": {argv: []string{"tap", "Back"}, stillBy: always(moving),
			reads: [][]observe.Node{list, both, both, page}, looks: [2]int{4, 4}, says: `"tap":[40,80]`},
		"only the page that leaves has it": {argv: []string{"tap", "Back"}, stillBy: always(moving), reads: [][]observe.Node{list, slides, list},
			looks: [2]int{3, 3}, says: `"message":"'Back' was on the screen and was not found again when the tap was due; nothing was tapped"`},
		"a screen that never rests has it": {argv: []string{"tap", "Back"}, stillBy: always(moving),
			reads: [][]observe.Node{list, page}, looks: [2]int{2, 2}, says: `"tap":[40,80]`},
		"it changed while the look ran": {argv: []string{"tap", "Back"}, stillBy: func(looks int) time.Duration {
			if looks == 1 {
				return 200 * time.Millisecond // at rest by now, after a change in the middle of the look
			}
			return atRest
		}, takes: 700 * time.Millisecond, reads: [][]observe.Node{list, page}, looks: [2]int{2, 2}, says: `"tap":[40,80]`},
		"an animation that shows no new picture": {argv: []string{"tap", "Back"}, stillBy: always(atRest), pending: true,
			reads: [][]observe.Node{list, list, page}, looks: [2]int{3, 3}, says: `"tap":[40,80]`},
		"a screen at rest": {argv: []string{"tap", "Back"}, stillBy: always(atRest),
			reads: [][]observe.Node{list}, looks: [2]int{1, 1}, says: `"message":"no visible node labelled 'Back'","next"`},
		"at rest, and a look takes long": {argv: []string{"tap", "Back"}, stillBy: always(atRest), takes: 700 * time.Millisecond,
			reads: [][]observe.Node{list}, looks: [2]int{1, 1}, says: `"message":"no visible node labelled 'Back'","next"`},
		"it cannot be told": {argv: []string{"tap", "Back"}, stillBy: always(-1), takes: 700 * time.Millisecond,
			reads: [][]observe.Node{list}, looks: [2]int{1, 1}, says: `"message":"no visible node labelled 'Back'","next"`},
		"it moves for ever": {argv: []string{"tap", "Back"}, stillBy: always(moving),
			reads: [][]observe.Node{list}, looks: [2]int{15, 22}, says: `"message":"no visible node labelled 'Back' (the screen was still moving)","next"`},
		"the caller said how long": {argv: []string{"tap", "Back", "--wait", "0.1"}, stillBy: always(moving),
			reads: [][]observe.Node{list}, looks: [2]int{1, 1}, says: `"message":"no visible node labelled 'Back'","next"`},
	} {
		b, l := labelBox(t)
		l.byRead, l.stillBy, l.pending, l.takes = tc.reads, tc.stillBy, tc.pending, func() { b.verbs.Advance(tc.takes) }
		l.hits = map[observe.NodeID]ports.Hit{1: {Hit: yes(), Rest: &slid}, 3: {Hit: yes(), Rest: &slid}, 2: {Hit: yes(), Rest: yes(), Held: time.Second}}
		got, taps := b.run("a", tc.argv...), 0
		if strings.HasPrefix(tc.says, `"tap"`) {
			taps = 1
		}
		if len(b.sent) != taps || len(l.seeks) < tc.looks[0] || len(l.seeks) > tc.looks[1] || !strings.Contains(got.raw, tc.says) {
			t.Errorf("%s: %d taps after %d looks, want %d after %v and %s: %s", name, len(b.sent), len(l.seeks), taps, tc.looks, tc.says, got.raw)
		}
	}
}

// iOS 27's Settings has the word in the identifiers of its rows. A row is no answer to it while the page still slides in and its back button
// is to come; on a screen at rest, and on one that never rests, it is.
func TestTapLabelDoesNotTakeAnIdentifierForANameThatMayStillCome(t *testing.T) {
	row, text := button(1, "Keyboard", 200, 760), button(1, "Settings of the keyboard", 200, 760)
	row.Identifier = "com.apple.settings.general.keyboard"
	list, page := []observe.Node{row}, []observe.Node{row, button(2, "Settings", 40, 80)}
	const moving, atRest = 10 * time.Millisecond, time.Hour
	for name, tc := range map[string]struct { //nolint:govet // read order
		argv  []string
		still time.Duration
		reads [][]observe.Node
		says  string
	}{
		"it comes":                     {argv: []string{"tap", "Settings"}, still: moving, reads: [][]observe.Node{list, list, page}, says: `"tap":[40,80]`},
		"it comes, with a wait":        {argv: []string{"tap", "Settings", "--wait", "3"}, still: moving, reads: [][]observe.Node{list, page}, says: `"tap":[40,80]`},
		"at rest the row is meant":     {argv: []string{"tap", "Settings"}, still: atRest, reads: [][]observe.Node{list, page}, says: `"tap":[200,760]`},
		"it moves for ever":            {argv: []string{"tap", "Settings"}, still: moving, reads: [][]observe.Node{list}, says: `"tap":[200,760]`},
		"a part was asked for":         {argv: []string{"tap", "Settings", "--contains"}, still: moving, reads: [][]observe.Node{list}, says: `"tap":[200,760]`},
		"words a person reads":         {argv: []string{"tap", "Settings"}, still: moving, reads: [][]observe.Node{{text}}, says: `"tap":[200,760]`},
		"the whole identifier":         {argv: []string{"tap", row.Identifier}, still: moving, reads: [][]observe.Node{list}, says: `"tap":[200,760]`},
		"several parts of identifiers": {argv: []string{"tap", "general"}, still: atRest, reads: [][]observe.Node{list}, says: `"tap":[200,760]`},
	} {
		b, l := labelBox(t)
		l.byRead, l.stillBy = tc.reads, func(int) time.Duration { return tc.still }
		l.hits = map[observe.NodeID]ports.Hit{1: {Hit: yes(), Rest: yes(), Held: time.Second}, 2: {Hit: yes(), Rest: yes(), Held: time.Second}}
		if got := b.run("a", tc.argv...); len(b.sent) != 1 || !strings.Contains(got.raw, tc.says) {
			t.Errorf("%s: %d taps, want one and %s: %s", name, len(b.sent), tc.says, got.raw)
		}
	}
}

func TestTapLabelTakesTheLastControlOfSeveralAndHonoursIndex(t *testing.T) {
	b, _ := labelBox(t, []observe.Node{pt(1, "Save", "UILabel", 50, 100), button(2, "Save", 120, 200), button(3, "Save", 100, 300)})
	has(t, b.run("a", "tap", "Save"), `"tap":[100,300]`)
	b2, _ := labelBox(t, []observe.Node{pt(1, "Save", "UILabel", 50, 100), button(2, "Save", 120, 200), button(3, "Save", 100, 300)})
	has(t, b2.run("a", "tap", "Save", "--index", "0"), `"tap":[120,200]`)
}

func TestTapLabelSkipsAMatchNoTouchReachesAndSaysSo(t *testing.T) {
	b, l := labelBox(t, []observe.Node{button(1, "Next", 100, 200), button(2, "Next", 100, 300)})
	no := false
	l.hits = map[observe.NodeID]ports.Hit{1: {Hit: yes()}, 2: {Hit: &no, ByCls: "UIView"}}
	got := b.run("a", "tap", "Next")
	has(t, got, `"tap":[100,200]`)
	has(t, got, `"covered_by":[{"cls":"UIView"}],"skipped_unhittable":1,"selected_hittable":true`)
}

func TestTapLabelOnACoveredMatchTapsAndWarns(t *testing.T) {
	cover := observe.Node{ID: 9, Class: "UIView", Label: "Banner", Visible: yes(), Center: []float64{100, 200}, Frame: []float64{0, 150, 402, 100}}
	b, l := labelBox(t, []observe.Node{button(1, "Next", 100, 200), cover})
	no, by := false, int64(9)
	l.hits = map[observe.NodeID]ports.Hit{1: {Hit: &no, By: &by}}
	l.still = time.Second
	got := b.run("a", "tap", "Next", "--wait", "0.01")
	has(t, got, `"occluded_receiver":{"cls":"UIView","frame":[0,150,402,100],"label":"Banner"},"occluded_tap":"not hittable: the touch goes to UIView 'Banner'"`)
}

// Face ID's sheet lies above the whole app and needs a quarter of a second to leave after the app took its question back. A tap on the app
// waits for that; under a sheet that stays it goes out as at any covered target and says who gets it. What the sheet itself shows is tapped at once.
func TestTapLabelWaitsForASheetOfIOSToLeave(t *testing.T) {
	sheet := &observe.SystemSheet{Name: "Face ID", Service: observe.FaceIDSheet, PID: 7}
	cancel := button(5, "Cancel", 200, 500)
	cancel.Synthetic, cancel.PID = "hosted", 7
	screen := []observe.Node{button(1, "Unlock", 100, 200), button(2, "Cancel", 100, 300), cancel}
	for name, tc := range map[string]struct { //nolint:govet // read order
		label  string
		up     int // the looks that see the sheet
		looks  int
		says   string
		silent bool
	}{
		"it leaves":       {label: "Unlock", up: 1, looks: 2, says: `"tap":[100,200]`, silent: true},
		"it stays":        {label: "Unlock", up: 99, looks: 5, says: `"occluded_tap":"not hittable: the touch goes to a sheet of iOS's own 'Face ID'"`},
		"the sheet's own": {label: "Cancel", up: 99, looks: 1, says: `"tap":[200,500]`, silent: true},
		"no sheet at all": {label: "Unlock", up: 0, looks: 1, says: `"tap":[100,200]`, silent: true},
	} {
		b, l := labelBox(t, screen)
		l.hits = map[observe.NodeID]ports.Hit{1: {Hit: yes()}, 2: {Hit: yes()}}
		l.sheetBy = func(looks int) *observe.SystemSheet {
			if looks <= tc.up {
				return sheet
			}
			return nil
		}
		got := b.run("a", "tap", tc.label)
		if len(b.sent) != 1 || len(l.seeks) < tc.looks || tc.looks < 5 && len(l.seeks) != tc.looks || !strings.Contains(got.raw, tc.says) ||
			tc.silent == strings.Contains(got.raw, "occluded_tap") {
			t.Errorf("%s: %d taps after %d looks, want one after %d and %s: %s", name, len(b.sent), len(l.seeks), tc.looks, tc.says, got.raw)
		}
	}
}

func keyboardView() observe.Node {
	k := pt(20, "", "UIKeyboardLayout", 201, 700)
	k.Frame = []float64{0, 600, 402, 270}
	return k
}

func TestTapLabelScrollsAMatchOutFromUnderTheKeyboardAndFailsAfterTwo(t *testing.T) {
	covered := []observe.Node{pt(1, "Login", "UILabel", 200, 700), keyboardView()}
	b, _ := labelBox(t, covered)
	got := b.run("a", "tap", "Login")
	has(t, got, `"error":"occluded","message":"'Login' is only under the keyboard; scrolled twice and it stayed covered"`)
	if got.outcome.Code != 1 || len(b.sent) != 2 {
		t.Fatalf("outcome %+v, %d scrolls", got.outcome, len(b.sent))
	}
	// after the first scroll the match is clear
	above := []observe.Node{pt(1, "Login", "UILabel", 200, 400), keyboardView()}
	b2, _ := labelBox(t, covered, above)
	got = b2.run("b", "tap", "Login")
	has(t, got, `"tap":[200,400]`)
	if len(b2.sent) != 2 {
		t.Fatalf("%d plans: the scroll and the tap", len(b2.sent))
	}
	// a match above the keyboard is not scrolled
	b4, _ := labelBox(t, []observe.Node{pt(1, "Login", "UILabel", 200, 300), keyboardView()})
	has(t, b4.run("d", "tap", "Login"), `"tap":[200,300]`)
	if len(b4.sent) != 1 {
		t.Fatalf("%d plans", len(b4.sent))
	}
}

func TestTapLabelUnderTheStatusBarTapsBelowIt(t *testing.T) {
	bar := observe.Node{ID: 5, Class: "_UIStatusBar", Visible: yes(), Center: []float64{201, 20}, Frame: []float64{0, 0, 402, 54}}
	title := pt(1, "Top", "UILabel", 100, 40)
	title.Frame = []float64{80, 30, 40, 40}
	b, l := labelBox(t, []observe.Node{bar, title})
	l.bar = 54
	got := b.run("a", "tap", "Top")
	has(t, got, `"tap":[100,62.0]`)
	has(t, got, `"hit_moved":"y 40 is under the status bar (band 54 pt): tapped below it"`)
	hidden := pt(2, "Gone", "UILabel", 100, 30)
	hidden.Frame = []float64{80, 20, 40, 30}
	b2, l2 := labelBox(t, []observe.Node{bar, hidden})
	l2.bar = 54
	got = b2.run("b", "tap", "Gone")
	has(t, got, `"error":"occluded","message":"'Gone' lies under the status bar, where a tap goes to the system"`)
	has(t, got, `"next":"frostline swipe 201 437 201 551","hint":"it drags the content down, clear of the status bar; then repeat the call"`)
}

func TestTapLabelWaitsForTheScreenToSettleAndTapsTheNodeWhereItWentToRest(t *testing.T) {
	// the first read has the sheet sliding in: on the settled screen the same button is 40 points higher
	b, l := labelBox(t)
	l.byRead = [][]observe.Node{{button(1, "Done", 100, 600)}, {button(1, "Done", 100, 560)}}
	l.still = -1 // the display's age cannot be told: the wait for the target's tiles runs
	got := b.run("a", "tap", "Done")
	has(t, got, `"tap":[100,560]`)
	has(t, got, `"settle":{"stable":true,"waited_ms":`)
	// a display that has been still for the quiet window is not waited for, but an animation that is pending is
	b3, l3 := labelBox(t)
	l3.byRead = l.byRead
	l3.still, l3.pending = time.Second, true
	has(t, b3.run("c", "tap", "Done"), `"tap":[100,560]`)
}

func TestTapLabelCountsTheTimeTheDisplayWasAlreadyStillTowardsItsQuiet(t *testing.T) {
	// The display has drawn nothing for a while, but QuartzCore still says an animation runs (one that no longer draws): the
	// watch of the target's tiles takes that time as quiet already passed and looks only for its three fresh frames. The test's
	// clock moves a millisecond on every read, so each wait is a band.
	waited := func(still time.Duration, moving int) int64 {
		t.Helper()
		b, l := labelBox(t, []observe.Node{button(1, "Done", 100, 600)})
		l.still, l.pending, l.moving = still, true, moving
		got := b.run("a", "tap", "Done")
		has(t, got, `"tap":[100,600]`)
		settle, ok := got.reply["settle"].(map[string]any)
		if !ok || settle["stable"] != true {
			t.Fatalf("no stable settle in %s", got.raw)
		}
		ms, _ := settle["waited_ms"].(float64)
		return int64(ms)
	}
	for _, c := range []struct {
		why      string
		still    time.Duration
		moving   int
		min, max int64
	}{
		{"still for a second: only the fresh look", time.Second, 0, 50, 70},
		// the quiet is the settle's (134 ms): still for 100 ms reaches it 34 ms later, inside the fresh look
		{"still for 100 ms: the quiet is reached within the fresh look", 100 * time.Millisecond, 0, 50, 70},
		{"an age the display cannot tell counts for nothing", -1, 0, 134, 165},
		// the target changes on the samples at 50, 100 and 150 ms (back to the still frame): a whole quiet window after that
		{"a move in the watch restarts the quiet", time.Second, 3, 284, 315},
	} {
		if got := waited(c.still, c.moving); got < c.min || got > c.max {
			t.Errorf("%s: waited %d ms, want %d..%d", c.why, got, c.min, c.max)
		}
	}
}

// The last tap's button still fades beside the target: every frame changes the target's tiles (they are wider than the button)
// but not the target's own cells. Three frames that leave those cells alone make the target still; the tap does not wait for the
// whole quiet window, nor for the rest of the screen.
func TestTapLabelTapsATargetThatStaysStillWhileTheRestOfTheScreenDraws(t *testing.T) {
	b, l := labelBox(t, []observe.Node{button(1, "Reset cart", 100, 600)})
	l.still, l.pending, l.elsewhere, l.drawing = -1, true, &[4]float64{80, 590, 40, 20}, &[4]float64{0, 300, 402, 60}
	got := b.run("a", "tap", "Reset cart")
	has(t, got, `"tap":[100,600]`)
	settle, ok := got.reply["settle"].(map[string]any)
	if !ok || settle["stable"] != true {
		t.Fatalf("no stable settle in %s", got.raw)
	}
	if ms, _ := settle["waited_ms"].(float64); ms < 50 || ms > 70 {
		t.Fatalf("waited %v ms, want the fresh look only (50..70)", ms)
	}
	// a target whose own cells change in every frame is not still: the wait runs out
	b2, l2 := labelBox(t, []observe.Node{button(1, "Reset cart", 100, 600)})
	l2.still, l2.pending, l2.elsewhere = -1, true, &[4]float64{300, 200, 20, 20}
	got = b2.run("a", "tap", "Reset cart")
	if settle, _ := got.reply["settle"].(map[string]any); settle["stable"] != false {
		t.Fatalf("a target that moves in every frame counted as still: %s", got.raw)
	}
	// the whole screen draws but the target's cells: a transition, where they may hold by chance (a blank part of a screen
	// sliding in where the tree already puts the target), so the target's tiles must be quiet, and here they never are
	b3, l3 := labelBox(t, []observe.Node{button(1, "Reset cart", 100, 600)})
	l3.still, l3.pending, l3.elsewhere = -1, true, &[4]float64{80, 590, 40, 20}
	got = b3.run("a", "tap", "Reset cart")
	if settle, _ := got.reply["settle"].(map[string]any); settle["stable"] != false {
		t.Fatalf("a target whose cells held through a transition counted as still: %s", got.raw)
	}
}

// While the display draws, a tap by label reads the tiles before it looks for the label. A target whose cells hold from that read on
// stood still while the look read the tree: the tap takes the look's view of it and reads the tree no second time. The read is a drawn
// frame, so it is made only where the last tap needed pixels: here the app never says whether its nodes are at rest.
func TestTapLabelTrustsItsLookWhenTheTargetHeldFromBeforeIt(t *testing.T) {
	b, l := labelBox(t, []observe.Node{button(1, "Reset cart", 100, 600)})
	l.still, l.elsewhere, l.drawing = 10*time.Millisecond, &[4]float64{80, 590, 40, 20}, &[4]float64{0, 300, 402, 60}
	b.keep = true
	has(t, b.run("first", "tap", "Reset cart"), `"tap":[100,600]`)
	l.seeks = nil
	got := b.run("a", "tap", "Reset cart")
	has(t, got, `"tap":[100,600]`)
	if settle, _ := got.reply["settle"].(map[string]any); settle["stable"] != true {
		t.Fatalf("no stable settle in %s", got.raw)
	}
	if len(l.seeks) != 1 {
		t.Fatalf("looked %d times, want once: the target held from before the look", len(l.seeks))
	}
	// the target's cells changed after the read before the look: the look may show it where it was, so the tap looks again
	b2, l2 := labelBox(t, []observe.Node{button(1, "Reset cart", 100, 600)})
	l2.still, l2.elsewhere, l2.drawing = 10*time.Millisecond, &[4]float64{80, 590, 40, 20}, &[4]float64{0, 300, 402, 60}
	b2.keep = true
	has(t, b2.run("first", "tap", "Reset cart"), `"tap":[100,600]`)
	l2.seeks, l2.stillFrom = nil, l2.tileReads+2
	got = b2.run("a", "tap", "Reset cart")
	has(t, got, `"tap":[100,600]`)
	if len(l2.seeks) != 2 {
		t.Fatalf("looked %d times, want twice: the target moved after the read before the look", len(l2.seeks))
	}
}

// drawingBox is a screen that keeps drawing beside a tab bar whose app says hit of its buttons, at rest for holds by hit test.
func drawingBox(t *testing.T, hit ports.Hit, holds ...time.Duration) (*box, *labelScreens) {
	t.Helper()
	b, l := labelBox(t, []observe.Node{button(1, "Feed", 100, 600), button(2, "Inbox", 200, 600)})
	l.still, l.elsewhere, l.drawing = time.Second, &[4]float64{80, 590, 40, 20}, &[4]float64{0, 300, 402, 60}
	l.pending, l.hits, l.holds = true, map[observe.NodeID]ports.Hit{1: hit, 2: hit}, holds
	return b, l
}

// While the screen draws, the app is asked whether the target stands still. Its yes needs no pixels: the display renders nothing for
// the tap. Everything it cannot vouch for is watched in pixels, as before.
func TestTapLabelAsksTheAppWhetherItsTargetIsAtRest(t *testing.T) {
	no := func() *bool { v := false; return &v }
	waited := func(got *answer) float64 {
		settle, _ := got.reply["settle"].(map[string]any)
		if settle["stable"] != true {
			t.Fatalf("no stable settle in %s", got.raw)
		}
		ms, _ := settle["waited_ms"].(float64)
		return ms
	}

	// at rest since long before: no wait and no pixels
	b, l := drawingBox(t, ports.Hit{Hit: yes(), Rest: yes()}, time.Second)
	got := b.run("a", "tap", "Feed")
	has(t, got, `"tap":[100,600]`)
	if ms := waited(got); ms > 5 || l.tileReads != 0 || len(l.seeks) != 1 || l.hitReads != 1 {
		t.Fatalf("waited %v ms, read the pixels %d times, looked %d times, asked %d times: want no wait, no pixels, one look, one question",
			ms, l.tileReads, len(l.seeks), l.hitReads)
	}

	// the display has just changed: a device whose app answers for its views draws no frame before the look either
	b, l = drawingBox(t, ports.Hit{Hit: yes(), Rest: yes()}, time.Second)
	b.keep, l.still = true, 10*time.Millisecond
	for _, call := range []string{"a", "b"} {
		has(t, b.run(call, "tap", map[string]string{"a": "Feed", "b": "Inbox"}[call]), `"tap":[`)
	}
	if l.tileReads != 0 {
		t.Fatalf("read the pixels %d times on a device whose app answers", l.tileReads)
	}

	// at rest for 10 ms only: asked again when three frames have passed, still without pixels
	b, l = drawingBox(t, ports.Hit{Hit: yes(), Rest: yes()}, 10*time.Millisecond, 51*time.Millisecond)
	if ms := waited(b.run("a", "tap", "Feed")); ms < 40 || ms > 50 || l.tileReads != 0 || l.hitReads != 2 {
		t.Fatalf("waited %v ms, read the pixels %d times, asked %d times: want the 40 ms that are left, no pixels, one more question",
			ms, l.tileReads, l.hitReads)
	}

	for _, c := range []struct {
		why   string
		holds []time.Duration
		hit   ports.Hit
	}{
		{"the app cannot tell", nil, ports.Hit{Hit: yes()}},
		{"a touch does not reach it", []time.Duration{time.Second}, ports.Hit{Hit: no(), Rest: yes()}},
	} {
		b, l = drawingBox(t, c.hit, c.holds...)
		has(t, b.run("a", "tap", "Feed"), `"tap":[100,600]`)
		if l.tileReads == 0 {
			t.Errorf("%s: the tap did not watch the pixels", c.why)
		}
	}
}

// A target the app says is moving is looked at again until it rests, and tapped where it came to rest. The pixels are not read.
func TestTapLabelFollowsATargetTheAppSaysIsMoving(t *testing.T) {
	moving, rest := false, true
	b, l := labelBox(t)
	l.byRead = [][]observe.Node{{button(1, "Done", 100, 700)}, {button(1, "Done", 100, 640)}, {button(1, "Done", 100, 560)}}
	l.still, l.pending, l.elsewhere = -1, true, &[4]float64{80, 550, 40, 20}
	screens := l
	l.hitsBy = func() map[observe.NodeID]ports.Hit {
		if screens.reads < 3 {
			return map[observe.NodeID]ports.Hit{1: {Hit: yes(), Rest: &moving}}
		}
		return map[observe.NodeID]ports.Hit{1: {Hit: yes(), Rest: &rest, Held: time.Second}}
	}
	got := b.run("a", "tap", "Done")
	has(t, got, `"tap":[100,560]`)
	if settle, _ := got.reply["settle"].(map[string]any); settle["stable"] != true || l.tileReads != 0 {
		t.Fatalf("read the pixels %d times, settle %v", l.tileReads, settle)
	}

	// one that never rests is waited for once, 1.5 s in all, and the reply says the target was moving
	b, l = labelBox(t, []observe.Node{button(1, "Done", 100, 700)})
	l.still, l.pending, l.elsewhere = -1, true, &[4]float64{300, 200, 20, 20}
	l.hits = map[observe.NodeID]ports.Hit{1: {Hit: yes(), Rest: &moving}}
	got = b.run("a", "tap", "Done")
	settle, _ := got.reply["settle"].(map[string]any)
	if ms, _ := settle["waited_ms"].(float64); settle["stable"] != false || ms < 1500 || ms > 1700 {
		t.Fatalf("settle %v, want not stable after about 1500 ms", settle)
	}
}

// UIKit takes no touch while an alert comes, though its buttons stand still: the tap waits for the app's word that it does. An app that
// takes none for good holds a tap no longer than a target that never rests, and the reply says why the tap may not have counted.
func TestTapLabelWaitsWhileTheAppTakesNoTouches(t *testing.T) {
	dropped, rest := false, true
	off := ports.Hit{Hit: yes(), Rest: &dropped, Off: true}
	b, l := labelBox(t, []observe.Node{button(1, "Cancel", 100, 500)})
	l.still, l.pending, l.elsewhere = -1, true, &[4]float64{300, 200, 20, 20}
	asked := 0
	l.hitsBy = func() map[observe.NodeID]ports.Hit {
		if asked++; asked < 5 {
			return map[observe.NodeID]ports.Hit{1: off}
		}
		return map[observe.NodeID]ports.Hit{1: {Hit: yes(), Rest: &rest, Held: time.Second}}
	}
	got := b.run("a", "tap", "Cancel")
	has(t, got, `"tap":[100,500]`)
	if asked < 5 || l.tileReads != 0 || strings.Contains(got.raw, "touches_off") {
		t.Fatalf("asked %d times, read the pixels %d times: want the tap after the app's word, no pixels, no note: %s", asked, l.tileReads, got.raw)
	}

	never := func(argv ...string) *answer {
		b, l = labelBox(t, []observe.Node{button(1, "Cancel", 100, 500)})
		l.still, l.pending, l.elsewhere = -1, true, &[4]float64{300, 200, 20, 20}
		l.hits = map[observe.NodeID]ports.Hit{1: off}
		return b.run("a", argv...)
	}
	got = never("tap", "Cancel")
	has(t, got, `"tap":[100,500]`)
	has(t, got, `"touches_off":"the app took no touches there for 1.5 s`)
	settle, _ := got.reply["settle"].(map[string]any)
	if ms, _ := settle["waited_ms"].(float64); ms < 1500 || ms > 1700 {
		t.Fatalf("settle %v, want about 1500 ms", settle)
	}
	never("tap", "Cancel", "--expect-visible", "Results") // a failed expectation gives the reason too
	if done := b.judge.done; len(done) != 1 || !strings.HasPrefix(done[0].TouchesOff, "the app took no touches there") {
		t.Fatalf("the check was not told that the app took no touches: %+v", done)
	}
}

// What the app said of one target is not told of another: the label can turn up on the system's alert, which the app is not asked about.
func TestTapLabelTellsNothingOfATargetTheAppWasNotAskedAbout(t *testing.T) {
	dropped := false
	b, l := labelBox(t)
	hosted := button(2, "Allow", 100, 500)
	hosted.Synthetic = "system-alert"
	l.byRead = [][]observe.Node{{button(1, "Allow", 100, 500)}, {hosted}}
	l.still, l.pending, l.elsewhere = -1, true, &[4]float64{300, 200, 20, 20}
	l.hits = map[observe.NodeID]ports.Hit{1: {Hit: yes(), Rest: &dropped, Off: true}}
	got := b.run("a", "tap", "Allow")
	has(t, got, `"tap":[100,500]`)
	if got.reply["touches_off"] != nil {
		t.Fatalf("the word about one target is told of another: %s", got.raw)
	}
}

// A second tap where the last one went watches the pixels whatever the app says: what the first tap started may not have begun, and
// the control still stands there at rest.
func TestTapLabelWatchesThePixelsWhereTheLastTapWent(t *testing.T) {
	b, l := labelBox(t, []observe.Node{button(1, "Next", 100, 600), button(2, "Inbox", 200, 600)})
	l.still, l.elsewhere, l.drawing, l.pending = time.Second, &[4]float64{80, 590, 40, 20}, &[4]float64{0, 300, 402, 60}, true
	atRest := ports.Hit{Hit: yes(), Rest: yes()}
	l.hits, l.holds = map[observe.NodeID]ports.Hit{1: atRest, 2: atRest}, []time.Duration{time.Second}
	reads := func(call, label string) uint32 {
		before := l.tileReads
		has(t, b.run(call, "tap", label), `"tap":[`)
		return l.tileReads - before
	}
	if n := reads("a", "Next"); n != 0 {
		t.Fatalf("the first tap read the pixels %d times", n)
	}
	if n := reads("b", "Next"); n == 0 {
		t.Fatal("the second tap on the same control did not watch the pixels")
	}
	if n := reads("c", "Inbox"); n != 0 {
		t.Fatalf("a tap on another control read the pixels %d times", n)
	}
}

// The app may say that everything the last tap started is done. Then its word on rest is taken where that tap went, too, and nothing
// is watched. It must speak of the finger this core sent: place and time are compared, and every doubt ends at the pixels.
func TestTapLabelTakesTheAppsWordThatTheLastPressIsOver(t *testing.T) {
	press := func(change func(*ports.Press)) *ports.Press {
		p := &ports.Press{Clear: true, X: 100, Y: 600, Down: 200 * time.Millisecond}
		if change != nil {
			change(p)
		}
		return p
	}
	for name, c := range map[string]struct {
		press   *ports.Press
		between time.Duration
		scale   model.TimeScale
		watched bool
	}{
		"over":                              {press: press(nil), between: 200 * time.Millisecond},
		"a device whose clock runs slower":  {press: press(nil), between: 200 * time.Millisecond, scale: 2, watched: true},
		"an app without a ledger":           {between: 200 * time.Millisecond, watched: true},
		"something was started":             {press: press(func(p *ports.Press) { p.Clear, p.Why, p.Coming = false, "later", "timer" }), between: 200 * time.Millisecond, watched: true},
		"another place":                     {press: press(func(p *ports.Press) { p.X += 2 }), between: 200 * time.Millisecond, watched: true},
		"the finger before it, still":       {press: press(func(p *ports.Press) { p.Down = 330 * time.Millisecond }), between: 200 * time.Millisecond, watched: true},
		"a little late to be sent":          {press: press(func(p *ports.Press) { p.Down = 170 * time.Millisecond }), between: 200 * time.Millisecond},
		"a clock that was set in between":   {press: press(nil), between: time.Hour, watched: true},
		"a clock that was set back between": {press: press(nil), between: -time.Hour, watched: true},
	} {
		t.Run(name, func(t *testing.T) {
			b, l := labelBox(t, []observe.Node{button(1, "Next", 100, 600)})
			l.still, l.elsewhere, l.drawing, l.pending = time.Second, &[4]float64{80, 590, 40, 20}, &[4]float64{0, 300, 402, 60}, true
			l.hits, l.holds = map[observe.NodeID]ports.Hit{1: {Hit: yes(), Rest: yes(), Press: c.press}}, []time.Duration{time.Second}
			b.scale = max(1, c.scale)
			if first := b.run("a", "tap", "Next"); !strings.Contains(first.raw, `"tap":[`) || strings.Contains(first.raw, "last_tap_pending") {
				t.Fatalf("no tap went here before: %s", first.raw)
			}
			if last := string(b.records.kept[len(b.records.kept)-1]); !strings.Contains(last, `"sent_ms": `) {
				t.Fatalf("the record does not say when the tap was sent: %s", last)
			}
			// each call's clock starts at the same instant: the record is written as if the first tap had gone out earlier
			sent := `"sent_ms": ` + strconv.FormatInt(time.Unix(1_000_000, 0).Add(-c.between).UnixMilli(), 10)
			b.records.kept = append(b.records.kept, regexp.MustCompile(`"sent_ms": \d+`).ReplaceAll(b.records.LastAction(t.Context()), []byte(sent)))
			before := l.tileReads
			second := b.run("b", "tap", "Next")
			has(t, second, `"tap":[`)
			if coming := c.press != nil && c.press.Coming != ""; strings.Contains(second.raw, `"last_tap_pending":"timer"`) != coming {
				t.Fatalf("what is still coming (%v) and the reply disagree: %s", coming, second.raw)
			}
			if watched := l.tileReads != before; watched != c.watched {
				t.Fatalf("watched the pixels: %v, want %v", watched, c.watched)
			}
		})
	}
}

// What the last tap started can come while the second one watches the pixels: a page that slides in reaches the target last. So
// where that tap went the app is asked again before the finger goes down, and the screen is looked at until the page has come.
func TestTapLabelLooksAgainWhenAPageComesWhereTheLastTapWent(t *testing.T) {
	no, page := false, &ports.Press{Page: true}
	for name, c := range map[string]struct { //nolint:govet // read order
		// before is what the app says until the watch has ended, then says, until the third look, and from there on after.
		before, says, after ports.Hit
		// gone: the page that has come by the third look has no such button.
		gone  bool
		reply string
		taps  int
	}{
		"a page comes, and the button is gone":       {says: ports.Hit{Hit: yes(), Rest: yes(), Press: page}, gone: true, reply: `"error":"not-found"`},
		"a page came and went, and the button stays": {says: ports.Hit{Hit: yes(), Rest: yes(), Press: page}, reply: `"tap":[`, taps: 1},
		"the button moves, and comes to rest":        {says: ports.Hit{Hit: yes(), Rest: &no}, reply: `"tap":[`, taps: 1},
		"something passes over it":                   {says: ports.Hit{Hit: &no}, reply: `"tap":[`, taps: 1},
		"something comes over it and stays": {says: ports.Hit{Hit: &no, ByCls: "Sheet"}, after: ports.Hit{Hit: &no, ByCls: "Sheet"},
			reply: `"error":"occluded","message":"'Next' came under Sheet while the tap waited for the screen; nothing was tapped"`},
		"something lay over it all the time": {before: ports.Hit{Hit: &no}, says: ports.Hit{Hit: &no}, after: ports.Hit{Hit: &no}, reply: `"occluded_tap":`, taps: 1},
	} {
		t.Run(name, func(t *testing.T) {
			b, l := labelBox(t)
			b.keep = true
			here := []observe.Node{button(1, "Next", 100, 600)}
			l.byRead = [][]observe.Node{here}
			l.still, l.elsewhere, l.drawing, l.pending = time.Second, &[4]float64{80, 590, 40, 20}, &[4]float64{0, 300, 402, 60}, true
			atRest := ports.Hit{Hit: yes(), Rest: yes()}
			l.hits, l.holds = map[observe.NodeID]ports.Hit{1: atRest}, []time.Duration{time.Second}
			// the second tap watches the pixels, so the third begins its watch before its look, and that look stands at the end
			has(t, b.run("a", "tap", "Next"), `"tap":[`)
			has(t, b.run("a2", "tap", "Next"), `"tap":[`)
			l.still = 10 * time.Millisecond
			asked, looked, taps := l.hitReads, l.reads, b.injected
			later := here
			if c.gone {
				later = []observe.Node{button(1, "Delete", 100, 600)}
			}
			l.byRead = append(slices.Repeat([][]observe.Node{here}, looked+2), later)
			if c.before.Hit == nil {
				c.before = atRest
			}
			if c.after.Hit == nil {
				c.after = atRest
			}
			l.hitsBy = func() map[observe.NodeID]ports.Hit {
				switch {
				case l.reads >= looked+3:
					return map[observe.NodeID]ports.Hit{1: c.after}
				case l.hitReads-asked <= 2:
					return map[observe.NodeID]ports.Hit{1: c.before}
				}
				return map[observe.NodeID]ports.Hit{1: c.says}
			}
			got := b.run("b", "tap", "Next")
			if has(t, got, c.reply); b.injected != taps+c.taps {
				t.Fatalf("%d taps after %d looks: %s", b.injected-taps, l.reads-looked, got.raw)
			}
			if c.before.Hit == &no && l.reads-looked > 8 {
				t.Fatalf("%d looks: what lay over the button before the tap is no news", l.reads-looked)
			}
		})
	}
}

// Reading the screen before an input takes 20 to 30 ms, and a page can begin to come in just then. So the app is asked after it, when
// nothing but the finger is left to do.
func TestTapLabelAsksForAComingPageWhenAllElseIsReady(t *testing.T) {
	b, l := labelBox(t, []observe.Node{button(1, "Next", 100, 600)})
	b.keep = true
	l.still, l.elsewhere, l.drawing, l.pending = time.Second, &[4]float64{80, 590, 40, 20}, &[4]float64{0, 300, 402, 60}, true
	l.hits, l.holds = map[observe.NodeID]ports.Hit{1: {Hit: yes(), Rest: yes()}}, []time.Duration{time.Second}
	has(t, b.run("a", "tap", "Next"), `"tap":[`)
	comes, looks := false, 0
	b.baseline = func() { comes = true }
	l.hitsBy = func() map[observe.NodeID]ports.Hit {
		hit := l.hits[1]
		if comes { // it is over after three looks
			looks++
			hit.Press = &ports.Press{Page: looks < 3}
		}
		return map[observe.NodeID]ports.Hit{1: hit}
	}
	if has(t, b.run("b", "tap", "Next"), `"tap":[`); b.injected != 2 || looks < 3 {
		t.Fatalf("%d taps, and the app was asked %d times after the page began to come", b.injected, looks)
	}
}

// The last tap can have opened something that is still being shown, and the app takes no touches while it comes. A second tap at the
// same place waits for the app too, and says so when the app takes none to the end.
func TestTapLabelWhereTheLastTapWentWaitsWhileTheAppTakesNoTouches(t *testing.T) {
	no := false
	for name, ends := range map[string]bool{"until it takes them again": true, "to the end of the wait": false} {
		t.Run(name, func(t *testing.T) {
			b, l := labelBox(t, []observe.Node{button(1, "Next", 100, 600)})
			b.keep = true
			l.still, l.elsewhere, l.drawing, l.pending = time.Second, &[4]float64{80, 590, 40, 20}, &[4]float64{0, 300, 402, 60}, true
			l.hits, l.holds = map[observe.NodeID]ports.Hit{1: {Hit: yes(), Rest: yes()}}, []time.Duration{time.Second}
			has(t, b.run("a", "tap", "Next"), `"tap":[`)
			asked := 0
			l.hitsBy = func() map[observe.NodeID]ports.Hit {
				if asked++; ends && asked > 6 {
					return l.hits
				}
				return map[observe.NodeID]ports.Hit{1: {Hit: yes(), Rest: &no, Off: true}}
			}
			got := b.run("b", "tap", "Next")
			has(t, got, `"tap":[`)
			if said := got.reply["touches_off"] != nil; said == ends || b.injected != 2 || asked < 6 {
				t.Fatalf("%d taps, asked %d times, said that no touches were taken: %v: %s", b.injected, asked, said, got.raw)
			}
		})
	}
}

func TestTapLabelRefusesWhileAFrameStepTakeHoldsTheClock(t *testing.T) {
	b, _ := labelBox(t, []observe.Node{pt(1, "General", "UILabel", 100, 200)})
	b.held = &inputverbs.HeldClock{ID: "take-1", State: "paused", Step: json.RawMessage("3")}
	got := b.run("a", "tap", "General")
	has(t, got, `tap LABEL reads the screen, and a frame-step take holds the device clock`)
	has(t, got, `"hint":"or tap X Y, which reads no screen"`)
	if got.outcome.Code != 2 || len(b.sent) != 0 {
		t.Fatalf("outcome %+v", got.outcome)
	}
}

func TestTapLabelHidesASecureFieldsLabelAndKeepsItsOptionsForTheFinder(t *testing.T) {
	secure := pt(1, "Password", "UITextField", 100, 200)
	secure.Secure, secure.Field = true, true
	b, l := labelBox(t, []observe.Node{secure})
	got := b.run("a", "tap", "Password", "--contains", "--wait", "3", "--scroll", "4")
	has(t, got, `"ok":true,"label":null,"cls":"UITextField"`)
	if len(l.seeks) == 0 {
		t.Fatal("the finder was not asked")
	}
	q := l.seeks[0]
	if q.Label != "Password" || !q.Contains || q.Drawn || q.Wait != 3 || q.ScrollDir != "down" {
		t.Fatalf("query %+v", q)
	}
}

func TestAnOptionOnlyThePythonTapHadIsRefusedBeforeTheDeviceWithALabel(t *testing.T) {
	b, _ := labelBox(t, []observe.Node{pt(1, "General", "UILabel", 100, 200)})
	got := b.run("a", "tap", "General", "--only", "buttons")
	if got.outcome.Code != 2 || b.opened != 0 || !strings.Contains(got.raw, "is not available") {
		t.Fatalf("opened %d, %s", b.opened, got.raw)
	}
}

// anyRequest is a device that answers every request it is given with a receipt for it, as the real one does.
type anyRequest struct {
	*still
	injected *int
}

func (d *anyRequest) Inject(_ context.Context, plan *model.InputPlan, id model.RequestID, _ model.Budget) (model.ActionReceipt, error) {
	*d.injected++
	receipt := domaintest.Receipt()
	receipt.RequestID, receipt.InjectorPlan, receipt.At = id, 7, d.clock.Now()
	receipt.Session, receipt.AppEpoch = plan.Session, plan.AppEpoch
	return model.DeliveredReceipt{Receipt: receipt.Receipt}, nil
}

func (labelScreens) Scene(context.Context) ports.SceneHold { return ports.SceneShown }

func TestTapLabelSaysThatAPartOfTheAppWasNotRead(t *testing.T) {
	b, screen := labelBox(t, []observe.Node{pt(1, "9:41", "UILabel", 60, 20)})
	screen.cut = &observe.TreeCut{Slow: true}
	got := b.run("a", "tap", "Save")
	has(t, got, `"error":"not-found","message":"no visible node labelled 'Save', but part of the app was not read: it answered too slowly"`)
	has(t, got, `"truncated":true`)
	has(t, got, `"next":"frostline wait Save --timeout 40"`)
	if got.outcome.Code != 7 || len(b.sent) != 0 {
		t.Fatalf("outcome %+v, plans %d", got.outcome, len(b.sent))
	}
}

// MEASURED 12-23: a tap that found nothing printed its JSON object into a terminal, where every other command prints words.
func TestATapThatFindsNothingSpeaksToAPersonAtATerminal(t *testing.T) {
	b, _ := labelBox(t, []observe.Node{pt(1, "General", "UILabel", 100, 200)})
	b.human = true
	got := b.run("a", "tap", "Sign in now")
	want := "✗ No visible node labelled 'Sign in now'.\n  Next:  frostline look\n"
	if !strings.HasPrefix(got.raw+"\n", want) || strings.Contains(got.raw, "{") || got.outcome.Code != 7 {
		t.Fatalf("exit %d:\n%s\nwant\n%s", got.outcome.Code, got.raw, want)
	}
}

func TestTapLabelNeverPressesAControlWhoseNameOnlyContainsTheLabel(t *testing.T) {
	b, _ := labelBox(t, []observe.Node{button(1, "SyncPlay", 361, 84), pt(2, "Home", "UILabel", 200, 84)})
	got := b.run("a", "tap", "Play")
	has(t, got, `"error":"not-found","message":"no visible node labelled 'Play'"`)
	if len(b.sent) != 0 {
		t.Fatalf("tapped %v", b.steps(0))
	}
	b2, _ := labelBox(t, []observe.Node{button(1, "SyncPlay", 361, 84), button(2, "Play button", 63, 148)})
	has(t, b2.run("a", "tap", "Play"), `"tap":[63,148]`)
}

// appTree is the app's own tree of a look, by its signature.
type appTree byte

func (a appTree) LocatorNodes() []locator.Node { return nil }
func (a appTree) Named() []locator.Named       { return []locator.Named{{Name: "Feed", Class: "UIButton"}} }
func (a appTree) Signature() [32]byte          { return [32]byte{byte(a)} }

// The screen before the input is the one the target was picked from: the tree is read once more only after the input, and the effect
// compares the two.
func TestTapLabelComparesItsEffectWithTheScreenItPickedFrom(t *testing.T) {
	b, l := labelBox(t, []observe.Node{button(1, "Feed", 100, 600)})
	l.app = appTree(1)
	got := b.run("a", "tap", "Feed", "--settle")
	has(t, got, `"tap":[100,600]`)
	if b.screenReads != 1 {
		t.Fatalf("read the tree %d times, want once: after the input", b.screenReads)
	}
	if effect, _ := got.reply["effect"].(map[string]any); effect["tree_changed"] != true {
		t.Fatalf("the tree after the input is another than the look's: effect %v", effect)
	}
}

// A look that is old by the time of the tap is not what the effect compares with: what the app changed by itself since then would be
// told as the tap's effect. The tree is read again before the input.
func TestTapLabelReadsTheScreenAgainWhenItsLookIsOld(t *testing.T) {
	b, l := labelBox(t, []observe.Node{button(1, "Feed", 100, 600)})
	b.scale = 10 // the wait for three frames of rest is 500 ms of the host's clock
	l.app, l.still, l.pending = appTree(1), -1, true
	l.hits, l.holds = map[observe.NodeID]ports.Hit{1: {Hit: yes(), Rest: yes()}}, []time.Duration{0, time.Second}
	has(t, b.run("a", "tap", "Feed", "--settle"), `"tap":[100,600]`)
	if len(l.seeks) != 1 || b.screenReads != 2 {
		t.Fatalf("looked %d times and read the tree %d times, want one look, and a read before the input and after it", len(l.seeks), b.screenReads)
	}
}

// The last of several matches is known only when the whole screen was read.
func TestAnIndexFromTheEndNeedsTheWholeScreen(t *testing.T) {
	for _, tc := range []struct { //nolint:govet // read order
		index string
		cut   *observe.TreeCut
		sent  int
	}{{"-1", nil, 1}, {"-1", &observe.TreeCut{Unfinished: true}, 0}, {"0", &observe.TreeCut{Unfinished: true}, 1}} {
		b, screens := labelBox(t, []observe.Node{button(2, "Save", 120, 200), button(3, "Save", 100, 300)})
		screens.cut = tc.cut
		got := b.run("a", "tap", "Save", "--index", tc.index)
		if len(b.sent) != tc.sent {
			t.Errorf("--index %s, cut %v: %d plans, %s", tc.index, tc.cut != nil, len(b.sent), got.raw)
		}
		if tc.sent == 0 && (got.outcome.Code != 7 || !strings.Contains(got.raw, "cannot say which 'Save' is number 1 from the end: part of the app was not read") ||
			!strings.Contains(got.raw, "nothing was tapped")) {
			t.Errorf("%+v %s", got.outcome, got.raw)
		}
	}
}

package observeverbs

import (
	"encoding/json"
	"strings"
	"testing"

	"frostline/domain/observe"
	"frostline/ports"
)

// One test for each way a still wait did not settle, from the team box's call records and their reproductions on a lab (W2-observe
// r18): a caret, small motion in several places, content that loads or moves, a loading shimmer, a wait that could never succeed and
// one whose time ran out just after the screen stopped.

// painted is a rectangle [x y w h] in points that shows value in one sample.
type painted struct {
	rect  [4]int
	value uint32
}

// paintFrames makes n samples of a 402 by 874 screen, hashed as the frame reader hashes it: a tile or a cell below the status rows holds
// what is painted over it. at paints sample i; samples come 15 a second.
func paintFrames(n int, at func(i int) []painted) (tileFrames, cellFrames [][]uint32) {
	grid := observe.Grid{Width: 402, Height: 874, StartRow: observe.StatusRows}
	overlaps := func(r [4]int, x0, y0, x1, y1 int) bool {
		return r[0] < x1 && r[0]+r[2] > x0 && r[1] < y1 && r[1]+r[3] > y0
	}
	for i := range n {
		tiles := make([]uint32, observe.TileColumns*observe.TileRows)
		cells := make([]uint32, observe.CellColumns*observe.CellRows)
		for _, p := range at(i) {
			for tile := range grid.TilesIn(rectOf64(p.rect)) {
				tiles[tile] = tiles[tile]*31 + p.value + 1
			}
			for cell := range cells {
				cx, cy := cell%observe.CellColumns, cell/observe.CellColumns
				if overlaps(p.rect, cx*16, 100+cy*16, (cx+1)*16, 100+(cy+1)*16) {
					cells[cell] = cells[cell]*31 + p.value + 1
				}
			}
		}
		tileFrames, cellFrames = append(tileFrames, tiles), append(cellFrames, cells)
	}
	return tileFrames, cellFrames
}

type place struct {
	Kind    string   `json:"kind"`
	Labels  []string `json:"labels"`
	Rect    [4]int   `json:"rect"`
	Changes int      `json:"changes"`
}

func (a *answer) places(t *testing.T) []place {
	t.Helper()
	var out []place
	if raw, ok := a.body["changing"]; ok {
		if err := json.Unmarshal(raw, &out); err != nil {
			t.Fatalf("changing: %v in %s", err, a.stdout)
		}
	}
	return out
}

func waiting(samples int, at func(i int) []painted, screen ...observe.Node) *fakeObserver {
	tileFrames, cellFrames := paintFrames(samples, at)
	return &fakeObserver{frames: tileFrames, cells: cellFrames, screens: []ports.Screen{screenOf(screen...)}}
}

// fiveSpinners are 30 pt spinners far apart: they cover well under 1 % of the screen, 12 of its 72 tiles, and the box around them
// is most of it.
func fiveSpinners() [][4]int {
	return [][4]int{{20, 170, 30, 30}, {340, 260, 30, 30}, {180, 410, 30, 30}, {30, 580, 30, 30}, {330, 710, 30, 30}}
}

func spinning(i int) []painted {
	spinners := fiveSpinners()
	out := make([]painted, 0, len(spinners))
	for _, r := range spinners {
		out = append(out, painted{r, uint32(i)}) //nolint:gosec // small index; a turning spinner never repeats a frame on the CPU renderer
	}
	return out
}

func TestWaitStableSettlesOnSmallMotionInSeveralPlaces(t *testing.T) {
	t.Parallel()
	o := waiting(300, spinning, on(1, "Loading item", 100, 185), on(2, "Static row", 100, 330))
	got := serve(t, o, "wait-stable", `{"ms":1000,"timeout":15}`)
	if !got.flag("ok") || !got.flag("still") {
		t.Fatalf("five small spinners and a still screen: %s", got.stdout)
	}
	places := got.places(t)
	if len(places) != 5 {
		t.Fatalf("each spinner is one place: %s", got.stdout)
	}
	for _, p := range places {
		if p.Kind != "small" || p.Changes < 10 {
			t.Errorf("place %+v", p)
		}
	}
	if string(got.body["still_region"]) == "[]" || !strings.Contains(got.str("note"), "check still_region") {
		t.Errorf("the still part is named: %s", got.stdout)
	}
	var labels []string
	_ = json.Unmarshal(got.body["moving_labels"], &labels)
	if strings.Join(labels, ",") != "" && strings.Contains(strings.Join(labels, ","), "Static row") {
		t.Errorf("a label between the spinners is not moving: %v %s", labels, got.stdout)
	}
}

func TestWaitStableKeepsEveryPixelWithWholeAndAnExplicitShare(t *testing.T) {
	t.Parallel()
	for _, args := range []string{`{"ms":1000,"timeout":4,"whole":true}`, `{"ms":1000,"timeout":4,"allow_moving":0}`} {
		if got := serve(t, waiting(300, spinning), "wait-stable", args); got.str("error") != "timeout" || len(got.places(t)) == 0 {
			t.Errorf("%s: %s", args, got.stdout)
		}
	}
}

func TestWaitStableSettlesOnABlinkingCaret(t *testing.T) {
	t.Parallel()
	caret := func(i int) []painted { return []painted{{[4]int{50, 496, 2, 22}, uint32(i / 7 % 2)}} } //nolint:gosec // small index
	got := serve(t, waiting(300, caret, on(1, "Search", 52, 507)), "wait-stable", `{"ms":1000,"timeout":15}`)
	if !got.flag("ok") || !got.flag("still") {
		t.Fatalf("a caret: %s", got.stdout)
	}
	if places := got.places(t); len(places) != 1 || places[0].Kind != "small" || places[0].Rect[2] > 32 || places[0].Rect[3] > 48 {
		t.Errorf("the caret is one small place with tight bounds: %s", got.stdout)
	}
}

// Content that loads one small piece after another is not small repeating motion: the wait ends only once the pieces stop (the
// spinners beside it keep turning).
func TestWaitStableDoesNotSettleWhileSmallPiecesKeepAppearing(t *testing.T) {
	t.Parallel()
	loading := func(i int) []painted {
		var out []painted
		for piece := range min(i/5+1, 24) { // a new piece every third of a second for 8 s
			value := uint32(1)
			if i < piece*5+3 {
				value = uint32(i) //nolint:gosec // small index
			}
			// top and bottom in turn, so that the box around them is most of the screen
			// a place of its own each, top and bottom in turn
			out = append(out, painted{[4]int{66 + 90*(piece%3), 200 + 440*(piece%2) + 40*(piece/6), 20, 12}, value})
		}
		return append(out, spinning(i)...) // 12 tiles already: past the loop rule's share
	}
	got := serve(t, waiting(400, loading), "wait-stable", `{"ms":1000,"timeout":20}`)
	if !got.flag("ok") {
		t.Fatalf("answer %s", got.stdout)
	}
	if waited := got.number("waited_ms"); waited < 8000 {
		t.Errorf("settled at %g ms, while pieces were still appearing: %s", waited, got.stdout)
	}
}

// Something that moves across a still screen is motion, however small.
func TestWaitStableDoesNotCallSomethingCrossingTheScreenStill(t *testing.T) {
	t.Parallel()
	crossing := func(i int) []painted {
		return append(spinning(i), painted{[4]int{(i * 6) % 370, 480 + (i/62)*40, 30, 30}, 1})
	}
	got := serve(t, waiting(300, crossing), "wait-stable", `{"ms":1000,"timeout":8}`)
	if got.str("error") != "timeout" {
		t.Fatalf("answer %s", got.stdout)
	}
}

// A loading shimmer over a feed: it really never holds still, and the timeout says where it is and that it never paused.
func TestWaitStableTimeoutNamesAShimmeringFeed(t *testing.T) {
	t.Parallel()
	shimmer := func(i int) []painted {
		var out []painted
		for row := range 8 {
			out = append(out, painted{[4]int{14, 164 + 84*row, 374, 70}, uint32(i)}) //nolint:gosec // small index
		}
		return out
	}
	got := serve(t, waiting(300, shimmer, on(1, "Feed", 40, 135), on(2, "Placeholder", 200, 200)), "wait-stable", `{"ms":1000,"timeout":6}`)
	if got.str("error") != "timeout" || got.str("why") != "stability-timeout" {
		t.Fatalf("answer %s", got.stdout)
	}
	places := got.places(t)
	if len(places) != 1 || places[0].Kind != "screen" || places[0].Rect[1] > 164 || strings.Join(places[0].Labels, ",") != "Placeholder" {
		t.Errorf("one screen-sized place with the labels inside it: %s", got.stdout)
	}
	if got.number("longest_pause_ms") > 100 || got.number("still_for_ms") > 100 {
		t.Errorf("it never paused: %s", got.stdout)
	}
	if !strings.Contains(got.str("message"), "changing: screen ") || strings.Contains(got.str("next"), "--ignore") ||
		!strings.Contains(got.str("next"), "wait-for LABEL") {
		t.Errorf("message %q, next %q", got.str("message"), got.str("next"))
	}
}

func TestWaitStableTimeoutOffersToLeaveOutWhatKeepsMoving(t *testing.T) {
	t.Parallel()
	// two places that keep changing for the whole wait but move too much to be called small
	players := func(i int) []painted {
		return []painted{{[4]int{0, 164, 190, 130}, uint32(i)}, {[4]int{220, 560, 180, 140}, uint32(i)}} //nolint:gosec // small index
	}
	got := serve(t, waiting(300, players), "wait-stable", `{"ms":1000,"timeout":4,"allow_moving":5}`)
	if got.str("error") != "timeout" || len(got.places(t)) != 2 || strings.Count(got.str("next"), "--ignore ") != 2 {
		t.Fatalf("answer %s", got.stdout)
	}
}

func TestWaitStableRefusesAWaitThatCanNeverSucceed(t *testing.T) {
	t.Parallel()
	o := waiting(10, func(int) []painted { return nil })
	got := serve(t, o, "wait-stable", `{"ms":9000,"timeout":4}`)
	if got.str("error") != "usage" || got.code != 2 || !strings.Contains(got.str("message"), "can never succeed") ||
		!strings.Contains(got.str("next"), "--or-after 4") {
		t.Fatalf("answer %s (exit %d)", got.stdout, got.code)
	}
	if o.frame != 0 {
		t.Errorf("it waited: %d frames read", o.frame)
	}
	// with --or-after the wait ends by itself: it may ask for any hold
	if got = serve(t, waiting(300, spinning), "wait-stable", `{"ms":9000,"timeout":4,"or_after":2}`); !got.flag("ok") {
		t.Errorf("--or-after: %s", got.stdout)
	}
}

// A screen that stopped too late for the hold: the answer says how long it had been still and asks for a longer wait.
func TestWaitStableTimeoutAfterTheScreenStoppedSaysSo(t *testing.T) {
	t.Parallel()
	late := func(i int) []painted {
		value := uint32(min(i, 22)) //nolint:gosec // small index
		return []painted{{[4]int{0, 100, 402, 774}, value}}
	}
	got := serve(t, waiting(300, late), "wait-stable", `{"ms":2000,"timeout":3}`)
	if got.str("error") != "timeout" || !strings.Contains(got.str("message"), "it had been still for only") ||
		!strings.Contains(got.str("next"), "wait-stable 2000 --timeout 6") {
		t.Fatalf("answer %s", got.stdout)
	}
	if still := got.number("still_for_ms"); still < 1300 || still > 1700 {
		t.Errorf("still_for_ms %g: %s", still, got.stdout)
	}
}

func (a *answer) number(key string) float64 {
	var out float64
	_ = json.Unmarshal(a.body[key], &out)
	return out
}

// Eight spinners are more places than an answer lists: the still area still leaves out every one of them, and the count says so.
func TestWaitStableStillRegionLeavesOutEveryMovingPlace(t *testing.T) {
	t.Parallel()
	places := append(fiveSpinners(), [4]int{200, 180, 20, 20}, [4]int{100, 500, 20, 20}, [4]int{250, 640, 20, 20})
	eight := func(i int) []painted {
		out := make([]painted, 0, len(places))
		for _, r := range places {
			out = append(out, painted{r, uint32(i)}) //nolint:gosec // small index
		}
		return out
	}
	got := serve(t, waiting(300, eight), "wait-stable", `{"ms":1000,"timeout":15}`)
	if !got.flag("ok") || !got.flag("still") || len(got.places(t)) != 6 {
		t.Fatalf("answer %s", got.stdout)
	}
	var still [][4]int
	_ = json.Unmarshal(got.body["still_region"], &still)
	for _, r := range places {
		for _, s := range still {
			if r[0] < s[0]+s[2] && s[0] < r[0]+r[2] && r[1] < s[1]+s[3] && s[1] < r[1]+r[3] {
				t.Errorf("still_region %v holds the spinner at %v: %s", s, r, got.stdout)
			}
		}
	}
	got = serve(t, waiting(300, eight), "wait-stable", `{"ms":1000,"timeout":4,"allow_moving":0}`)
	if !strings.Contains(got.str("message"), "5 more") || strings.Contains(got.str("next"), "--ignore") {
		t.Errorf("message %q, next %q", got.str("message"), got.str("next"))
	}
}

// With --or-after shorter than the hold, a screen that is not moving answers that it was not still long enough, not that it animates.
func TestWaitStableOrAfterOnAScreenThatStoppedSaysSo(t *testing.T) {
	t.Parallel()
	got := serve(t, waiting(100, func(int) []painted { return nil }), "wait-stable", `{"ms":3000,"timeout":15,"or_after":1}`)
	if !got.flag("ok") || got.flag("still") || !strings.HasPrefix(got.str("note"), "not yet still for 3000 ms after 1 s") ||
		!strings.Contains(got.str("note"), "nothing had moved") || got.number("still_for_ms") < 900 {
		t.Fatalf("answer %s", got.stdout)
	}
}

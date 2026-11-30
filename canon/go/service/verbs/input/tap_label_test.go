package inputverbs_test

import (
	"context"
	"encoding/json"
	"strings"
	"testing"
	"time"

	"frostline/domain/domaintest"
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
	ports.Observer
	observeverbs.Verbs // find's words for no match and for several
	sent               func() int
	hits               map[observe.NodeID]ports.Hit
	seeks              []service.SeekQuery
	screens            [][]observe.Node
	// byRead, when set, is the screen by how often the app was looked at, not by the inputs sent.
	byRead [][]observe.Node
	reads  int
	// still is how long ago the display last changed; negative: it cannot be told, and the wait for the target's tiles runs.
	still time.Duration
	// bar is the status bar's height in points.
	bar     float64
	pending bool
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
	return ports.Screen{Nodes: l.nodes(), Orientation: model.Portrait, Geometry: model.Geometry{Width: 402, Height: 874, Orientation: model.Portrait}}
}

func (l *labelScreens) Read(context.Context, bool) (ports.Screen, error) { return l.screen(), nil }

func (l *labelScreens) Hits(_ context.Context, ids []observe.NodeID) (map[observe.NodeID]ports.Hit, error) {
	out := map[observe.NodeID]ports.Hit{}
	for _, id := range ids {
		if h, said := l.hits[id]; said {
			out[id] = h
		}
	}
	return out, nil
}

func (l *labelScreens) LastChangeAge(context.Context) (time.Duration, bool) {
	return l.still, l.still >= 0
}
func (l *labelScreens) AnimationPending(context.Context) bool   { return l.pending }
func (l *labelScreens) Activity(context.Context) (uint64, bool) { return 0, false }
func (l *labelScreens) AwaitPresent(context.Context, uint64, time.Duration) error {
	return nil
}

// Tiles is a display that never moves.
func (l *labelScreens) Tiles(context.Context, bool) (observe.Hashes, observe.Grid, error) {
	return observe.Hashes{Tiles: make([]uint32, observe.TileColumns*observe.TileRows)}, observe.Grid{Width: 402, Height: 874, StartRow: 54}, nil
}

func (l *labelScreens) Frame(context.Context) (ports.Pixels, error) {
	return ports.Pixels{RGBA: make([]byte, 402*874*4), Width: 402, Height: 874}, nil
}

func (l *labelScreens) Seek(_ context.Context, _ *service.Request, _ ports.Observer, q service.SeekQuery) (service.Found, *service.SeekFailure) {
	l.seeks = append(l.seeks, q)
	screen := l.screen()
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
	got := b.run("a", "tap-label", "General")
	has(t, got, `"ok":true,"label":"General","cls":"UILabel","tap":[100,200],"frame":[80,190,40,20],"candidates":1,"plan":7,"injector":"done"`)
	has(t, got, `"settle":{"stable":null,"waited_ms":0}`)
	has(t, got, `"time":{"base":"app","durations":{"settle_timeout":{"given":"5.0","app_ms":5000,"wall_ms":5000},"wait":{"given":"0","app_ms":0,"wall_ms":0}},"scale":1}`)
	if got.outcome.Code != 0 || len(b.sent) != 1 || strings.Join(b.steps(0), " ") != "1:0 3:0" || b.sent[0][4] != 80 {
		t.Fatalf("outcome %+v, plans %d %v", got.outcome, len(b.sent), b.steps(0))
	}
	if len(b.records.kept) != 1 || !strings.Contains(string(b.records.kept[0]), `"target": [100.0, 200.0], "kind": "tap-label"`) {
		t.Fatalf("last action %s", b.records.kept)
	}
	// the same request id again is a repeat: the stored receipt answers
	has(t, b.run("a", "tap-label", "General"), `"plan":7,"injector":"done"`)
}

func TestTapLabelWithNoMatchSaysWhatIsVisible(t *testing.T) {
	b, _ := labelBox(t, []observe.Node{pt(1, "General", "UILabel", 100, 200), pt(2, "About", "UILabel", 100, 300)})
	got := b.run("a", "tap-label", "Nothing")
	has(t, got, `"error":"not-found","message":"no visible node labelled 'Nothing'"`)
	has(t, got, `"visible":["General","About"]`)
	if got.outcome.Code != 7 || len(b.sent) != 0 {
		t.Fatalf("outcome %+v, plans %d", got.outcome, len(b.sent))
	}
}

func TestTapLabelTakesTheLastControlOfSeveralAndHonoursIndex(t *testing.T) {
	b, _ := labelBox(t, []observe.Node{pt(1, "Save", "UILabel", 50, 100), button(2, "Save", 120, 200), button(3, "Save", 100, 300)})
	has(t, b.run("a", "tap-label", "Save"), `"tap":[100,300]`)
	b2, _ := labelBox(t, []observe.Node{pt(1, "Save", "UILabel", 50, 100), button(2, "Save", 120, 200), button(3, "Save", 100, 300)})
	has(t, b2.run("a", "tap-label", "Save", "--index", "0"), `"tap":[120,200]`)
	b3, _ := labelBox(t, []observe.Node{button(2, "Save", 100, 200), button(3, "Save", 100, 300)})
	got := b3.run("a", "tap-label", "Save", "--unique")
	has(t, got, `"error":"ambiguous"`)
	if got.outcome.Code != 13 || len(b3.sent) != 0 {
		t.Fatalf("outcome %+v", got.outcome)
	}
}

func TestTapLabelSkipsAMatchNoTouchReachesAndSaysSo(t *testing.T) {
	b, l := labelBox(t, []observe.Node{button(1, "Next", 100, 200), button(2, "Next", 100, 300)})
	no := false
	l.hits = map[observe.NodeID]ports.Hit{1: {Hit: yes()}, 2: {Hit: &no, ByCls: "UIView"}}
	got := b.run("a", "tap-label", "Next")
	has(t, got, `"tap":[100,200]`)
	has(t, got, `"covered_by":[{"cls":"UIView"}],"skipped_unhittable":1,"selected_hittable":true`)
}

func TestTapLabelOnACoveredMatchTapsAndWarnsUnlessItIsStrict(t *testing.T) {
	cover := observe.Node{ID: 9, Class: "UIView", Label: "Banner", Visible: yes(), Center: []float64{100, 200}, Frame: []float64{0, 150, 402, 100}}
	b, l := labelBox(t, []observe.Node{button(1, "Next", 100, 200), cover})
	no, by := false, int64(9)
	l.hits = map[observe.NodeID]ports.Hit{1: {Hit: &no, By: &by}}
	l.still = time.Second
	got := b.run("a", "tap-label", "Next", "--wait", "0.01")
	has(t, got, `"occluded_receiver":{"cls":"UIView","frame":[0,150,402,100],"label":"Banner"},"occluded_tap":"not hittable: the touch goes to UIView 'Banner'"`)
	b2, l2 := labelBox(t, []observe.Node{button(1, "Next", 100, 200), cover})
	l2.hits = l.hits
	strict := b2.run("a", "tap-label", "Next", "--strict-hit", "--wait", "0.01")
	has(t, strict, `"error":"occluded","message":"'Next' is covered by UIView 'Banner'"`)
	if len(b2.sent) != 0 {
		t.Fatal("a covered tap was sent")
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
	got := b.run("a", "tap-label", "Login")
	has(t, got, `"error":"occluded","message":"'Login' is only under the keyboard; scrolled twice and it stayed covered"`)
	if got.outcome.Code != 1 || len(b.sent) != 2 {
		t.Fatalf("outcome %+v, %d scrolls", got.outcome, len(b.sent))
	}
	// after the first scroll the match is clear
	above := []observe.Node{pt(1, "Login", "UILabel", 200, 400), keyboardView()}
	b2, _ := labelBox(t, covered, above)
	got = b2.run("b", "tap-label", "Login")
	has(t, got, `"tap":[200,400]`)
	if len(b2.sent) != 2 {
		t.Fatalf("%d plans: the scroll and the tap", len(b2.sent))
	}
	// --allow-occluded taps it where it is
	b3, _ := labelBox(t, covered)
	has(t, b3.run("c", "tap-label", "Login", "--allow-occluded"), `"tap":[200,700]`)
	// a match above the keyboard is not scrolled
	b4, _ := labelBox(t, []observe.Node{pt(1, "Login", "UILabel", 200, 300), keyboardView()})
	has(t, b4.run("d", "tap-label", "Login"), `"tap":[200,300]`)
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
	got := b.run("a", "tap-label", "Top")
	has(t, got, `"tap":[100,62.0]`)
	has(t, got, `"hit_moved":"y 40 is under the status bar (band 54 pt): tapped below it"`)
	hidden := pt(2, "Gone", "UILabel", 100, 30)
	hidden.Frame = []float64{80, 20, 40, 30}
	b2, l2 := labelBox(t, []observe.Node{bar, hidden})
	l2.bar = 54
	got = b2.run("b", "tap-label", "Gone")
	has(t, got, `"error":"occluded","message":"'Gone' lies under the status bar, where a tap goes to the system"`)
}

func TestTapLabelWaitsForTheScreenToSettleAndTapsTheNodeWhereItWentToRest(t *testing.T) {
	// the first read has the sheet sliding in: on the settled screen the same button is 40 points higher
	b, l := labelBox(t)
	l.byRead = [][]observe.Node{{button(1, "Done", 100, 600)}, {button(1, "Done", 100, 560)}}
	l.still = -1 // the display's age cannot be told: the wait for the target's tiles runs
	got := b.run("a", "tap-label", "Done")
	has(t, got, `"tap":[100,560]`)
	has(t, got, `"settle":{"stable":true,"waited_ms":`)
	// --no-settle taps the first read
	b2, l2 := labelBox(t)
	l2.byRead = l.byRead
	l2.still = -1
	has(t, b2.run("b", "tap-label", "Done", "--no-settle"), `"tap":[100,600],"frame":[80,590,40,20],"candidates":1,"plan":7,"injector":"done","settle":{"stable":null,"waited_ms":0}`)
	// a display that has been still for a quarter second is not waited for, but an animation that is pending is
	b3, l3 := labelBox(t)
	l3.byRead = l.byRead
	l3.still, l3.pending = time.Second, true
	has(t, b3.run("c", "tap-label", "Done"), `"tap":[100,560]`)
}

func TestTapLabelRefusesWhileAFrameStepTakeHoldsTheClock(t *testing.T) {
	b, _ := labelBox(t, []observe.Node{pt(1, "General", "UILabel", 100, 200)})
	b.held = &inputverbs.HeldClock{ID: "take-1", State: "paused", Step: json.RawMessage("3")}
	got := b.run("a", "tap-label", "General")
	has(t, got, `tap-label reads the screen, and a frame-step take holds the device clock: use tap X Y`)
	if got.outcome.Code != 2 || len(b.sent) != 0 {
		t.Fatalf("outcome %+v", got.outcome)
	}
}

func TestTapLabelHidesASecureFieldsLabelAndKeepsItsOptionsForTheFinder(t *testing.T) {
	secure := pt(1, "Password", "UITextField", 100, 200)
	secure.Secure, secure.Field = true, true
	b, l := labelBox(t, []observe.Node{secure})
	got := b.run("a", "tap-label", "Password", "--contains", "--wait", "3", "--scroll", "4", "--scroll-dir", "up", "--drawn")
	has(t, got, `"ok":true,"label":null,"cls":"UITextField"`)
	if len(l.seeks) == 0 {
		t.Fatal("the finder was not asked")
	}
	q := l.seeks[0]
	if q.Label != "Password" || !q.Contains || !q.Drawn || q.Wait != 3 || q.ScrollDir != "up" {
		t.Fatalf("query %+v", q)
	}
}

func TestAnOptionOnlyThePythonTapLabelHadIsRefusedBeforeTheDevice(t *testing.T) {
	b, _ := labelBox(t, []observe.Node{pt(1, "General", "UILabel", 100, 200)})
	got := b.run("a", "tap-label", "General", "--only", "buttons")
	if got.outcome.Code != 2 || b.opened != 0 || !strings.Contains(got.raw, "is not available") {
		t.Fatalf("opened %d, %s", b.opened, got.raw)
	}
}

// anyRequest is a device that answers every request it is given with a receipt for it, as the real one does.
type anyRequest struct{ *still }

func (d *anyRequest) Inject(_ context.Context, plan *model.InputPlan, id model.RequestID, _ model.Budget) (model.ActionReceipt, error) {
	receipt := domaintest.Receipt()
	receipt.RequestID, receipt.InjectorPlan, receipt.At = id, 7, d.clock.Now()
	receipt.Session, receipt.AppEpoch = plan.Session, plan.AppEpoch
	return model.DeliveredReceipt{Receipt: receipt.Receipt}, nil
}

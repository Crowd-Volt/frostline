package observeverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// fakeClock is time that only the waits move: a wait or an await advances it by what it waited.
type fakeClock struct{ now time.Time }

func (c *fakeClock) Clock() Clock {
	return Clock{Now: func() time.Time { return c.now }, Wait: func(_ context.Context, d time.Duration) error {
		c.now = c.now.Add(d)
		return nil
	}}
}

// fakeObserver answers reads from a script: the screen of read n is screens[min(n, last)], and the display presents one more time
// after each read.
type fakeObserver struct {
	text     ports.TextReader // the OCR find --drawn asks when no match has ink
	clock    *fakeClock
	env      map[string]string // the caller's environment
	files    map[string][]byte
	hits     map[observe.NodeID]ports.Hit
	screens  []ports.Screen
	frames   [][]uint32
	cells    [][]uint32             // each frame's cells, when the test draws on the cell grid
	records  []observe.ActivityRead // the activity records the watch reads, one per read (the last one stays)
	pixels   []byte
	forwards []string
	// readTakes is how long a read lasts on the clock; a read that a context deadline would cut fails.
	readTakes time.Duration
	age       time.Duration // how long ago the display changed
	recordAt  int
	reads     int
	frame     int
	count     uint64
	scale     int64
}

func (o *fakeObserver) Owner() model.Owner             { return "" }
func (o *fakeObserver) Geometry() model.Geometry       { return model.Geometry{Width: 402, Height: 874} }
func (o *fakeObserver) TimeScale() int64               { return max(o.scale, 1) }
func (o *fakeObserver) Check(context.Context) error    { return nil }
func (o *fakeObserver) AppExited(context.Context) bool { return false }
func (o *fakeObserver) Read(ctx context.Context, _ bool) (ports.Screen, error) {
	if deadline, bounded := ctx.Deadline(); bounded && o.readTakes != 0 && o.clock != nil && o.clock.now.Add(o.readTakes).After(deadline) {
		o.clock.now = deadline                                            // the read is cut when the deadline comes
		return ports.Screen{}, &ports.ReadError{Kind: ports.ReadTimedOut} // as the adapter classifies a cut read
	}
	if o.readTakes != 0 && o.clock != nil {
		o.clock.now = o.clock.now.Add(o.readTakes)
	}
	screen := o.screens[min(o.reads, len(o.screens)-1)]
	o.reads++
	o.count++
	screen.Geometry = o.Geometry()
	return screen, nil
}
func (o *fakeObserver) Hits(context.Context, []observe.NodeID) (map[observe.NodeID]ports.Hit, error) {
	return o.hits, nil
}
func (o *fakeObserver) Activity(context.Context) (uint64, bool) { return o.count, true }
func (o *fakeObserver) ActivityRecord(context.Context) (observe.ActivityRead, bool) {
	if len(o.records) == 0 {
		return observe.ActivityRead{}, false
	}
	record := o.records[min(o.recordAt, len(o.records)-1)]
	o.recordAt++
	return record, true
}
func (o *fakeObserver) AnimationPending(context.Context) bool               { return false }
func (o *fakeObserver) LastChangeAge(context.Context) (time.Duration, bool) { return o.age, o.age != 0 }
func (o *fakeObserver) ForwardsDown(context.Context) []string               { return o.forwards }
func (o *fakeObserver) AwaitPresent(_ context.Context, _ uint64, wait time.Duration) error {
	o.clock.now = o.clock.now.Add(wait)
	return nil
}
func (o *fakeObserver) Tiles(_ context.Context, _ bool) (observe.Hashes, observe.Grid, error) {
	frame := observe.Hashes{Tiles: o.frames[min(o.frame, len(o.frames)-1)]}
	if o.cells != nil {
		frame.Cells = o.cells[min(o.frame, len(o.cells)-1)]
	}
	o.frame++
	return frame, observe.Grid{Width: 402, Height: 874, StartRow: observe.StatusRows}, nil
}
func (o *fakeObserver) Frame(context.Context) (ports.Pixels, error) {
	if o.pixels != nil {
		return ports.Pixels{RGBA: o.pixels, Width: 402, Height: 874}, nil
	}
	return ports.Pixels{RGBA: make([]byte, 402*874*4), Width: 402, Height: 874}, nil
}
func (o *fakeObserver) PNG(context.Context) ([]byte, error) { return []byte("png"), nil }
func (o *fakeObserver) RunFile(name string) ([]byte, error) {
	if body, ok := o.files[name]; ok {
		return body, nil
	}
	return nil, errMissing
}
func (o *fakeObserver) KeepEvidence(name string, _ []byte) (string, error) {
	return "/run/expect/" + name, nil
}

var errMissing = &missing{}

type missing struct{}

func (*missing) Error() string { return "no such file" }

func on(id int32, label string, x, y float64) observe.Node {
	visible := true
	return observe.Node{ID: observe.NodeID(id), Label: label, Class: "UILabel", Visible: &visible, Center: []float64{x, y},
		Frame: []float64{x - 20, y - 10, 40, 20}}
}

func screenOf(nodes ...observe.Node) ports.Screen { return ports.Screen{Nodes: nodes} }

func tiles(fill uint32) []uint32 {
	out := make([]uint32, observe.TileColumns*observe.TileRows)
	for i := range out {
		out[i] = fill
	}
	return out
}

type answer struct {
	body   map[string]json.RawMessage
	stdout string
	code   int
}

func (a *answer) str(key string) string {
	var s string
	_ = json.Unmarshal(a.body[key], &s)
	return s
}

func (a *answer) flag(key string) bool {
	var b bool
	_ = json.Unmarshal(a.body[key], &b)
	return b
}

func (a *answer) list(key string) []string {
	out := []string{}
	_ = json.Unmarshal(a.body[key], &out)
	return out
}

// run serves one verb with JSON arguments against the fake and parses the answer the CLI would print.
func serve(t *testing.T, o *fakeObserver, verb, args string) answer {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	decoded, err := service.SchemaDecoder(&cat, verb)([]byte(args))
	if err != nil {
		t.Fatalf("decode %s %s: %v", verb, args, err)
	}
	if o.clock == nil {
		o.clock = &fakeClock{now: time.Unix(1000, 0)}
	}
	var out, errs bytes.Buffer
	call := &service.Request{Verb: wire.VerbName(verb), Args: decoded, Stdout: &out, Stderr: &errs, Reply: wire.ReplyText, Output: wire.OutputJSON,
		Commit: func() error { return nil }, Env: o.env}
	verbs := &Verbs{Open: func(context.Context, model.DeviceID) (ports.Observer, error) { return o, nil }, Text: o.text, Clock: o.clock.Clock()}
	outcome, _ := verbs.handler(verb)(t.Context(), call)
	got := answer{stdout: out.String(), code: outcome.Code}
	if err = json.Unmarshal(bytes.TrimSpace(out.Bytes()), &got.body); err != nil {
		t.Fatalf("%s %s answered %q (stderr %q): %v", verb, args, out.String(), errs.String(), err)
	}
	return got
}

func TestWaitForAnswersWithTheNodeOfAnAppearingLabel(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{screens: []ports.Screen{screenOf(on(1, "Loading", 200, 300)), screenOf(on(1, "Loading", 200, 300), on(2, "Done", 201, 437.5))}}
	got := serve(t, o, "wait-for", `{"label":"Done","timeout":5}`)
	if !got.flag("ok") || got.code != 0 {
		t.Fatalf("answer %s", got.stdout)
	}
	var node struct {
		Label string    `json:"label"`
		C     []float64 `json:"c"`
		I     int       `json:"i"`
	}
	_ = json.Unmarshal(got.body["node"], &node)
	if node.Label != "Done" || node.I != 2 || len(node.C) != 2 || node.C[1] != 437.5 {
		t.Errorf("node %+v", node)
	}
	if !strings.Contains(got.stdout, `"c":[201.0,437.5]`) {
		t.Errorf("centres are not printed as Python prints floats: %s", got.stdout)
	}
	if string(got.body["polls"]) != "2" || !strings.Contains(string(got.body["time"]), `"timeout":{"app_ms":5000.0,"wall_ms":5000.0,"given":"5.0"}`) {
		t.Errorf("polls %s time %s", got.body["polls"], got.body["time"])
	}
}

func TestWaitForTimesOutNamingCloseLabelsAndTheRetry(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{screens: []ports.Screen{screenOf(on(1, "General", 200, 300), on(2, "Privacy", 200, 340))}}
	got := serve(t, o, "wait-for", `{"label":"Genera","timeout":"wall:4s"}`)
	if got.flag("ok") || got.str("error") != "timeout" || got.code != 5 {
		t.Fatalf("answer %s (exit %d)", got.stdout, got.code)
	}
	if near := got.list("near_matches"); len(near) != 1 || near[0] != "General" || !strings.Contains(got.str("next"), "--contains") {
		t.Errorf("near %v next %q", near, got.str("next"))
	}
	if !strings.Contains(got.str("message"), "no visible node labelled 'Genera' after 4.0 s") || !strings.Contains(got.str("message"), "Did you mean 'General'?") {
		t.Errorf("message %q", got.str("message"))
	}
}

func TestWaitForGoneNotesALabelNeverSeen(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{screens: []ports.Screen{screenOf(on(1, "General", 200, 300))}}
	got := serve(t, o, "wait-for", `{"label":"Loading","gone":true,"timeout":3}`)
	if !got.flag("ok") || !got.flag("gone") || got.flag("seen") || !strings.Contains(got.str("note"), "never seen") {
		t.Fatalf("answer %s", got.stdout)
	}
}

func TestWaitForStopsForAnErrorAlertInsteadOfWaiting(t *testing.T) {
	t.Parallel()
	alert := on(5, "Something went wrong", 201, 400)
	alert.Class, alert.Parent = "_UIAlertControllerView", -1
	button := on(6, "OK", 201, 450)
	button.Class, button.Button, button.Parent = "_UIAlertControllerActionView", true, 5
	o := &fakeObserver{screens: []ports.Screen{screenOf(on(1, "General", 200, 300)), screenOf(on(1, "General", 200, 300), alert, button)}}
	got := serve(t, o, "wait-for", `{"label":"Done","timeout":180}`)
	if got.str("error") != "expectation" || got.code != 16 || !got.flag("stopped_early") {
		t.Fatalf("answer %s (exit %d)", got.stdout, got.code)
	}
	if !strings.Contains(got.str("message"), "an alert is on screen") || !strings.Contains(got.str("message"), "Something went wrong") {
		t.Errorf("message %q", got.str("message"))
	}
	if !strings.Contains(got.str("next"), `tap-label "OK"`) {
		t.Errorf("next %q", got.str("next"))
	}
	if waited := o.clock.now.Sub(time.Unix(1000, 0)); waited > 5*time.Second {
		t.Errorf("the wait lasted %v", waited)
	}
}

func TestWaitForFailIfStopsOnTheLabelItNames(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{screens: []ports.Screen{screenOf(on(1, "Loading", 200, 300)), screenOf(on(1, "Loading", 200, 300), on(2, "Payment declined", 200, 400))}}
	got := serve(t, o, "wait-for", `{"label":"Receipt","timeout":30,"fail_if":["declined"]}`)
	if got.str("error") != "expectation" || got.str("failed_on") != "Payment declined" || got.str("fail_if") != "declined" {
		t.Fatalf("answer %s", got.stdout)
	}
}

func TestWaitForNewIgnoresWhatWasThereBeforeTheAction(t *testing.T) {
	t.Parallel()
	salt := "s"
	before := map[string]int{observe.EvidenceKey("General", "UILabel", "", salt): 1}
	record, _ := json.Marshal(map[string]any{"before": before, "salt": salt, "kind": "tap"})
	o := &fakeObserver{files: map[string][]byte{lastActionRecord: record}, screens: []ports.Screen{screenOf(on(1, "General", 200, 300))}}
	got := serve(t, o, "wait-for", `{"label":"General","new":true,"timeout":2}`)
	if got.str("error") != "timeout" || !strings.Contains(got.str("message"), "no new visible node labelled 'General'") || got.str("new_since") != "tap" {
		t.Fatalf("answer %s", got.stdout)
	}
	o = &fakeObserver{files: map[string][]byte{lastActionRecord: record}, screens: []ports.Screen{screenOf(on(1, "General", 200, 300), on(2, "General", 200, 340))}}
	if got = serve(t, o, "wait-for", `{"label":"General","new":true,"timeout":2}`); !got.flag("ok") || got.str("new_since") != "tap" {
		t.Fatalf("a second General is new, and the answer names the input it is new since: %s", got.stdout)
	}
	o = &fakeObserver{screens: []ports.Screen{screenOf(on(1, "General", 200, 300))}}
	if got = serve(t, o, "wait-for", `{"label":"General","new":true,"timeout":2}`); got.str("error") != "expectation" {
		t.Fatalf("no record: %s", got.stdout)
	}
}

func TestWaitForRefusesFlagsThatCannotBeCombined(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{screens: []ports.Screen{screenOf(on(1, "General", 200, 300))}}
	for _, args := range []string{`{"label":"x","new":true,"gone":true}`, `{"label":"x","appear_within":"2s"}`, `{"label":"x","new":true,"include_typed":true}`} {
		if got := serve(t, o, "wait-for", args); got.str("error") != "usage" || got.code != 2 {
			t.Errorf("%s answered %s", args, got.stdout)
		}
	}
}

func TestFindListsMatchesInInterfacePointsAndNamesWhatIsHidden(t *testing.T) {
	t.Parallel()
	covered := false
	o := &fakeObserver{screens: []ports.Screen{screenOf(on(1, "Continue", 200, 300), on(2, "Continue to checkout", 200, 500))},
		hits: map[observe.NodeID]ports.Hit{2: {Hit: &covered, ByCls: "UIKeyboardView"}}}
	got := serve(t, o, "find", `{"label":"Continue","contains":true}`)
	var matches []map[string]any
	_ = json.Unmarshal(got.body["matches"], &matches)
	if len(matches) != 2 || matches[0]["label"] != "Continue" || matches[1]["hit"] != false || matches[1]["hit_by_cls"] != "UIKeyboardView" {
		t.Fatalf("answer %s", got.stdout)
	}
	if _, has := matches[0]["hit"]; has {
		t.Errorf("a node the hit test reaches carries no hit field: %v", matches[0])
	}
	if got = serve(t, o, "find", `{"label":"Continue","contains":true,"unique":true}`); got.str("error") != "ambiguous" || got.code != 13 {
		t.Errorf("unique over two matches: %s", got.stdout)
	}
	if got = serve(t, o, "find", `{"label":"Nothing here"}`); got.str("error") != "not-found" || got.code != 7 || len(got.list("visible")) != 2 {
		t.Errorf("not found: %s", got.stdout)
	}
}

func TestFindRefusesToScrollWithoutASwipe(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{screens: []ports.Screen{screenOf(on(1, "General", 200, 300))}}
	for _, args := range []string{`{"label":"x","scroll":3}`} {
		if got := serve(t, o, "find", args); got.str("error") != "usage" || got.str("next") == "" {
			t.Errorf("%s answered %s", args, got.stdout)
		}
	}
}

func TestWaitStableSettlesOnAStillScreenAndReportsALoop(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{frames: [][]uint32{tiles(1)}, screens: []ports.Screen{screenOf(on(1, "General", 200, 300))}}
	got := serve(t, o, "wait-stable", `{"ms":300,"timeout":5}`)
	if !got.flag("ok") || !got.flag("still") || string(got.body["stable_ms"]) != "300" {
		t.Fatalf("a still screen: %s", got.stdout)
	}
	spinner := make([][]uint32, 400)
	for i := range spinner {
		spinner[i] = tiles(1)
		spinner[i][30] = uint32(i % 4) //nolint:gosec // small index; one tile keeps changing
	}
	o = &fakeObserver{frames: spinner, screens: []ports.Screen{screenOf(on(1, "Loading", 200, 300))}}
	got = serve(t, o, "wait-stable", `{"ms":300,"timeout":20}`)
	if !got.flag("ok") || !got.flag("still") || got.body["animating"] == nil || string(got.body["loop_ms"]) == "" {
		t.Fatalf("a spinner: %s", got.stdout)
	}
	if got = serve(t, o, "wait-stable", `{"ms":2500,"timeout":20}`); !got.flag("ok") || !got.flag("still") || string(got.body["stable_ms"]) != "2500" {
		t.Fatalf("a spinner with a longer hold reports the hold it kept: %s", got.stdout)
	}
}

func TestWaitStableTimesOutOnAScreenThatKeepsMoving(t *testing.T) {
	t.Parallel()
	moving := make([][]uint32, 400)
	for i := range moving {
		moving[i] = tiles(uint32(i)) //nolint:gosec // small index
	}
	o := &fakeObserver{frames: moving, screens: []ports.Screen{screenOf(on(1, "Map", 200, 300))}}
	got := serve(t, o, "wait-stable", `{"ms":500,"timeout":2}`)
	if got.str("error") != "timeout" || got.str("why") != "stability-timeout" || got.code != 5 || !strings.Contains(got.str("next"), "--or-after 5") {
		t.Fatalf("answer %s", got.stdout)
	}
	got = serve(t, o, "wait-stable", `{"ms":500,"timeout":2,"or_after":1}`)
	if !got.flag("ok") || got.flag("still") || !strings.Contains(got.str("note"), "still animating after 1 s") {
		t.Fatalf("--or-after: %s", got.stdout)
	}
}

func TestWaitStableRefusesARegionThatLeavesNothingToWatch(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{frames: [][]uint32{tiles(1)}, screens: []ports.Screen{screenOf()}}
	got := serve(t, o, "wait-stable", `{"ignore":[[0,100,402,774]]}`)
	if got.str("error") != "usage" || !strings.Contains(got.str("message"), "leave nothing to watch") {
		t.Fatalf("answer %s", got.stdout)
	}
}

func TestExpectNamesTheClosestLabelsAndKeepsEvidence(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{screens: []ports.Screen{screenOf(on(1, "Settings", 200, 100), on(2, "General", 200, 300))}}
	got := serve(t, o, "expect", `{"visible":["Genral"],"timeout":1,"step":"open general"}`)
	if got.str("error") != "expectation" || got.code != 16 || got.str("first_unmet") != "visible 'Genral'" {
		t.Fatalf("answer %s", got.stdout)
	}
	if !strings.Contains(got.str("message"), "step 'open general': expected visible 'Genral' within 1 s of app time") ||
		!strings.Contains(got.str("message"), "(closest on screen: 'General')") {
		t.Errorf("message %q", got.str("message"))
	}
	if got.str("image_reason") != "failed-expectation" || !strings.HasSuffix(got.str("screenshot"), "-open_general.png") ||
		!strings.HasSuffix(got.str("tree"), "-open_general.tree.json") {
		t.Errorf("evidence %s", got.stdout)
	}
	got = serve(t, o, "expect", `{"visible":["General"],"gone":["Loading"]}`)
	if !got.flag("ok") || len(got.list("met")) != 2 || got.str("step") != "step" {
		t.Fatalf("met: %s", got.stdout)
	}
	if got = serve(t, o, "expect", `{}`); got.str("error") != "usage" {
		t.Errorf("nothing asked: %s", got.stdout)
	}
	if got = serve(t, o, "expect", `{"pixel":["10,10,ff0000"]}`); got.str("error") != "usage" {
		t.Errorf("a bad pixel condition: %s", got.stdout)
	}
}

func TestExpectPixelHoldsOnTheFrame(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{screens: []ports.Screen{screenOf()}}
	got := serve(t, o, "expect", `{"pixel":["10,10=000000"],"timeout":1}`)
	if !got.flag("ok") || !strings.Contains(string(got.body["pixels"]), "the pixel is #000000") {
		t.Fatalf("answer %s", got.stdout)
	}
	if got = serve(t, o, "expect", `{"pixel":["10,10=ff3b30"],"timeout":1}`); got.str("error") != "expectation" ||
		!strings.Contains(got.str("first_unmet"), "pixel 10,10=ff3b30 (the pixel is #000000)") {
		t.Fatalf("answer %s", got.stdout)
	}
}

func damage(count uint64, box observe.Box) observe.ActivityRead {
	return observe.ActivityRead{Count: count, Box: box}
}

func TestExpectChangeIsMetByDamageInTheContent(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{screens: []ports.Screen{screenOf()}, records: []observe.ActivityRead{damage(1, observe.Box{}), damage(1, observe.Box{}),
		damage(2, observe.Box{20, 300, 200, 60})}}
	got := serve(t, o, "expect", `{"change":true,"timeout":2}`)
	if !got.flag("ok") || got.code != 0 || got.list("met")[0] != "the screen changes" {
		t.Fatalf("answer %s", got.stdout)
	}
	if _, noted := got.body["note"]; noted {
		t.Errorf("a screen that was still says nothing of motion: %s", got.stdout)
	}
}

func TestExpectChangeDoesNotCountACaretBlink(t *testing.T) {
	t.Parallel()
	caret := observe.Box{200, 400, 2, 18}
	o := &fakeObserver{screens: []ports.Screen{screenOf()}, records: []observe.ActivityRead{damage(1, observe.Box{}), damage(2, caret), damage(3, caret),
		damage(4, caret), damage(5, observe.Box{300, 10, 90, 30})}}
	got := serve(t, o, "expect", `{"change":true,"timeout":1}`)
	if got.flag("ok") || got.str("error") != "expectation" || got.code != 16 {
		t.Fatalf("a blinking caret and the clock are not a change: %s", got.stdout)
	}
	if unmet := got.list("unmet"); len(unmet) != 1 || unmet[0] != "the screen changes" {
		t.Errorf("unmet %v", unmet)
	}
}

func TestExpectChangeSaysWhenTheScreenWasAlreadyMoving(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{screens: []ports.Screen{screenOf()}, age: 20 * time.Millisecond,
		records: []observe.ActivityRead{damage(1, observe.Box{}), damage(2, observe.Box{20, 300, 200, 60})}}
	got := serve(t, o, "expect", `{"change":true,"timeout":2}`)
	if !got.flag("ok") || !strings.Contains(got.str("note"), "already changing before the action") {
		t.Fatalf("answer %s", got.stdout)
	}
}

func TestExpectFailureNamesForwardsThatAreDown(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{screens: []ports.Screen{screenOf(on(1, "Home", 200, 300))}, forwards: []string{"forward-down: metro.test"}}
	got := serve(t, o, "expect", `{"visible":["Done"],"timeout":1}`)
	if got.flag("ok") || got.code != 16 {
		t.Fatalf("answer %s", got.stdout)
	}
	if down := got.list("forward_down"); len(down) != 1 || down[0] != "forward-down: metro.test" {
		t.Errorf("forward_down %v", down)
	}
	if unmet := got.list("unmet"); len(unmet) != 2 || unmet[1] != "forward-down: metro.test" || !strings.Contains(got.str("message"), "forward-down: metro.test") {
		t.Errorf("unmet %v message %q", unmet, got.str("message"))
	}
}

// inked is a white frame with a dark block in the box x, y, w, h.
func inked(x, y, w, h int) []byte {
	raw := make([]byte, 402*874*4)
	for i := range raw {
		raw[i] = 255
	}
	for row := y; row < y+h; row++ {
		for col := x; col < x+w; col++ {
			offset := (row*402 + col) * 4
			raw[offset], raw[offset+1], raw[offset+2] = 10, 10, 10
		}
	}
	return raw
}

func TestFindDrawnMarksTheMatchesAndKeepsEveryCandidate(t *testing.T) {
	t.Parallel()
	// "Password" the caption has ink; the field of the same label is empty: both stay, each says whether it is drawn.
	caption, field := on(1, "Password", 100, 200), on(2, "Password", 100, 300)
	o := &fakeObserver{screens: []ports.Screen{screenOf(caption, field)}, pixels: inked(90, 195, 12, 6)}
	got := serve(t, o, "find", `{"label":"Password","drawn":true}`)
	if !got.flag("ok") {
		t.Fatalf("answer %s", got.stdout)
	}
	var matches []struct {
		Drawn bool `json:"drawn"`
		I     int  `json:"i"`
	}
	_ = json.Unmarshal(got.body["matches"], &matches)
	if len(matches) != 2 || !matches[0].Drawn || matches[1].Drawn || matches[0].I != 1 {
		t.Errorf("matches %+v in %s", matches, got.stdout)
	}
	plain := serve(t, o, "find", `{"label":"Password"}`)
	if strings.Contains(plain.stdout, `"drawn"`) {
		t.Errorf("without --drawn a match says nothing of ink: %s", plain.stdout)
	}
}

func TestFindDrawnFailsForALabelWithNoInk(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{screens: []ports.Screen{screenOf(on(1, "Welcome", 100, 200))}}
	got := serve(t, o, "find", `{"label":"Welcome","drawn":true}`)
	if got.flag("ok") || got.str("error") != "not-drawn" || got.code != 1 {
		t.Fatalf("answer %s (exit %d)", got.stdout, got.code)
	}
	if !strings.Contains(got.str("message"), "'Welcome' is in the ui-tree but not drawn: no ink in its frame") || !strings.Contains(got.stdout, `"ink":[0.0]`) {
		t.Errorf("answer %s", got.stdout)
	}
	if !strings.Contains(got.str("next"), "tap --text LABEL") {
		t.Errorf("next %q", got.str("next"))
	}
}

// fakeText is an OCR that reads the same lines from every frame, or fails.
type fakeText struct {
	err   error
	lines []observe.OCRLine
	asked []bool // fetch, per call
	sizes [][2]int
}

func (f *fakeText) ReadText(_ context.Context, frame ports.Pixels, fetch bool, _ io.Writer) ([]observe.OCRLine, error) {
	f.asked = append(f.asked, fetch)
	f.sizes = append(f.sizes, [2]int{frame.Width, frame.Height})
	return f.lines, f.err
}

func ocrLine(words ...string) observe.OCRLine {
	line := observe.OCRLine{Text: strings.Join(words, " ")}
	for i, w := range words {
		line.Words = append(line.Words, observe.OCRWord{Text: w, Conf: 90, Box: [4]float64{float64(10 + 60*i), 100, 50, 14}, Pass: "g3"})
	}
	return line
}

func TestFindDrawnAsksOCROnceWhenNoMatchHasInk(t *testing.T) {
	t.Parallel()
	// Python's rescue: no ink in either "Welcome" frame, and the frame's OCR reads "Welcome back": both matches are drawn "ocr".
	text := &fakeText{lines: []observe.OCRLine{ocrLine("Settings"), ocrLine("Welcome", "back")}}
	o := &fakeObserver{screens: []ports.Screen{screenOf(on(1, "Welcome", 100, 200), on(2, "Welcome", 100, 400))}, text: text, pixels: inked(0, 0, 0, 0)}
	got := serve(t, o, "find", `{"label":"Welcome","drawn":true,"wait":1}`)
	if !got.flag("ok") || got.code != 0 {
		t.Fatalf("answer %s (exit %d)", got.stdout, got.code)
	}
	var matches []struct {
		Drawn any `json:"drawn"`
	}
	_ = json.Unmarshal(got.body["matches"], &matches)
	if len(matches) != 2 || matches[0].Drawn != "ocr" || matches[1].Drawn != "ocr" {
		t.Errorf("matches %+v in %s", matches, got.stdout)
	}
	if len(text.asked) != 1 || !text.asked[0] || text.sizes[0] != [2]int{402, 874} {
		t.Errorf("OCR asked %v with frames %v; Python asks once, at the end of the wait, and may fetch the engine", text.asked, text.sizes)
	}
}

func TestFindDrawnSaysOCRDoesNotShowTheLabel(t *testing.T) {
	t.Parallel()
	for name, text := range map[string]*fakeText{
		"other text": {lines: []observe.OCRLine{ocrLine("Sign", "in")}},
		"no engine":  {err: errors.New("no OCR engine"), lines: []observe.OCRLine{ocrLine("Welcome")}},
	} {
		o := &fakeObserver{screens: []ports.Screen{screenOf(on(1, "Welcome", 100, 200))}, text: text, env: map[string]string{"FROSTLINE_OCR_FETCH": "0"}}
		got := serve(t, o, "find", `{"label":"Welcome","drawn":true}`)
		if got.str("error") != "not-drawn" || got.code != 1 {
			t.Fatalf("%s: answer %s (exit %d)", name, got.stdout, got.code)
		}
		if want := "'Welcome' is in the ui-tree but not drawn: no ink in its frame and OCR does not show it"; got.str("message") != want {
			t.Errorf("%s: message %q, Python says %q", name, got.str("message"), want)
		}
		if len(text.asked) != 1 || text.asked[0] {
			t.Errorf("%s: OCR asked %v; FROSTLINE_OCR_FETCH=0 keeps it from fetching", name, text.asked)
		}
	}
}

func TestExpectFailsWithItsScreenWhenTheLastReadIsSlow(t *testing.T) {
	t.Parallel()
	// A read of 400 ms that starts 300 ms before the end of the wait is not cut: the failure is the expectation, with the screen.
	o := &fakeObserver{screens: []ports.Screen{screenOf(on(1, "Home", 200, 300))}, readTakes: 400 * time.Millisecond}
	got := serve(t, o, "expect", `{"visible":["Done"],"timeout":1}`)
	if got.str("error") != "expectation" || got.code != 16 || len(got.list("visible")) != 1 {
		t.Fatalf("answer %s", got.stdout)
	}
}

func listed(pos, hi float64, nodes ...observe.Node) ports.Screen {
	axis := observe.Axis{Name: "y", D: [2]float64{0, 1}, Pos: json.Number(strconv.FormatFloat(pos, 'f', -1, 64)),
		Min: json.Number("0"), Max: json.Number(strconv.FormatFloat(hi, 'f', -1, 64))}
	screen := screenOf(nodes...)
	screen.Scrollers = []observe.Scroller{{Class: "UICollectionView", Frame: [4]float64{0, 100, 402, 700}, Axes: []observe.Axis{axis}}}
	return screen
}

// scrolling serves find with a swiper that moves the fake on to its next screen.
func scrolling(t *testing.T, o *fakeObserver, args string) (answer, [][4]float64) {
	t.Helper()
	var swipes [][4]float64
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	decoded, err := service.SchemaDecoder(&cat, "find")([]byte(args))
	if err != nil {
		t.Fatal(err)
	}
	o.clock = &fakeClock{now: time.Unix(1000, 0)}
	var out, errs bytes.Buffer
	call := &service.Request{Verb: "find", Args: decoded, Stdout: &out, Stderr: &errs, Reply: wire.ReplyText, Output: wire.OutputJSON, Commit: func() error { return nil }}
	verbs := &Verbs{Open: func(context.Context, model.DeviceID) (ports.Observer, error) { return o, nil }, Clock: o.clock.Clock(),
		Pages: pagesOf(func(_ context.Context, _ *service.Request, _ int, x0, y0, x1, y1 float64, ms int64) error {
			if ms != observe.ScrollSwipeMS {
				t.Errorf("a page takes %d ms", ms)
			}
			swipes = append(swipes, [4]float64{x0, y0, x1, y1})
			return nil
		})}
	outcome, _ := verbs.handler("find")(t.Context(), call)
	got := answer{stdout: out.String(), code: outcome.Code}
	if err = json.Unmarshal(bytes.TrimSpace(out.Bytes()), &got.body); err != nil {
		t.Fatalf("find %s answered %q: %v", args, out.String(), err)
	}
	return got, swipes
}

func TestFindScrollsToALabelFurtherDown(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{screens: []ports.Screen{listed(0, 2000, on(1, "General", 200, 300)), listed(0, 2000, on(1, "General", 200, 300)),
		listed(420, 2000, on(2, "Privacy", 200, 300)), listed(840, 2000, on(3, "Battery", 200, 300))}}
	got, swipes := scrolling(t, o, `{"label":"Battery","scroll":5}`)
	if !got.flag("ok") || len(swipes) != 2 {
		t.Fatalf("answer %s after %d swipes", got.stdout, len(swipes))
	}
	// a page drags the finger up, through the middle of the list, 60% of its height
	if swipes[0][1] <= swipes[0][3] || swipes[0][0] != 201 || swipes[0][1]-swipes[0][3] != 420 {
		t.Errorf("first page %v", swipes[0])
	}
	if !strings.Contains(string(got.body["scroll"]), `"pages":2,"stopped":"found","requested":5,"container":"UICollectionView","axis":"y","offset":840,"range":[0,2000]`) {
		t.Errorf("scroll %s", got.body["scroll"])
	}
}

func TestFindScrollStopsAtTheEndOfTheContent(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{screens: []ports.Screen{listed(0, 500, on(1, "General", 200, 300)), listed(0, 500, on(1, "General", 200, 300)),
		listed(500, 500, on(2, "Privacy", 200, 300))}}
	got, swipes := scrolling(t, o, `{"label":"Nowhere","scroll":6}`)
	if got.flag("ok") || got.str("error") != "not-found" || len(swipes) != 1 {
		t.Fatalf("answer %s after %d swipes", got.stdout, len(swipes))
	}
	if !strings.Contains(got.str("message"), "no visible node labelled 'Nowhere' after scrolling 1 page(s), stopped at the end of the content at offset 500 of 0..500") {
		t.Errorf("message %q", got.str("message"))
	}
	if !strings.Contains(string(got.body["scroll"]), `"stopped":"end"`) {
		t.Errorf("scroll %s", got.body["scroll"])
	}
}

func TestFindScrollSaysWhenAPageDidNotMoveAnything(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{screens: []ports.Screen{listed(0, 5000, on(1, "General", 200, 300))}}
	got, swipes := scrolling(t, o, `{"label":"Nowhere","scroll":6}`)
	if len(swipes) != 1 || !strings.Contains(got.str("message"), "stopped at a page that did not move the content") {
		t.Fatalf("answer %s after %d swipes", got.stdout, len(swipes))
	}
	o = &fakeObserver{screens: []ports.Screen{screenOf(on(1, "General", 200, 300))}}
	got, swipes = scrolling(t, o, `{"label":"Nowhere","scroll":6}`)
	if len(swipes) != 0 || !strings.Contains(got.str("message"), "stopped at no scrollable view on screen") {
		t.Fatalf("answer %s after %d swipes", got.stdout, len(swipes))
	}
}

func TestFindScrollIsSkippedForUniqueAndForALabelThatIsThere(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{screens: []ports.Screen{listed(0, 5000, on(1, "General", 200, 300))}}
	if got, swipes := scrolling(t, o, `{"label":"General","scroll":3}`); !got.flag("ok") || len(swipes) != 0 || strings.Contains(got.stdout, `"scroll"`) {
		t.Errorf("a label on screen needs no page: %s", got.stdout)
	}
	if got, swipes := scrolling(t, o, `{"label":"Nowhere","scroll":3,"unique":true}`); got.str("error") != "not-found" || len(swipes) != 0 {
		t.Errorf("unique never scrolls: %s", got.stdout)
	}
}

func pagesOf(pager service.Pager) *service.PageSlot {
	var slot service.PageSlot
	slot.Set(pager)
	return &slot
}

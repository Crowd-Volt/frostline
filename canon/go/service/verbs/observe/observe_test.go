package observeverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
)

// fakeClock is time that only the waits move: a wait or an await advances it by what it waited.
type fakeClock struct {
	now  time.Time
	real bool // the machine's own clock: a context's deadline is over at once on any other
}

func (c *fakeClock) Clock() Clock {
	if c.real {
		return RealClock()
	}
	return Clock{Now: func() time.Time { return c.now }, Wait: func(_ context.Context, d time.Duration) error {
		c.now = c.now.Add(d)
		return nil
	}}
}

// fakeObserver answers reads from a script: the screen of read n is screens[min(n, last)], and the display presents one more time
// after each read.
type fakeObserver struct {
	text        ports.TextReader                                        // the OCR find --drawn asks when no match has ink
	render      func(sample int) (pending bool, seq uint64, known bool) // the app's Metal record at a sample; nil: unreadable
	hitErr      error                                                   // the hit test's failure, when it fails
	hits        map[observe.NodeID]ports.Hit
	clock       *fakeClock
	env         map[string]string // the caller's environment
	cells       [][]uint32        // each frame's cells, when the test draws on the cell grid
	forwards    []string
	asked       [][]observe.NodeID // the nodes each hit test was asked about
	screens     []ports.Screen
	frames      [][]uint32
	searched    []uint32               // the number of each read of a reader that searches
	lastAction  []byte                 // the run's last-action record
	records     []observe.ActivityRead // the activity records the watch reads, one per read (the last one stays)
	endedRecord []byte                 // the supervisor's record of the exit
	pixels      []byte
	life        fake.AppLife // the app's life; the zero value runs
	reads       int
	// readTakes is how long a read lasts on the clock; a read that a context deadline would cut fails.
	readTakes time.Duration
	// stalls is how many reads, before any other, the observer leaves unanswered for 10 s (the app's main thread is busy).
	stalls int
	age    time.Duration // how long ago the display changed
	// drawnAge, when set, is that age once a frame was asked for: a busy machine had drawn no spinner for a while.
	drawnAge time.Duration
	// presents, when set, is how often the display presents a frame: AwaitPresent returns at the next one.
	presents   time.Duration
	recordAt   int
	frame      int
	count      uint64
	scale      int64
	background bool // `device home` sent the app to the background
	locked     bool // `device lock` holds it there
	exited     bool
	noDisplay  bool // there is no activity record
}

func (o *fakeObserver) App() ports.AppLife                       { return &o.life }
func (o *fakeObserver) Geometry() model.Geometry                 { return model.Geometry{Width: 402, Height: 874} }
func (o *fakeObserver) TimeScale() int64                         { return max(o.scale, 1) }
func (o *fakeObserver) Check(context.Context) error              { return nil }
func (o *fakeObserver) AppExited(context.Context) (bool, []byte) { return o.exited, o.endedRecord }
func (o *fakeObserver) Ask(context.Context, string, string, time.Duration, bool) (json.RawMessage, error) {
	return json.RawMessage(`{}`), nil
}
func (o *fakeObserver) SetForeground(_ context.Context, foreground bool, _ time.Duration) (ports.SceneState, error) {
	return ports.SceneState{Foreground: foreground}, nil
}
func (o *fakeObserver) SceneStream(context.Context, int) (ports.SceneSource, error) {
	return nil, errors.New("no scene tap")
}

func (o *fakeObserver) Scene(context.Context) ports.SceneHold {
	switch {
	case o.locked:
		return ports.SceneLocked
	case o.background:
		return ports.SceneHome
	}
	return ports.SceneShown
}
func (o *fakeObserver) Read(ctx context.Context, _ bool) (ports.Screen, error) {
	if o.stalls > 0 {
		o.stalls--
		o.clock.now = o.clock.now.Add(10 * time.Second)
		return ports.Screen{}, &ports.ReadError{Kind: ports.ReadStalled, State: "queued", WaitedMS: 10000}
	}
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
func (o *fakeObserver) Search(ctx context.Context, reader uint32) (ports.Screen, error) {
	o.searched = append(o.searched, reader)
	return o.Read(ctx, false)
}
func (o *fakeObserver) Hits(_ context.Context, ids []observe.NodeID) (map[observe.NodeID]ports.Hit, error) {
	o.asked = append(o.asked, ids)
	if o.hitErr != nil {
		return nil, o.hitErr
	}
	return o.hits, nil
}
func (o *fakeObserver) Activity(context.Context) (uint64, bool) { return o.count, !o.noDisplay }
func (o *fakeObserver) ActivityRecord(context.Context) (observe.ActivityRead, bool) {
	if len(o.records) == 0 {
		return observe.ActivityRead{}, false
	}
	record := o.records[min(o.recordAt, len(o.records)-1)]
	o.recordAt++
	return record, true
}
func (o *fakeObserver) AnimationPending(context.Context) bool { return false }
func (o *fakeObserver) RenderPending(context.Context) (bool, uint64, bool) {
	if o.render == nil {
		return false, 0, false
	}
	return o.render(o.frame)
}
func (o *fakeObserver) LastChangeAge(context.Context) (time.Duration, bool) { return o.age, o.age != 0 }
func (o *fakeObserver) ForwardsDown(context.Context) []string               { return o.forwards }
func (o *fakeObserver) AwaitPresent(_ context.Context, _ uint64, wait time.Duration) error {
	if o.presents > 0 && o.presents <= wait {
		o.clock.now = o.clock.now.Add(o.presents)
		o.count++
		return nil
	}
	o.clock.now = o.clock.now.Add(wait)
	return nil
}
func (o *fakeObserver) Tiles(_ context.Context, _ bool) (observe.Hashes, observe.Grid, error) {
	if len(o.frames) == 0 {
		return observe.Hashes{}, observe.Grid{}, errors.New("no frame")
	}
	frame := observe.Hashes{Tiles: o.frames[min(o.frame, len(o.frames)-1)]}
	if o.drawnAge != 0 {
		o.age = o.drawnAge
	}
	if frame.Tiles == nil {
		o.frame++
		return observe.Hashes{}, observe.Grid{}, errors.New("this frame did not come")
	}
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
func (o *fakeObserver) LastAction(context.Context) []byte   { return o.lastAction }
func (o *fakeObserver) KeepEvidence(name string, _ []byte) (string, error) {
	return "/run/expect/" + name, nil
}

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
	return serveOn(t, o, o, verb, args)
}

// serveOn is serve against obs, an observer made of o.
func serveOn(t *testing.T, obs ports.Observer, o *fakeObserver, verb, args string) answer {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	grammar := verb
	switch verb { // the two screen forms of `wait`: a label (wait-for) and --still (wait-stable)
	case "wait-for":
		grammar = "wait"
	case "wait-stable":
		grammar, args = "wait", strings.Replace(args, "{", `{"still":true,`, 1)
		args = strings.Replace(args, ",}", "}", 1)
	}
	decoded, err := service.SchemaDecoder(&cat, grammar)([]byte(args))
	if err != nil {
		t.Fatalf("decode %s %s: %v", verb, args, err)
	}
	if o.clock == nil {
		o.clock = &fakeClock{now: time.Unix(1000, 0)}
	}
	var out, errs bytes.Buffer
	call := &service.Request{Verb: wire.VerbName(verb), Args: decoded, Stdout: &out, Stderr: &errs, Reply: wire.ReplyText, Output: wire.OutputJSON,
		Commit: func() error { return nil }, Env: o.env}
	verbs := &Verbs{Open: func(context.Context, model.DeviceID) (ports.Observer, error) { return obs, nil }, Text: o.text, Clock: o.clock.Clock()}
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

// ci-proof-01 F3, MEASURED on 4.38.27: `wait LABEL --timeout 60` answered timeout at ~12 s, at the observer's first 10 s stall,
// and advised --timeout 20 "to wait longer". A stall is "not seen yet": the wait reads again until its own time is up.
func TestWaitForKeepsWaitingAcrossObserverStalls(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{stalls: 3, screens: []ports.Screen{screenOf(on(1, "Loading", 200, 300)), screenOf(on(2, "Done", 201, 437.5))}}
	got := serve(t, o, "wait-for", `{"label":"Done","timeout":60}`)
	if !got.flag("ok") || got.code != 0 {
		t.Fatalf("a wait with 30 s left after three stalls gave up: %s (exit %d)", got.stdout, got.code)
	}
	o = &fakeObserver{stalls: 1000, screens: []ports.Screen{screenOf(on(1, "Loading", 200, 300))}}
	start := time.Unix(1000, 0)
	o.clock = &fakeClock{now: start}
	got = serve(t, o, "wait-for", `{"label":"Done","timeout":60}`)
	if got.flag("ok") || got.str("error") != "timeout" || got.code != 5 {
		t.Fatalf("answer %s (exit %d)", got.stdout, got.code)
	}
	if waited := o.clock.now.Sub(start); waited < 60*time.Second {
		t.Errorf("the wait ended after %s, before its 60 s", waited)
	}
	if next := got.str("next"); strings.Contains(next, "--timeout 20") || !strings.Contains(next, "--timeout 120") {
		t.Errorf("the advice names a wait shorter than the one that ran: %q", next)
	}
}

// `wait LABEL --timeout 0` asks the screen once: a miss is not-found (nothing was waited for), a hit is the node, and a --gone
// wait on a label that is there stays a timeout.
func TestWaitWithNoTimeAnswersTheNodeOrNotFound(t *testing.T) {
	t.Parallel()
	screen := func() *fakeObserver { // a read takes time, as a device's does: one bounded by "now" would never be made
		return &fakeObserver{readTakes: 100 * time.Millisecond, screens: []ports.Screen{screenOf(on(1, "General", 200, 300))}}
	}
	got := serve(t, screen(), "wait-for", `{"label":"Genera","timeout":0}`)
	if got.str("error") != "not-found" || got.code == 0 || strings.Contains(got.str("message"), "after") {
		t.Errorf("miss: %s (exit %d)", got.stdout, got.code)
	}
	if got = serve(t, screen(), "wait-for", `{"label":"General","timeout":0}`); !got.flag("ok") || string(got.body["node"]) == "" {
		t.Errorf("hit: %s", got.stdout)
	}
	if got = serve(t, screen(), "wait-for", `{"label":"General","gone":true,"timeout":0}`); got.str("error") != "timeout" {
		t.Errorf("gone: %s", got.stdout)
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
	button := on(6, "Don't Allow", 201, 450)
	button.Class, button.Button, button.Parent = "_UIAlertControllerActionView", true, 5
	o := &fakeObserver{screens: []ports.Screen{screenOf(on(1, "General", 200, 300)), screenOf(on(1, "General", 200, 300), alert, button)}}
	got := serve(t, o, "wait-for", `{"label":"Done","timeout":180}`)
	if got.str("error") != "expectation" || got.code != 16 || !got.flag("stopped_early") {
		t.Fatalf("answer %s (exit %d)", got.stdout, got.code)
	}
	if !strings.Contains(got.str("message"), "an alert is on screen") || !strings.Contains(got.str("message"), "Something went wrong") {
		t.Errorf("message %q", got.str("message"))
	}
	if got.str("next") != "frostline look" || !slices.Equal(got.list("or"), []string{`frostline tap 'Don'"'"'t Allow'`}) {
		t.Errorf("next %q", got.str("next"))
	}
	if waited := o.clock.now.Sub(time.Unix(1000, 0)); waited > 5*time.Second {
		t.Errorf("the wait lasted %v", waited)
	}
}

func TestWaitForNewIgnoresWhatWasThereBeforeTheAction(t *testing.T) {
	t.Parallel()
	salt := "s"
	before := map[string]int{observe.EvidenceKey("General", "UILabel", "", salt): 1}
	record, _ := json.Marshal(map[string]any{"before": before, "salt": salt, "kind": "tap"})
	o := &fakeObserver{lastAction: record, screens: []ports.Screen{screenOf(on(1, "General", 200, 300))}}
	got := serve(t, o, "wait-for", `{"label":"General","new":true,"timeout":2}`)
	if got.str("error") != "timeout" || !strings.Contains(got.str("message"), "no new visible node labelled 'General'") || got.str("new_since") != "tap" {
		t.Fatalf("answer %s", got.stdout)
	}
	o = &fakeObserver{lastAction: record, screens: []ports.Screen{screenOf(on(1, "General", 200, 300), on(2, "General", 200, 340))}}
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
	for _, args := range []string{`{"label":"x","new":true,"gone":true}`} {
		if got := serve(t, o, "wait-for", args); got.str("error") != "usage" || got.code != 2 {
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

// How long the screen had stood still is asked of the phone at the end, and said whole, also when the wait was shorter. A phone that cannot
// tell it (its clock runs at another rate) is not said to have moved, nor to have stood still.
func TestAnUnmetExpectationSaysHowLongTheScreenStoodStill(t *testing.T) {
	t.Parallel()
	for _, c := range []struct {
		args, said string
		age        time.Duration
		stillAppS  float64
	}{
		{`{"visible":["Done"],"timeout":10}`, "Waited 10 s, for the last 4 s nothing on the screen moved.", 4 * time.Second, 4},
		{`{"visible":["Done"],"timeout":0.5}`, "Waited 0.5 s, and nothing on the screen moved.", 12 * time.Second, 12},
		{`{"visible":["Done"],"timeout":10}`, "Waited 10 s. ", 0, 0},
	} {
		got := serve(t, &fakeObserver{screens: []ports.Screen{screenOf(on(1, "Home", 200, 100))}, age: c.age}, "expect", c.args)
		field := fmt.Sprintf(`"still_app_ms":%d,`, int(c.stillAppS*1000))
		if !strings.Contains(got.str("message"), c.said) || strings.Contains(got.stdout, `"still_app_ms"`) != (c.age != 0) || c.age != 0 && !strings.Contains(got.stdout, field) {
			t.Errorf("%s after %v: %s", c.args, c.age, got.stdout)
		}
	}
}

func TestExpectNamesTheClosestLabelsAndKeepsEvidence(t *testing.T) {
	t.Parallel()
	o := &fakeObserver{screens: []ports.Screen{screenOf(on(1, "Settings", 200, 100), on(2, "General", 200, 300))}}
	got := serve(t, o, "expect", `{"visible":["Genral"],"timeout":1,"step":"open general"}`)
	if got.str("error") != "expectation" || got.code != 16 || got.str("first_unmet") != "visible 'Genral'" {
		t.Fatalf("answer %s", got.stdout)
	}
	if got.str("message") != "step 'open general': expected 'Genral', the screen says 'General'. Waited 1 s. Screen shows: Settings | General" ||
		!slices.Equal(got.list("closest"), []string{"General"}) {
		t.Errorf("message %q", got.str("message"))
	}
	if got.str("image_reason") != "failed-expectation" || !strings.HasSuffix(got.str("screenshot"), "-open_general.png") ||
		!strings.HasSuffix(got.str("tree"), "-open_general.tree.json") {
		t.Errorf("evidence %s", got.stdout)
	}
	if _, inline := got.body["image_b64"]; inline { // the saved file is named; agents read this answer, so no ~55 KB picture in it
		t.Errorf("a saved screenshot is inlined too: %s", got.stdout)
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

func TestExpectFailsWithItsScreenWhenTheLastReadIsSlow(t *testing.T) {
	t.Parallel()
	// A read of 400 ms that starts 300 ms before the end of the wait is not cut: the failure is the expectation, with the screen.
	o := &fakeObserver{screens: []ports.Screen{screenOf(on(1, "Home", 200, 300))}, readTakes: 400 * time.Millisecond}
	got := serve(t, o, "expect", `{"visible":["Done"],"timeout":1}`)
	if got.str("error") != "expectation" || got.code != 16 || len(got.list("visible")) != 1 {
		t.Fatalf("answer %s", got.stdout)
	}
}

// A label that is not in a screen of which a part was not read is not said to be missing: the answer says what was not read, and how
// to look again. A label that is there, and one that is not in a whole screen, are answered as ever.
func TestALabelThatIsNotFoundInAPartOfTheScreen(t *testing.T) {
	t.Parallel()
	const slow = ", but part of the app was not read: it answered too slowly"
	screen := func(cut *observe.TreeCut) *fakeObserver {
		read := screenOf(on(1, "9:41", 60, 20))
		read.Cut = cut
		return &fakeObserver{readTakes: 100 * time.Millisecond, screens: []ports.Screen{read}}
	}
	part := &observe.TreeCut{Slow: true}
	for _, tc := range []struct{ verb, args, message, next string }{
		{"wait-for", `{"label":"Done","timeout":3}`, "no visible node labelled 'Done' after 3.0 s" + slow, `frostline wait Done --timeout 40`},
		{"wait-for", `{"label":"Done","timeout":0}`, "no visible node labelled 'Done'" + slow, `frostline wait Done --timeout 40`},
		{"expect", `{"visible":["9:41","Done"],"timeout":1}`,
			"expected '9:41' and 'Done': 'Done' was not found, and part of the app was not read: it answered too slowly. Waited 1 s.", `frostline wait Done --timeout 40`},
	} {
		got := serve(t, screen(part), tc.verb, tc.args)
		if got.flag("ok") || !strings.Contains(got.str("message"), tc.message) || !strings.HasPrefix(got.str("next"), tc.next) || !got.flag("truncated") {
			t.Errorf("%s %s: %s", tc.verb, tc.args, got.stdout)
		}
		if whole := serve(t, screen(nil), tc.verb, tc.args); strings.Contains(whole.stdout, "not read") || whole.flag("truncated") {
			t.Errorf("a whole screen, %s %s: %s", tc.verb, tc.args, whole.stdout)
		}
	}
	if got := serve(t, screen(part), "wait-for", `{"label":"9:41","timeout":3}`); !got.flag("ok") || got.flag("truncated") {
		t.Errorf("a label that is there: %s", got.stdout)
	}
	long := serve(t, screen(&observe.TreeCut{Limits: true}), "wait-for", `{"label":"Done","timeout":0}`)
	if !strings.Contains(long.str("message"), "but part of the app was not read: the screen has more than one read keeps") || long.str("next") != "frostline look --out frostline-screen.png" {
		t.Errorf("a screen over the limits: %s", long.stdout)
	}
}

// A label is gone only when the whole screen was read without it: expect --gone fails and wait --gone waits on while a part of the app
// was not read, and both say which part, when it is read again and how to accept it. A false "gone" is a test that is green for nothing.
func TestGoneNeedsTheWholeScreen(t *testing.T) {
	t.Parallel()
	whole := screenOf(on(1, "9:41", 60, 20))
	part, long := whole, whole
	part.Cut = &observe.TreeCut{Slow: true, Parts: []string{"Shop.List"}}
	long.Cut = &observe.TreeCut{Limits: true}
	reads := func(screens ...ports.Screen) *fakeObserver {
		return &fakeObserver{readTakes: 100 * time.Millisecond, screens: screens}
	}
	const slow, big = "part of the app was not read: Shop.List answered too slowly", "part of the app was not read: the screen has more than one read keeps"
	for _, tc := range []struct {
		verb, args, message, next string
		screen                    ports.Screen
	}{
		{"expect", `{"gone":["Load \"x\""],"timeout":1}`, `expected 'Load "x"' to go, nobody can say that 'Load "x"' is gone: ` + slow + ". Waited 1 s. Screen shows", `frostline expect --gone 'Load "x"' --timeout 40`, part},
		{"wait-for", `{"label":"Loading","gone":true,"timeout":3}`, "cannot say that 'Loading' is gone after 3.0 s; " + slow, `frostline wait Loading --gone --timeout 40`, part},
		{"expect", `{"gone":["Loading"],"contains":true,"timeout":1}`, "nobody can say that 'Loading' is gone: " + big, "frostline look --out frostline-screen.png", long},
		{"wait-for", `{"label":"Loading","gone":true,"contains":true,"timeout":3}`, "cannot say that 'Loading' is gone after 3.0 s; " + big, "frostline look --out frostline-screen.png", long},
	} {
		got := serve(t, reads(tc.screen), tc.verb, tc.args)
		if got.flag("ok") || !got.flag("truncated") || !strings.Contains(got.str("message"), tc.message) || strings.Contains(got.str("message"), "still on screen") ||
			!strings.HasPrefix(got.str("next"), tc.next) || !strings.Contains(strings.Join(got.list("or"), " "), "--allow-unread") {
			t.Errorf("%s %s: %s", tc.verb, tc.args, got.stdout)
		}
		accepted := serve(t, reads(tc.screen), tc.verb, strings.TrimSuffix(tc.args, "}")+`,"allow_unread":true}`)
		if !accepted.flag("ok") || !accepted.flag("truncated") || !strings.Contains(accepted.str("note"), "part of the app was not read") {
			t.Errorf("accepted, %s %s: %s", tc.verb, tc.args, accepted.stdout)
		}
		if read := serve(t, reads(tc.screen, whole), tc.verb, tc.args); !read.flag("ok") || read.flag("truncated") || strings.Contains(read.stdout, "not read") {
			t.Errorf("read whole the second time, %s %s: %s", tc.verb, tc.args, read.stdout)
		}
	}
	// The observer's own word on when it reads the part again is the one that counts.
	soon := part
	soon.Cut = &observe.TreeCut{Slow: true, RetryS: 2}
	if got := serve(t, reads(soon), "expect", `{"gone":["Loading"],"timeout":1}`); !strings.HasSuffix(got.str("next"), " --timeout 12") || !strings.Contains(got.str("hint"), "the slow part is read again in 2 s at the earliest") {
		t.Errorf("read again soon: %s", got.stdout)
	}
	// --allow-unread does not hide a label that is there.
	for verb, args := range map[string]string{"expect": `{"gone":["9:41"],"allow_unread":true,"timeout":1}`, "wait-for": `{"label":"9:41","gone":true,"allow_unread":true,"timeout":1}`} {
		if got := serve(t, reads(part), verb, args); got.flag("ok") || !strings.Contains(strings.Replace(got.str("message"), "it is still there", "still on screen", 1), "still on screen") {
			t.Errorf("%s: %s", verb, got.stdout)
		}
	}
}

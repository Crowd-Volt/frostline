package inputverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"

	"frostline/api/wire"
	"frostline/cli/argparse"
	"frostline/domain/domaintest"
	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/parity"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
	"frostline/service/journal"
	"frostline/service/tap"
)

// settleScript is a device whose settle evidence is scripted. Each Observe takes one millisecond of the fake clock and is
// stamped with the clock's time, so a script says only what each sample shows and never has to guess the wait's schedule.
type settleScript struct {
	*fake.Device
	clock *fake.Clock
	show  func(sample int) model.Evidence
	shown func(sample int)
	log   *[]string
	mu    *sync.Mutex
	life  *fake.AppLife
	count int
}

// gone is what a question to an app that has ended costs: all of its time, unless whoever asks has stopped waiting.
func (d *settleScript) gone(ctx context.Context, wait model.MonotonicNS) error {
	if d.life == nil {
		return nil
	}
	if _, ended := d.life.End(ctx, 0); !ended {
		return nil
	}
	if err := d.clock.WaitUntil(ctx, d.clock.Now()+wait); err != nil {
		return err
	}
	return errors.New("nobody answered")
}

// note adds an entry to a fake's call log, under mu when the log is shared: a settle's arm reads the tree and the display
// baseline at once.
func note(mu *sync.Mutex, log *[]string, entry string) {
	if mu != nil {
		mu.Lock()
		defer mu.Unlock()
	}
	*log = append(*log, entry)
}

func (d *settleScript) Observe(ctx context.Context, scope ports.EvidenceRequest, _ model.Budget) (model.Observation, error) {
	if err := d.clock.WaitUntil(ctx, d.clock.Now()+1e6); err != nil {
		return nil, err
	}
	at := d.clock.Now()
	d.count++
	note(d.mu, d.log, "observe")
	shown := d.show(d.count)
	if err := d.gone(ctx, 550e6); err != nil {
		return nil, err
	}
	if d.shown != nil {
		defer d.shown(d.count)
	}
	return model.Presented{Evidence: []model.Evidence{shown}, PresentedAt: at,
		Sample: model.SampleIdentity{Session: scope.Session, AppEpoch: scope.AppEpoch, At: at, Sequence: model.Sequence(at)}}, nil
}

func movedIn(y, height int64) model.Evidence {
	return domaintest.Moved(model.Rect{X: 0, Y: y, Width: 402, Height: height, Space: model.SpaceDisplay})
}

// stillAfter moves a large region (more than a loop may cover) for the first moving samples and is still afterwards.
func stillAfter(moving int) func(int) model.Evidence {
	return func(sample int) model.Evidence {
		if sample <= moving {
			return movedIn(300, 200)
		}
		return domaintest.Still()
	}
}

// drawsLate is still until sample first, moves for the next moving samples and is still again.
func drawsLate(first, moving int) func(int) model.Evidence {
	return func(sample int) model.Evidence {
		if sample >= first && sample < first+moving {
			return movedIn(300, 200)
		}
		return domaintest.Still()
	}
}

// spinning is one content tile that changes in the samples after the baseline read, up to and including last.
func spinning(last int) func(int) model.Evidence {
	damage := model.TileDamage{Tiles: []int64{26}, Total: 72}
	return func(sample int) model.Evidence {
		if sample == 1 || sample > last {
			return domaintest.Still()
		}
		diff := domaintest.Moved(model.Rect{X: 134, Y: 356, Width: 67, Height: 64, Space: model.SpaceDisplay})
		diff.TileDamage = &damage
		return diff
	}
}

// turning is spinning from sample first on, still before it.
func turning(first, last int) func(int) model.Evidence {
	turns := spinning(last)
	return func(sample int) model.Evidence {
		if sample < first {
			return domaintest.Still()
		}
		return turns(sample)
	}
}

const forever = 1 << 30

func screenOf(labels map[string]float64) *tap.Screen {
	screen := &tap.Screen{}
	for label, y := range labels {
		screen.Nodes = append(screen.Nodes,
			locator.Node{Label: label, Visible: true, Center: &model.Point{X: 200, Y: y, Space: model.SpaceDisplay}})
		screen.Signature[int(y)%32] ^= byte(len(label))
	}
	return screen
}

// button puts a tappable element named name around (200, 500), the point these taps aim at.
func button(screen *tap.Screen, name string, covered bool) *tap.Screen {
	out := *screen
	out.Elements = []locator.Element{{Name: "container", Frame: [4]float64{0, 0, 402, 874}},
		{Name: name, Frame: [4]float64{150, 480, 100, 40}, Target: true, Covered: covered}}
	return &out
}

type settleRun struct { //nolint:govet // read order
	reply  service.Reply
	clock  *fake.Clock
	stdout string
	mu     sync.Mutex // the log's: the arm reads the tree and the baseline at once
	log    []string
	// tails are the settle watches the call handed to the server (a run with track).
	tails []func(context.Context) *service.Tail
}

// waitingRun is one `tap 200 500` against a scripted device. The screen is before until the input and after from then on;
// a nil screen is a tree that cannot be read.
type waitingRun struct { //nolint:govet // the order of a case
	show          func(int) model.Evidence
	before, after *tap.Screen
	pixels        func(region *model.Rect) (bool, bool)
	env           map[string]string
	extra         []string
	scale         model.TimeScale
	text          bool
	// track makes the call one the server follows up (service.Request.Track), as every device call is.
	track bool
	// life is the app's (nil: the call does not know it). An observation of an app that is gone waits out its time and answers nothing.
	life *fake.AppLife
	// onRead, when set, runs as the screen's read number n begins (1: the one before the tap), shown when sample n has been taken.
	onRead, shown func(n int)
}

func (w *waitingRun) app() ports.AppLife {
	if w.life == nil {
		return nil
	}
	return w.life
}

func (w *waitingRun) run(t *testing.T) *settleRun {
	t.Helper()
	return w.runAt(t, "200", "500")
}

func (w *waitingRun) runAt(t *testing.T, x, y string) *settleRun {
	t.Helper()
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	var recorded parity.Case
	decodeTapFixture(t, filepath.Join("..", "..", "..", "parity", "corpus", "tap", "default", "case.json"), &recorded)
	parsed, err := argparse.Parse(&catalog, append([]string{"tap", x, y}, w.extra...), argparse.Options{})
	if err != nil {
		t.Fatal(err)
	}
	encoded, err := json.Marshal(parsed.Args)
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.SchemaDecoder(&catalog, "tap")(encoded)
	if err != nil {
		t.Fatal(err)
	}
	snap := domaintest.Snapshot()
	snap.TimeScale = max(1, w.scale)
	store := fake.NewStore(0)
	if swapped, err := store.CompareAndSwap(t.Context(), nil, &snap); !swapped || err != nil {
		t.Fatalf("seed device: %v, %v", swapped, err)
	}
	clock := fake.NewClock(100)
	receipt := domaintest.Receipt()
	receipt.InjectorPlan = traceTapPlan(t, recorded.Trace)
	receipt.At = 1_500_000 // after the baseline read (the clock's first millisecond), before the first settle sample
	run := &settleRun{}
	device := &settleScript{Device: fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: receipt}}), clock: clock,
		show: w.show, shown: w.shown, log: &run.log, mu: &run.mu, life: w.life}
	run.clock = clock
	reads := 0
	screen := func(ctx context.Context, _ model.Point) (tap.Screen, error) {
		note(&run.mu, &run.log, "tree")
		reads++
		if w.onRead != nil {
			w.onRead(reads)
		}
		if err := device.gone(ctx, 5e9); err != nil {
			return tap.Screen{}, err
		}
		read := w.after
		if reads == 1 {
			read = w.before
		}
		if read == nil {
			return tap.Screen{}, errors.New("the app is busy")
		}
		return *read, nil
	}
	handler := TapHandler(tap.New(journal.New(store, clock), clock), func(context.Context, *service.Request) (tap.Call, error) {
		return tap.Call{Owner: snap.Owner, Device: device, Snapshot: snap, Budget: model.Budget{Deadline: 1e12},
			Mode: model.ModeControl, Geometry: model.Geometry{Width: 402, Height: 874, Orientation: model.Portrait},
			Recheck: func(context.Context) error { return nil }, Screen: screen, PixelsChanged: w.pixels, Run: "run 1", Name: "d1",
			Render: ports.NoRender,
			Hold: func() func() {
				note(&run.mu, &run.log, "hold")
				return func() { note(&run.mu, &run.log, "release") }
			}, App: w.app()}, nil
	})
	var stdout, stderr bytes.Buffer
	output := wire.OutputJSON
	if w.text {
		output = wire.OutputHuman
	}
	request := &service.Request{Args: args, Env: w.env, Stdout: &stdout, Stderr: &stderr, Reply: wire.ReplyText,
		Output: output, RequestID: receipt.RequestID, Device: wire.DeviceID(recorded.Argv[1])}
	if w.track {
		request.Track = func(tail func(context.Context) *service.Tail) { run.tails = append(run.tails, tail) }
	}
	run.reply, _ = handler(t.Context(), request)
	run.stdout = stdout.String()
	return run
}

type waitedReply struct {
	Settled      *bool           `json:"settled"`
	SettleMS     *int64          `json:"settle_ms"`
	SettleWallMS *int64          `json:"settle_wall_ms"`
	SettleNote   string          `json:"settle_note"`
	Effect       json.RawMessage `json:"effect"`
	Animating    []int64         `json:"animating"`
}

func (r *settleRun) waited(t *testing.T) (waitedReply, string) {
	t.Helper()
	var reply waitedReply
	if r.reply.Code != 0 || json.Unmarshal([]byte(r.stdout), &reply) != nil || reply.Settled == nil || reply.SettleMS == nil {
		t.Fatalf("tap: %+v, %q", r.reply, r.stdout)
	}
	return reply, string(reply.Effect)
}

func TestAWaitingTapRepliesAsPythonDoes(t *testing.T) {
	welcome := button(screenOf(map[string]float64{"Sign Up": 700, "Log In": 500}), "Log In", false)
	form := screenOf(map[string]float64{"Email": 300, "Password": 400})
	run := (&waitingRun{show: stillAfter(3), before: welcome, after: form}).run(t)
	reply, effect := run.waited(t)
	want := `{"screen_changed":true,"tree_changed":true,"navigated":true,"target_hittable":true,"covered":false,"target":"Log In"}`
	if effect != want || !*reply.Settled || reply.SettleWallMS != nil || reply.SettleNote != "" || reply.Animating != nil {
		t.Fatalf("reply: %s", run.stdout)
	}
	// Moving for two samples and then a quiet window (134 ms): a fraction of a second, far from the 5 s limit.
	if *reply.SettleMS < 134 || *reply.SettleMS > 800 {
		t.Fatalf("settle_ms %d", *reply.SettleMS)
	}
	for _, order := range []string{`"effect":`, `"settled":`, `"settle_ms":`, `"cmd":"tap"`} {
		if !strings.Contains(run.stdout, order) {
			t.Fatalf("%s missing: %s", order, run.stdout)
		}
	}
	if strings.Index(run.stdout, `"settle_ms"`) > strings.Index(run.stdout, `"cmd"`) {
		t.Fatalf("key order: %s", run.stdout)
	}
	// The hold covers the whole wait: it starts before the first read of the screen and ends after the last one. The tree and
	// the display baseline are read at once, then the settle samples.
	log := strings.Join(run.log, " ")
	if !strings.HasPrefix(log, "hold tree observe observe ") && !strings.HasPrefix(log, "hold observe tree observe ") || !strings.HasSuffix(log, " observe tree release") ||
		strings.Count(log, "hold") != 1 || strings.Count(log, "release") != 1 {
		t.Fatalf("order: %s", log)
	}
}

func TestATimeScaledTapReportsAppAndWallTime(t *testing.T) {
	same := screenOf(map[string]float64{"Welcome": 400})
	reply, _ := (&waitingRun{show: stillAfter(3), before: same, after: same, scale: 8}).run(t).waited(t)
	if reply.SettleWallMS == nil || *reply.SettleWallMS < 8*(*reply.SettleMS)-8 || *reply.SettleWallMS > 8*(*reply.SettleMS)+8 {
		t.Fatalf("settle_ms %d, settle_wall_ms %v", *reply.SettleMS, reply.SettleWallMS)
	}
}

func TestALoopingAnimationDoesNotHoldTheWait(t *testing.T) {
	// A spinner in one tile, with labels inside it that keep being rewritten. "Title" sits outside it.
	before := screenOf(map[string]float64{"Deal one": 360, "Deal two": 400, "Title": 700})
	after := screenOf(map[string]float64{"Deal three": 360, "Deal four": 400, "Title": 700})
	var regions []model.Rect
	outside := func(region *model.Rect) (bool, bool) { regions = append(regions, *region); return false, true }
	reply, effect := (&waitingRun{show: spinning(forever), before: before, after: after, pixels: outside}).run(t).waited(t)
	spinner := model.Rect{X: 134, Y: 356, Width: 67, Height: 64, Space: model.SpaceDisplay}
	// Two app seconds of looping and no more; the limit is five.
	if !*reply.Settled || *reply.SettleMS < 2000 || *reply.SettleMS > 2300 {
		t.Fatalf("the spinner held the wait: settled %v after %d ms", *reply.Settled, *reply.SettleMS)
	}
	if !slices.Equal(reply.Animating, []int64{134, 356, 67, 64}) || len(regions) == 0 || regions[0] != spinner {
		t.Fatalf("animating %v, regions %v", reply.Animating, regions)
	}
	// The labels in the loop are not a navigation, and the pixels outside it did not change although the loop's did.
	if !strings.Contains(effect, `"screen_changed":false,"tree_changed":true,"navigated":false`) {
		t.Fatalf("effect: %s", effect)
	}
}

func TestAScreenThatDrawsAfterTheTreeChangedIsWatchedUntilItDraws(t *testing.T) {
	// The tree has changed, the screen is still for the unchanged window (700 ms) and draws about 300 ms after it: the first tap
	// after a launch. The reply waits for the draw and reports it, instead of a settled screen that is about to change.
	before := screenOf(map[string]float64{"Welcome": 400})
	after := screenOf(map[string]float64{"Form": 400})
	reply, effect := (&waitingRun{show: drawsLate(14, 4), before: before, after: after}).run(t).waited(t)
	if !*reply.Settled || *reply.SettleMS < 900 || *reply.SettleMS > 1700 {
		t.Fatalf("settled %v after %d ms: %s", *reply.Settled, *reply.SettleMS, effect)
	}
	if !strings.Contains(effect, `"screen_changed":true,"tree_changed":true`) || strings.Contains(effect, "stale") {
		t.Fatalf("effect: %s", effect)
	}
}

func TestALateDrawThatKeepsMovingSaysSoAndCountsTheWait(t *testing.T) {
	// The screen starts to draw after the unchanged window and does not stop within the extra watch: unsettled, the way a settle
	// that ran out is, with the note that names the way on; the app seconds are the whole wait.
	before := screenOf(map[string]float64{"Welcome": 400})
	after := screenOf(map[string]float64{"Form": 400})
	reply, effect := (&waitingRun{show: drawsLate(14, forever), before: before, after: after}).run(t).waited(t)
	if *reply.Settled || *reply.SettleMS < 2000 || !strings.HasPrefix(reply.SettleNote, "still changing after 2.") ||
		!strings.HasSuffix(reply.SettleNote, " app s (an animation or a load): wait LABEL") {
		t.Fatalf("settled %v after %d ms, note %q: %s", *reply.Settled, *reply.SettleMS, reply.SettleNote, effect)
	}
	if !strings.Contains(effect, `"screen_changed":true,"tree_changed":true`) || strings.Contains(effect, "stale") {
		t.Fatalf("effect: %s", effect)
	}
}

func TestATreeThatChangedUnderAScreenThatNeverDrawsCountsTheWatchInSettleMS(t *testing.T) {
	before := screenOf(map[string]float64{"Welcome": 400})
	after := screenOf(map[string]float64{"Form": 400})
	reply, effect := (&waitingRun{show: stillAfter(1), before: before, after: after}).run(t).waited(t)
	// The settle ends at the unchanged window (700 ms) and the screen is then watched for 1.5 app s more.
	if !*reply.Settled || *reply.SettleMS < 2200 || *reply.SettleMS > 2900 || !strings.Contains(effect, `"screen_may_be_stale":true`) {
		t.Fatalf("settled %v after %d ms: %s", *reply.Settled, *reply.SettleMS, effect)
	}
	// A device on a time scale reports the wait like the settle: app time and wall time.
	scaled, _ := (&waitingRun{show: stillAfter(1), before: before, after: after, scale: 4}).run(t).waited(t)
	if scaled.SettleWallMS == nil || *scaled.SettleWallMS < 4**scaled.SettleMS-4 || *scaled.SettleWallMS > 4**scaled.SettleMS+4 ||
		*scaled.SettleMS < 2200 || *scaled.SettleMS > 2900 {
		t.Fatalf("settle_ms %d, settle_wall_ms %v", *scaled.SettleMS, scaled.SettleWallMS)
	}
}

func TestMovementTooLargeForALoopRunsToTheLimit(t *testing.T) {
	before := screenOf(map[string]float64{"Deal one": 320, "Deal two": 460, "Title": 700})
	after := screenOf(map[string]float64{"Deal three": 320, "Deal four": 460, "Title": 700})
	run := &waitingRun{show: stillAfter(forever), before: before, after: after}
	reply, effect := run.run(t).waited(t)
	if *reply.Settled || *reply.SettleMS < 5000 || reply.Animating != nil {
		t.Fatalf("reply: %+v", reply)
	}
	want := "still changing after 5 app s (an animation or a load): wait LABEL"
	// Python reports no moving region for a wait that ran out, so these labels count.
	if reply.SettleNote != want || !strings.Contains(effect, `"navigated":true`) {
		t.Fatalf("note %q, effect %s", reply.SettleNote, effect)
	}
}

func TestATapThatDidNothingSaysWhy(t *testing.T) {
	same := screenOf(map[string]float64{"Welcome": 100})
	for name, test := range map[string]struct { //nolint:govet // table order
		screen *tap.Screen
		want   string
	}{
		"covered": {button(same, "Buy", true),
			`"target_hittable":false,"covered":true,"target":"Buy","note":"no effect: another view covers the target"}`},
		"nothing there": {&tap.Screen{Nodes: same.Nodes, Signature: same.Signature,
			Elements: []locator.Element{{Name: "container", Frame: [4]float64{0, 0, 402, 874}}}},
			`"target_hittable":false,"covered":null,"note":"no effect: nothing tappable is at that point"}`},
		"a button": {button(same, "Buy", false),
			`"target_hittable":true,"covered":false,"target":"Buy","note":"no effect: neither the screen nor the tree changed"}`},
	} {
		_, effect := (&waitingRun{show: stillAfter(1), before: test.screen, after: test.screen}).run(t).waited(t)
		if !strings.HasPrefix(effect, `{"screen_changed":false,"tree_changed":false,"navigated":false,`) || !strings.HasSuffix(effect, test.want) {
			t.Fatalf("%s: %s", name, effect)
		}
	}
}

func TestATreeThatChangedUnderAStillScreenMayBeStale(t *testing.T) {
	before, after := screenOf(map[string]float64{"Cart 0": 100}), screenOf(map[string]float64{"Cart one": 100})
	run := (&waitingRun{show: stillAfter(1), before: before, after: after, text: true}).run(t)
	want := "✓ tap 200 500\n  Screen may be stale. The tree changed while the screen showed no change.\n" +
		"  Check  frostline logs --run 'run 1' --native --grep 'frostline-host-request throttled'\n"
	if run.reply.Code != 0 || run.stdout != want {
		t.Fatalf("%+v %q", run.reply, run.stdout)
	}
	_, effect := (&waitingRun{show: stillAfter(1), before: before, after: after}).run(t).waited(t)
	if !strings.Contains(effect, `"screen_may_be_stale":true`) || strings.Contains(effect, "no effect") {
		t.Fatalf("effect: %s", effect)
	}
}

func TestATapOnAnAnimationIsJudgedWhenItIsOver(t *testing.T) {
	// The spinner covers the tapped point (200, 400 is inside it) and nothing else changes.
	same := screenOf(map[string]float64{"Welcome": 700})
	pixels := func(later bool) func(*model.Rect) (bool, bool) {
		asked := 0
		return func(*model.Rect) (bool, bool) { asked++; return later && asked > 1, true }
	}
	over := func(last int, later bool) (waitedReply, string) {
		w := &waitingRun{show: spinning(last), before: same, after: same, pixels: pixels(later), extra: []string{}}
		run := w.runAt(t, "180", "390")
		return run.waited(t)
	}
	if _, effect := over(forever, false); !strings.Contains(effect, `"target_animating":true,`) ||
		!strings.Contains(effect, `"unjudged":"the target kept animating; the effect could not be judged from the screen"}`) ||
		strings.Contains(effect, "no effect") {
		t.Fatalf("still spinning: %s", effect)
	}
	if _, effect := over(36, true); !strings.Contains(effect, `{"screen_changed":true,`) ||
		!strings.Contains(effect, `"judged_after_animation":true}`) || strings.Contains(effect, "no effect") {
		t.Fatalf("changed under the spinner: %s", effect)
	}
	if _, effect := over(36, false); !strings.Contains(effect, `{"screen_changed":false,`) ||
		!strings.Contains(effect, `"judged_after_animation":true}`) || !strings.Contains(effect, "no effect: neither") {
		t.Fatalf("nothing under the spinner: %s", effect)
	}
}

// The glass of a tab bar, a switch or a segmented control moves once, for up to a second and a half, in a small part of the screen that
// is under the finger. It is what the tap changed, not a loop beside it, also when the app's elements say the same as before.
func TestASystemControlThatMovesOnceIsWhatTheTapChanged(t *testing.T) {
	same := screenOf(map[string]float64{"Welcome": 700})
	turned := screenOf(map[string]float64{"Welcome": 700, "On": 390})
	nothingOutside := func(region *model.Rect) (bool, bool) { return region == nil, true }
	for name, c := range map[string]struct {
		after *tap.Screen
		want  string
		scale model.TimeScale
		first int // the sample in which it begins to move
	}{
		"tab whose page looks the same": {same, `{"screen_changed":true,"tree_changed":false,`, 1, 2},
		"switch":                        {turned, `{"screen_changed":true,"tree_changed":true,`, 1, 2},
		"slow clock":                    {same, `{"screen_changed":true,"tree_changed":false,`, 4, 2},
		"app that answers late":         {same, `{"screen_changed":true,"tree_changed":false,`, 1, 10},
		"late on the slow clock":        {same, `{"screen_changed":true,"tree_changed":false,`, 4, 10},
	} {
		t.Run(name, func(t *testing.T) {
			w := &waitingRun{show: turning(c.first, c.first+1500/67), before: same, after: c.after, pixels: nothingOutside, scale: c.scale, extra: []string{}}
			reply, effect := w.runAt(t, "180", "390").waited(t)
			began := int64(c.first-2) * 67
			if !*reply.Settled || *reply.SettleMS < began+1500 || *reply.SettleMS > began+1900 || reply.Animating != nil {
				t.Fatalf("settled %v after %d ms, animating %v", *reply.Settled, *reply.SettleMS, reply.Animating)
			}
			if !strings.HasPrefix(effect, c.want) || strings.Contains(effect, `"note"`) || strings.Contains(effect, "stale") {
				t.Fatalf("effect: %s", effect)
			}
		})
	}
}

func TestATapSucceedsWhenTheTreeCannotBeRead(t *testing.T) {
	screen := button(screenOf(map[string]float64{"Welcome": 400}), "Buy", false)
	_, effect := (&waitingRun{show: stillAfter(3), after: screen}).run(t).waited(t)
	if effect != `{"screen_changed":true,"tree_changed":null,"navigated":null,"target_hittable":null,"covered":null}` {
		t.Fatalf("no tree before: %s", effect)
	}
	_, effect = (&waitingRun{show: stillAfter(3), before: screen}).run(t).waited(t)
	want := `{"screen_changed":true,"tree_changed":null,"navigated":null,"target_hittable":true,"covered":false,"target":"Buy"}`
	if effect != want {
		t.Fatalf("no tree after: %s", effect)
	}
}

func TestTapNavigatedByOnlyWithStages(t *testing.T) {
	before := screenOf(map[string]float64{"Sign Up": 700, "Log In": 800})
	after := screenOf(map[string]float64{"Email": 700, "Password": 800})
	for name, test := range map[string]struct { //nolint:govet // table order
		env    map[string]string
		after  *tap.Screen
		want   string
		absent bool
	}{
		"off":        {after: after, absent: true},
		"other":      {env: map[string]string{"FROSTLINE_STAGES": "yes"}, after: after, absent: true},
		"labels":     {env: map[string]string{"FROSTLINE_STAGES": "1"}, after: after, want: `"navigated_by":"labels"`},
		"navigation": {env: map[string]string{"FROSTLINE_STAGES": "1"}, after: screenOf(map[string]float64{"Settings": 60}), want: `"navigated_by":"navigation"`},
		"unchanged":  {env: map[string]string{"FROSTLINE_STAGES": "1"}, after: before, want: `"navigated_by":null`},
	} {
		_, effect := (&waitingRun{show: stillAfter(1), before: before, after: test.after, env: test.env}).run(t).waited(t)
		if test.absent == strings.Contains(effect, "navigated_by") || !strings.Contains(effect, test.want) {
			t.Fatalf("%s: %s", name, effect)
		}
	}
}

// The looping region is dropped from both screens. Each case changes labels on one side only inside it, and two outside it
// on the other, which is a navigation only if one of the two screens keeps its looping labels.
func TestTheLoopingRegionIsDroppedFromBothScreens(t *testing.T) {
	loop := &model.Rect{X: 0, Y: 300, Width: 402, Height: 200, Space: model.SpaceDisplay}
	inside := screenOf(map[string]float64{"Deal one": 320, "Deal two": 460, "Title": 700})
	outside := screenOf(map[string]float64{"Inbox": 600, "Compose": 800, "Title": 700})
	for name, pair := range map[string][2]*tap.Screen{"before": {inside, outside}, "after": {outside, inside}} {
		effect := &tapEffect{}
		compareScreens(effect, pair[0], pair[1], loop, false)
		if effect.Navigated == nil || *effect.Navigated {
			t.Fatalf("%s: labels from the loop counted as navigation", name)
		}
		compareScreens(effect, pair[0], pair[1], nil, false)
		if !*effect.Navigated {
			t.Fatalf("%s: the case proves nothing without a loop", name)
		}
	}
}

// The settle reports the looping region in display points and the screens are in interface points, so on a landscape scene
// the region is turned before labels are dropped. The reply's animating stays in display points, as Python's does.
func TestTheLoopingRegionIsTurnedWithALandscapeScreen(t *testing.T) {
	// The spinner's display box x 134..201, y 356..420 is x 356..420, y 201..268 on a landscape-right scene.
	landscape := func(labels ...string) *tap.Screen {
		screen := &tap.Screen{Orientation: model.LandscapeRight}
		for i, label := range labels {
			screen.Nodes = append(screen.Nodes, locator.Node{Label: label, Visible: true,
				Center: &model.Point{X: 360 + 20*float64(i), Y: 230, Space: model.SpaceInterface}})
		}
		return screen
	}
	run := &waitingRun{show: spinning(forever), before: landscape("Deal one", "Deal two"), after: landscape("Deal three", "Deal four")}
	reply, effect := run.run(t).waited(t)
	if !strings.Contains(effect, `"navigated":false`) || !slices.Equal(reply.Animating, []int64{134, 356, 67, 64}) {
		t.Fatalf("effect %s, animating %v", effect, reply.Animating)
	}
}

// A tap whose point is under a floating window (a dev overlay) says so, and by what, whether or not the screen changed: the touch
// went to the window, not to the target (DJ feedback item 20: it reported covered false, navigated true).
func TestATapUnderAFloatingWindowSaysItWasCovered(t *testing.T) {
	for name, changed := range map[string]bool{"the overlay took the tap and the tree changed": true, "the overlay took it and nothing changed": false} {
		t.Run(name, func(t *testing.T) {
			before := button(screenOf(map[string]float64{"Home": 300}), "Target", true)
			before.Elements[1].CoveredBy = "Gear"
			after := screenOf(map[string]float64{"Home": 300})
			if changed {
				after = screenOf(map[string]float64{"Gear hit": 300})
			}
			got := (&waitingRun{show: stillAfter(0), before: before, after: after}).run(t)
			var reply struct {
				Effect map[string]any `json:"effect"`
			}
			if err := json.Unmarshal([]byte(got.stdout), &reply); err != nil {
				t.Fatalf("%v: %q", err, got.stdout)
			}
			effect := reply.Effect
			note, _ := effect["note"].(string)
			if effect["covered"] != true || effect["target_hittable"] != false || effect["covered_by"] != "Gear" ||
				!strings.Contains(note, `"Gear"`) || !strings.Contains(note, "covers") && !strings.Contains(note, "covered") {
				t.Fatalf("effect %v", effect)
			}
		})
	}
}

// A tap by point answers at its first effect and hands the rest of its settle to the server; one that shows no effect within the
// first-change window has had its whole settle and answers as a tap that waited; --settle waits in the call.
func TestATapAnswersAtItsFirstEffect(t *testing.T) {
	screen := button(screenOf(map[string]float64{"Inbox": 100}), "Inbox", false)
	moved := (&waitingRun{show: stillAfter(3), before: screen, after: screen, track: true}).run(t)
	var reply struct {
		FirstEffectMS *int64 `json:"first_effect_ms"`
		waitedReply
	}
	if err := json.Unmarshal([]byte(moved.stdout), &reply); err != nil || len(moved.tails) != 1 || reply.Settled == nil ||
		*reply.Settled || reply.FirstEffectMS == nil || reply.Effect != nil {
		t.Fatalf("%v: %d tails: %s", err, len(moved.tails), moved.stdout)
	}
	for name, w := range map[string]*waitingRun{
		"no effect": {show: stillAfter(0), before: screen, after: screen, track: true},
		"--settle":  {show: stillAfter(3), before: screen, after: screen, track: true, extra: []string{"--settle"}},
	} {
		got := w.run(t)
		reply.waitedReply, reply.FirstEffectMS = waitedReply{}, nil
		if err := json.Unmarshal([]byte(got.stdout), &reply); err != nil || len(got.tails) != 0 || reply.Settled == nil ||
			!*reply.Settled || reply.Effect == nil || reply.FirstEffectMS != nil {
			t.Fatalf("%s: %v: %d tails: %s", name, err, len(got.tails), got.stdout)
		}
	}
}

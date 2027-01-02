package inputverbs_test

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/cli/argparse"
	"frostline/domain/domaintest"
	"frostline/domain/gesture"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
	"frostline/service/journal"
	"frostline/service/tap"
	inputverbs "frostline/service/verbs/input"
)

type heldKeys struct{ record []byte }

func (h *heldKeys) HeldKeys(context.Context) []byte { return h.record }
func (h *heldKeys) KeepHeldKeys(_ context.Context, record []byte) error {
	h.record = record
	return nil
}

type records struct{ kept [][]byte }

func (r *records) AppExit(context.Context) *tap.AppExit { return nil }
func (r *records) LastAction(context.Context) []byte {
	if len(r.kept) == 0 {
		return nil
	}
	return r.kept[len(r.kept)-1]
}
func (r *records) KeepAction(_ context.Context, record []byte) error {
	r.kept = append(r.kept, record)
	return nil
}

// still is a device whose screen never moves; each look takes a millisecond of the fake clock. With moves, the first two samples
// after an input show a change.
type still struct {
	*fake.Device
	clock *fake.Clock
	// baseline, when set, is told that the screen was read as an input was made ready.
	baseline func()
	moves    int
}

func (d *still) Observe(ctx context.Context, scope ports.EvidenceRequest, _ model.Budget) (model.Observation, error) {
	if err := d.clock.WaitUntil(ctx, d.clock.Now()+1e6); err != nil {
		return nil, err
	}
	if scope.After == 0 && d.baseline != nil {
		d.baseline()
	}
	at := d.clock.Now()
	evidence := model.Evidence(domaintest.Still())
	if d.moves > 0 && scope.After != 0 {
		d.moves--
		evidence = domaintest.Moved(model.Rect{X: 0, Y: 300, Width: 402, Height: 200, Space: model.SpaceDisplay})
	}
	return model.Presented{Evidence: []model.Evidence{evidence}, PresentedAt: at,
		Sample: model.SampleIdentity{Session: scope.Session, AppEpoch: scope.AppEpoch, At: at, Sequence: model.Sequence(at)}}, nil
}

type box struct { //nolint:govet // read order
	piped   io.Reader     // the caller's stdin
	pace    time.Duration // back's host time per app millisecond, when not the default 20 us
	t       *testing.T
	store   *fake.Store
	clock   *fake.Clock
	keys    heldKeys
	records records
	sent    [][]byte // the plans made ready; injected: how many of them went to the injector of a labels box
	awaits  []time.Duration
	held    *inputverbs.HeldClock
	// waiting: the frozen device still holds an input it has not played
	waiting bool
	// stretched is by how many ms the app's late reading stretched the gesture
	stretched int64
	judge     *judge
	// outdated: the device's supervisor predates "plan"
	outdated bool
	scale    model.TimeScale
	screen   model.Geometry
	opened   int
	// app is the whole screen `back` reads.
	app *appScreen
	// field is the text input `type` types into.
	field *testField
	// labels is the app `tap-label` looks at, and gesture the file `multitouch` plays.
	labels  *labelScreens
	gesture *os.File
	// verbs are the last call's: with keep, the next call is the same core's, and it still knows what the earlier ones left.
	verbs    *inputverbs.Verbs
	keep     bool
	injected int
	baseline func()
	// beforeInject is the target's step before an input, resolve the point a ref resolves to, and screenReads how often the
	// effect's screen was read.
	beforeInject func(context.Context) error
	resolve      *model.Point
	resolveErr   error
	screenReads  int
	// track makes the call one the server can follow up: the settle an input does not wait for is handed over (service.Request.Track)
	// and kept in tails, to be run by the test.
	track bool
	tails []func(context.Context) *service.Tail
	// moves makes the screen change in the first samples after an input, so a call that answers at the first effect hands its
	// settle over; once makes that change a single frame (the first sample only).
	moves, once bool
	// human asks for the text reply instead of JSON, and origin is where the call came from (the CLI when empty).
	human  bool
	origin wire.Origin
	// nudgeErr is what the device answers the second input with (back's status-bar nudge).
	nudgeErr error
	// stepper is the device's clock, which --frames steps.
	stepper ports.ClockControl
	// pictures are what the calls sent to their --out.
	pictures [][]byte
}

func newBox(t *testing.T) *box {
	t.Helper()
	return &box{t: t, store: fake.NewStore(0), clock: fake.NewClock(100), scale: 1,
		screen: model.Geometry{Width: 402, Height: 874, Orientation: model.Portrait}, judge: &judge{}}
}

type answer struct {
	reply   map[string]any
	raw     string
	outcome service.Reply
}

// run is one call as the core hands it to the handler. id names the request, so a second run with it is a repeat.
func (b *box) run(id string, argv ...string) *answer {
	t := b.t
	t.Helper()
	if len(argv) == 0 {
		t.Fatal("no command")
	}
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	parsed, err := argparse.Parse(&catalog, argv, argparse.Options{})
	if err != nil {
		t.Fatal(err)
	}
	encoded, err := json.Marshal(parsed.Args)
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.SchemaDecoder(&catalog, argv[0])(encoded)
	if err != nil {
		t.Fatal(err)
	}
	snap := domaintest.Snapshot()
	snap.TimeScale = b.scale
	if _, found, loadErr := b.store.Load(t.Context(), snap.Session.DeviceID); loadErr != nil {
		t.Fatal(loadErr)
	} else if !found {
		if swapped, swapErr := b.store.CompareAndSwap(t.Context(), nil, &snap); !swapped || swapErr != nil {
			t.Fatalf("seed device: %v, %v", swapped, swapErr)
		}
	}
	receipt := domaintest.Receipt()
	receipt.RequestID, receipt.InjectorPlan, receipt.At = model.RequestID(id), 7, b.clock.Now()+1_500_000
	receipt.StretchedMS = b.stretched
	delivered := fake.ReceiptStep{Receipt: model.DeliveredReceipt{Receipt: receipt.Receipt}}
	if b.held != nil {
		delivered.Receipt = model.QueuedReceipt(receipt)
	}
	nudged := delivered
	second := receipt
	second.RequestID = model.RequestID(id + ".nudge")
	nudged.Receipt, nudged.Err = model.QueuedReceipt(second), b.nudgeErr
	still := &still{Device: fake.NewDevice(b.clock, nil, []fake.ReceiptStep{delivered, nudged}), clock: b.clock}
	if b.moves {
		still.moves = 2
		if b.once {
			still.moves = 1
		}
	}
	var device ports.Device = still
	if b.labels != nil {
		still.baseline = func() { // with keep, the device is the first call's
			if b.baseline != nil {
				b.baseline()
			}
		}
		device = &anyRequest{still, &b.injected}
	}
	b.judge.plans = func() int { return len(b.sent) }
	screens := func(context.Context, model.DeviceID) (ports.Observer, error) {
		if b.labels != nil {
			b.labels.sent = func() int { return len(b.sent) }
			return b.labels, nil
		}
		if b.field != nil {
			return &fieldScreen{field: b.field}, nil
		}
		if b.app == nil { // a box that reads no screen: the input's background check finds nothing to read
			return nil, errNoScreen
		}
		b.app.sent = func() int { return len(b.sent) }
		return b.app, nil
	}
	fresh := inputverbs.New(tap.New(journal.New(b.store, b.clock), b.clock), func(context.Context, *service.Request) (inputverbs.Device, error) {
		b.opened++
		admitted := inputverbs.Device{Held: b.held, Waiting: b.waiting, Keys: &b.keys, Outdated: b.outdated,
			Call: tap.Call{Device: device, Owner: snap.Owner, Snapshot: snap, Budget: model.Budget{Deadline: 1e12}, Mode: model.ModeControl,
				Geometry: b.screen, Recheck: func(context.Context) error { return nil }, Records: &b.records, Render: ports.NoRender},
			Send: func(steps []byte, await time.Duration, salt []byte) (ports.Device, string) {
				b.sent, b.awaits = append(b.sent, steps), append(b.awaits, await)
				sum := sha256.Sum256(append(slices.Clone(salt), steps...))
				if b.field != nil {
					b.field.salts = append(b.field.salts, len(salt))
					return &typingDevice{still: still, field: b.field, steps: steps}, hex.EncodeToString(sum[:])
				}
				return device, hex.EncodeToString(sum[:])
			}}
		admitted.Call.BeforeInject = b.beforeInject
		if b.resolve != nil || b.resolveErr != nil {
			admitted.Call.Resolve = func(context.Context, *schema.TapArgs) (model.Point, error) {
				if b.resolveErr != nil {
					return model.Point{}, b.resolveErr
				}
				return *b.resolve, nil
			}
		}
		if b.field != nil || b.labels != nil && b.labels.app != nil {
			admitted.Call.Screen = func(context.Context, model.Point) (tap.Screen, error) {
				b.screenReads++
				return tap.Screen{}, nil
			}
		}
		return admitted, nil
	}, screens, b.judge)
	verbs := b.verbs
	if verbs == nil || !b.keep {
		verbs = fresh
	}
	b.verbs = verbs
	if b.stepper != nil {
		verbs.WithClocks(func(context.Context, model.DeviceID, ports.Waiter) (ports.ClockControl, error) { return b.stepper, nil },
			func(_ string, src io.Reader, size int64) (*os.File, error) {
				file, err := os.CreateTemp(t.TempDir(), "")
				if err == nil {
					_, err = io.CopyN(file, src, size)
				}
				if err == nil {
					_, err = file.Seek(0, io.SeekStart)
				}
				return file, err
			})
	}
	verbs.Pace(20 * time.Microsecond) // back's own waits fifty times shorter
	if b.pace != 0 {
		verbs.Pace(b.pace)
	}
	if b.field != nil {
		verbs.Virtual()
		b.field.now = verbs.Now
		verbs.WithTyping(inputverbs.Typing{Controlled: []string{"RCT"},
			Open: func(context.Context, model.DeviceID) (ports.Typist, error) { return b.field, nil }})
	}
	if b.labels != nil {
		verbs.Virtual()
		verbs.NoDisplay()
		verbs.WithLabels(b.labels, func(context.Context, model.DeviceID) float64 { return b.labels.bar })
	}
	var handler inputverbs.Handler = verbs.Swipe()
	var served service.Handler
	switch argv[0] {
	case "gesture":
		handler = verbs.Gesture()
	case "tap":
		served = verbs.LabelledTap(verbs.LongPress(func(context.Context, *service.Request) (service.Reply, error) {
			t.Fatal("a tap that is no long press and names no label reached the tap handler")
			return service.Reply{}, nil
		}))
	case "key":
		handler = verbs.Key()
	case "type":
		handler = verbs.Type()
	}
	var stdin io.Reader
	if b.field != nil {
		stdin = strings.NewReader(b.field.stdin)
	}
	if b.piped != nil {
		stdin = b.piped
	}
	var stdout bytes.Buffer
	if served == nil {
		served = verbs.Serve(handler)
	}
	output := wire.OutputJSON
	if b.human {
		output = wire.OutputHuman
	}
	call := &service.Request{Verb: wire.VerbName(argv[0]), Args: args, InputFile: b.gesture,
		Stdout: &stdout, Stderr: &stdout, Reply: wire.ReplyText, Output: output, RequestID: model.RequestID(id), Stdin: stdin,
		Env: map[string]string{}, Commit: func() error { return nil }, Track: b.tracker(),
		Artifact: func(a wire.Artifact, file *os.File) error {
			body, err := io.ReadAll(file)
			if a.Name != "out" || a.Size != int64(len(body)) {
				t.Errorf("a file of %d bytes is sent as %+v", len(body), a)
			}
			b.pictures = append(b.pictures, body)
			return err
		}}
	call.Origin = b.origin
	reply, _ := served(t.Context(), call)
	out := &answer{outcome: reply}
	out.raw = strings.TrimSpace(stdout.String())
	if out.raw == "" && out.outcome.Err != nil || b.human {
		return out // a failure the handler leaves to the pipeline, which prints its one JSON answer (service/pipeline.go answer)
	}
	if err := json.Unmarshal([]byte(out.raw), &out.reply); err != nil {
		t.Fatalf("%v: reply %q, outcome %+v %+v", argv, out.raw, out.outcome, out.outcome.Err)
	}
	return out
}

func has(t *testing.T, a *answer, want string) {
	t.Helper()
	if !strings.Contains(a.raw, want) {
		t.Fatalf("reply lacks %s: %s", want, a.raw)
	}
}

// steps lists plan i's steps as kind:usage.
func (b *box) steps(i int) []string {
	var out []string
	raw := b.sent[i]
	for at := 0; at < len(raw); at += gesture.StepSize {
		out = append(out, fmt.Sprintf("%d:%d", raw[at], uint32(raw[at+28])))
	}
	return out
}

func TestAKeyIsSentOnceAndRepliesAsPythonDoes(t *testing.T) {
	b := newBox(t)
	got := b.run("one", "key", "backspace", "--count", "2")
	has(t, got, `"ok":true,"key":"backspace","count":2,"plan":7,"injector":"done","effect":{"screen_changed":false`)
	has(t, got, `"note":"no effect: neither the screen nor the tree changed"`)
	has(t, got, `"time":{"base":"app","durations":{"settle_timeout":{"given":"5.0","app_ms":5000,"wall_ms":5000}},"scale":1}`)
	if got.outcome.Code != 0 || !got.outcome.Started || len(b.sent) != 1 || strings.Join(b.steps(0), " ") != "5:42 6:42 5:42 6:42" {
		t.Fatalf("outcome %+v, plans %d %v", got.outcome, len(b.sent), b.steps(0))
	}
	if len(b.records.kept) != 1 || !strings.Contains(string(b.records.kept[0]), `"target": null, "kind": "key"`) {
		t.Fatalf("last action %s", b.records.kept)
	}
	// The same request id again: the stored receipt answers, and the device is not asked a second time (its one scripted
	// receipt is gone, so a second injection would not be "done").
	again := b.run("one", "key", "backspace", "--count", "2")
	has(t, again, `"plan":7,"injector":"done"`)
	// The same id for other input is refused with nothing sent.
	if other := b.run("one", "key", "return"); other.outcome.Code == 0 || !strings.Contains(other.outcome.Err.Message, "another operation") {
		t.Fatalf("another input under a used id: %+v", other.outcome)
	}
}

func TestAnOptionOnlyThePythonVerbHadIsRefusedBeforeTheDevice(t *testing.T) {
	for _, argv := range [][]string{
		{"swipe", "200", "700", "200", "300", "--only", "buttons"},
		{"swipe", "200", "700", "200", "300", "--keep-target", "Done"},
		{"key", "return", "--verify-settle"},
		{"key", "return", "--surprise-key", "k"},
	} {
		b := newBox(t)
		got := b.run("r", argv...)
		if got.outcome.Code != 2 || b.opened != 0 || got.reply["error"] != "usage" || !strings.Contains(got.raw, "is not available") {
			t.Fatalf("%v: opened %d, %+v %s", argv, b.opened, got.outcome, got.raw)
		}
	}
}

func TestUsageErrorsComeBeforeTheDevice(t *testing.T) {
	for want, argv := range map[string][]string{
		"swipe takes X1 Y1 X2 Y2":                                                     {"swipe", "200", "700"},
		"--toward goes through the middle of the screen by itself":                    {"swipe", "--toward", "up", "--curve", "ease"},
		"no points, duration, curve or hold with it":                                  {"swipe", "200", "700", "200", "300", "--toward", "up"},
		"by itself: no points, duration, curve or hold":                               {"swipe", "--toward", "up", "--after", "1s"},
		"the middle of the screen by itself: no points":                               {"swipe", "--toward", "up", "--hold-ms", "500"},
		"the screen by itself: no points, duration":                                   {"swipe", "300", "--toward", "up"},
		"--after goes with --hold-ms":                                                 {"swipe", "1", "2", "3", "4", "--after", "1s"},
		"a drag after --hold-ms moves at constant speed: no --curve":                  {"swipe", "1", "2", "3", "4", "--hold-ms", "1000", "--curve", "pan"},
		"gesture drag takes X1 Y1 X2 Y2":                                              {"gesture", "drag", "1", "2", "3"},
		"gesture multitouch takes PATHS.json":                                         {"gesture", "multitouch"},
		"key back takes no --count":                                                   {"key", "back", "--count", "2"},
		"swipe duration must be 16 ms..60 s of app time; '64000' is 64 s of app time": {"swipe", "1", "2", "3", "4", "64000"},
		"key needs NAME (or --timeline)":                                              {"key"},
		"--timeline replaces NAME, --down and --up":                                   {"key", "a", "--timeline", "a@0-10"},
		"--down/--up take no --count or --hold-ms":                                    {"key", "a", "--down", "--hold-ms", "1000"},
		"unknown key 'volumeup'":                                                      {"key", "volumeup"},
		"--count takes 1..4096 for a":                                                 {"key", "a", "--count", "100000000"},
	} {
		b := newBox(t)
		got := b.run("r", argv...)
		if got.outcome.Code != 2 || b.opened != 0 || !strings.Contains(got.raw, want) {
			t.Errorf("%v: opened %d, want %q: %s", argv, b.opened, want, got.raw)
		}
	}
}

func TestASwipeAtATimeScaleCarriesAppTimeAndTheHostWaitsForAllOfIt(t *testing.T) {
	b := newBox(t)
	b.scale = 16
	b.track, b.moves = true, true
	got := b.run("s", "swipe", "200", "600", "200", "300", "wall:64s")
	has(t, got, `"ok":true,"from":[200.0,600.0],"to":[200.0,300.0],"duration_ms":4000,"ease":"linear","kick":{"pt":16,"ms":100},"plan":7`)
	has(t, got, `"swipe_duration":{"given":"wall:64s","app_ms":4000,"wall_ms":64000}`)
	has(t, got, `"time_scale":16`)
	if strings.Contains(got.raw, `"effect"`) || b.awaits[0] < 64*time.Second {
		t.Fatalf("await %s: %s", b.awaits[0], got.raw)
	}
}

// The app read the touches late and the gesture waited for it: the answer says by how much, and says nothing when it did not.
func TestAGestureThatWasStretchedSaysSo(t *testing.T) {
	for name, argv := range map[string][]string{
		"swipe": {"swipe", "200", "600", "200", "300", "400"},
		"drag":  {"swipe", "200", "600", "200", "300", "400", "--hold-ms", "300"},
	} {
		b := newBox(t)
		if got := b.run(name, argv...); strings.Contains(got.raw, "stretched") {
			t.Fatalf("%s: %s", name, got.raw)
		}
		late := newBox(t)
		late.stretched = 320
		has(t, late.run(name, argv...), `"injector":"done","stretched_ms":320`)
	}
}

// The finger goes the way that the word says, through the middle of the screen, and stays clear of the edges: 402 x 874 upright, 874 x 402 on
// its side. It slows to a stop, so that a list moves as far as the finger does.
func TestASwipeTowardASide(t *testing.T) {
	for toward, want := range map[string][2]string{
		"up":    {`"from":[201.0,699.0],"to":[201.0,175.0]`, `"from":[437.0,322.0],"to":[437.0,80.0]`},
		"down":  {`"from":[201.0,175.0],"to":[201.0,699.0]`, `"from":[437.0,80.0],"to":[437.0,322.0]`},
		"left":  {`"from":[322.0,437.0],"to":[80.0,437.0]`, `"from":[699.0,201.0],"to":[175.0,201.0]`},
		"right": {`"from":[80.0,437.0],"to":[322.0,437.0]`, `"from":[175.0,201.0],"to":[699.0,201.0]`},
	} {
		for i, orientation := range []model.Orientation{model.Portrait, model.LandscapeRight} {
			b := newBox(t)
			b.screen.Orientation = orientation
			got := b.run("s", "swipe", "--toward", toward)
			if len(b.sent) != 1 || !strings.Contains(got.raw, want[i]) || !strings.Contains(got.raw, `"duration_ms":500,"ease":"ease-out"`) {
				t.Errorf("%s at orientation %v: %d plans, %s", toward, orientation, len(b.sent), got.raw)
			}
		}
	}
	b := newBox(t)
	if got := b.run("s", "swipe", "--toward", "up", "--fingers", "2"); len(b.sent) != 1 || !strings.Contains(got.raw, `"fingers":2`) {
		t.Errorf("two fingers: %s", got.raw)
	}
}

// MEASURED 2026-12-25 on a phone: with the keyboard up the finger came down on its keys at 699 and nothing moved. The swipe stays above it.
func TestASwipeTowardASideStaysAboveTheKeyboard(t *testing.T) {
	view := func(class string, y, height float64) observe.Node {
		node := pt(1, "", class, 201, y+height/2)
		node.Frame = []float64{0, y, 402, height}
		return node
	}
	keyboard := view("UIKeyboardLayout", 583, 233)
	for name, c := range map[string]struct {
		want  string
		nodes []observe.Node
	}{
		"up, over the keyboard":             {`"from":[201.0,431.0],"to":[201.0,108.0]`, []observe.Node{view("UIInputSetHostView", 539, 335), keyboard}},
		"no keyboard":                       {`"from":[201.0,699.0],"to":[201.0,175.0]`, []observe.Node{view("UIScrollView", 539, 335)}},
		"one that is hidden under the edge": {`"from":[201.0,699.0],"to":[201.0,175.0]`, []observe.Node{view("UIInputSetHostView", 874, 335)}},
		"an empty host":                     {`"from":[201.0,699.0],"to":[201.0,175.0]`, []observe.Node{view("UIInputSetHostView", 0, 874), view("UIInputSetHostView", 0, 100)}},
	} {
		b, _ := labelBox(t, c.nodes)
		if got := b.run("s", "swipe", "--toward", "up"); len(b.sent) != 1 || !strings.Contains(got.raw, c.want) {
			t.Errorf("%s: %s", name, got.raw)
		}
	}
	b, _ := labelBox(t, []observe.Node{view("UIInputSetHostView", 539, 335)})
	if got := b.run("s", "swipe", "--toward", "left"); !strings.Contains(got.raw, `"from":[322.0,270.0],"to":[80.0,270.0]`) {
		t.Errorf("left: %s", got.raw)
	}
	if got := b.run("t", "swipe", "200", "700", "200", "300"); !strings.Contains(got.raw, `"from":[200.0,700.0],"to":[200.0,300.0]`) {
		t.Errorf("points stay as they were given: %s", got.raw)
	}
}

func TestASwipeThatStartsOffTheScreenIsRefusedWithThePointsItProbablyMeant(t *testing.T) {
	b := newBox(t)
	got := b.run("s", "swipe", "600", "2100", "600", "900")
	has(t, got, `point 600,2100 is outside the 402x874 screen (points, not pixels): these look like pixels of a 3x picture; in points they are 200 700 200 300`)
	has(t, got, `"next":"frostline swipe 200 700 200 300","hint":"the pixels divided by 3; look gives points"`)
	if got.outcome.Code != 2 || len(b.sent) != 0 {
		t.Fatalf("outcome %+v, %d plans", got.outcome, len(b.sent))
	}
}

func TestALandscapeSwipeIsSentInDisplayPoints(t *testing.T) {
	b := newBox(t)
	b.screen.Orientation = model.LandscapeRight
	got := b.run("s", "swipe", "700", "200", "100", "200")
	has(t, got, `"from":[700.0,200.0],"to":[100.0,200.0]`)
	want := gesture.Encode(mustPlan(t, gesture.Swipe{X0: 202, Y0: 700, X1: 202, Y1: 100, MS: 300}))
	if !bytes.Equal(b.sent[0], want) {
		t.Fatalf("plan was not turned onto the display")
	}
}

func mustPlan(t *testing.T, swipe gesture.Swipe) []gesture.Step {
	t.Helper()
	steps, err := swipe.Plan()
	if err != nil {
		t.Fatal(err)
	}
	return steps
}

func TestAHeldDragThatChangesNothingSaysSoAsASwipe(t *testing.T) {
	b := newBox(t)
	got := b.run("d", "swipe", "200", "600", "200", "500", "400", "--hold-ms", "300")
	has(t, got, `no movement recognised: the screen did not change. A drag that starts slowly is read as a long press (this one was sent without the start kick)`)
}

func TestAFrozenDeviceHoldsOneInputAtATime(t *testing.T) {
	b := newBox(t)
	b.held = &inputverbs.HeldClock{ID: "frz1", State: "frozen", Step: json.RawMessage("-1")}
	first := b.run("one", "swipe", "200", "600", "200", "300")
	has(t, first, `"injector":"queued"`)
	// the frozen device has not played it yet: a second input is refused before anything is sent
	b.waiting = true
	for _, argv := range [][]string{{"swipe", "200", "600", "200", "300"}, {"key", "return"}, {"swipe", "200", "600", "200", "500", "400", "--hold-ms", "300"}} {
		got := b.run("two-"+argv[0]+argv[len(argv)-1], argv...)
		has(t, got, `"ok":false`)
		has(t, got, `"error":"busy"`)
		has(t, got, "a frozen device takes one input at a time (nothing was sent)")
		has(t, got, "frame step 60")
		has(t, got, "frame resume")
		has(t, got, `"why":"frozen"`)
	}
	if len(b.sent) != 1 {
		t.Fatalf("%d plans reached the device", len(b.sent))
	}
	// the held call itself, repeated, is the journal's to answer: it was sent
	again := b.run("one", "swipe", "200", "600", "200", "300")
	has(t, again, `"ok":true`)
}

func TestAHeldClockQueuesTheKeysWithoutReadingTheScreen(t *testing.T) {
	b := newBox(t)
	b.held = &inputverbs.HeldClock{ID: "take-1", State: "paused", Step: json.RawMessage("3")}
	got := b.run("q", "key", "return")
	has(t, got, `"ok":true,"key":"return","count":1,"plan":7,"injector":"queued"`)
	has(t, got, `"frame_step":{"step":3,"id":"take-1","state":"paused"}`)
	if b.awaits[0] != 0 || strings.Contains(got.raw, `"effect"`) || len(b.records.kept) != 0 {
		t.Fatalf("await %s: %s", b.awaits[0], got.raw)
	}
}

func TestHeldKeysGoDownAndComeUpInOrder(t *testing.T) {
	b := newBox(t)
	has(t, b.run("1", "key", "--down", "ctrl+left"), `"key":"ctrl+left","state":"down","held":["ctrl","left"]`)
	if string(b.keys.record) != `{"ctrl": 224, "left": 80}` {
		t.Fatalf("record %s", b.keys.record)
	}
	has(t, b.run("2", "key", "a", "--hold-ms", "100"), `"hold_ms":100,"plan":7,"injector":"done","held":["ctrl","left"]`)
	has(t, b.run("3", "key", "--up", "all"), `"key":"ctrl+left","state":"up","held":[]`)
	if got := strings.Join(b.steps(2), " "); got != "6:80 6:224" || string(b.keys.record) != `{}` {
		t.Fatalf("release %s, record %s", got, b.keys.record)
	}
	has(t, b.run("4", "key", "--up", "all"), `"ok":true,"released":[],"held":[]`)
	if len(b.sent) != 3 {
		t.Fatalf("nothing held still sent a plan: %d", len(b.sent))
	}
}

func TestATimelineAndAHeldDragReplyAsPythonDoes(t *testing.T) {
	b := newBox(t)
	has(t, b.run("t", "key", "--timeline", "up@0-3000,left@1000-1800"), `"ok":true,"timeline":[{"key":"up","from_ms":0,"to_ms":3000},{"key":"left","from_ms":1000,"to_ms":1800}],"total_ms":3000`)
	has(t, b.run("d", "swipe", "105", "165", "186", "110", "500", "--hold-ms", "300", "--after", "1s"), `"ok":true,"from":[105.0,165.0],"to":[186.0,110.0],"hold_ms":300,"after_ms":1000,"duration_ms":1800.0,"frames":`)
	want, err := gesture.PlanDrag(gesture.DragPath(105, 165, 186, 110, 300, 500, 1000), 402, 874)
	if err != nil || !bytes.Equal(b.sent[len(b.sent)-1], gesture.Encode(gesture.Rested(want))) {
		t.Fatalf("a finger that is kept there before it lifts is not seen to rest: %v", err)
	}
}

// tracker is the call's Track: nil unless the test asked for a call the server can follow up.
func (b *box) tracker() func(func(context.Context) *service.Tail) {
	if !b.track {
		return nil
	}
	return func(run func(context.Context) *service.Tail) { b.tails = append(b.tails, run) }
}

var errNoScreen = errors.New("this box reads no screen")

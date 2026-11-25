package service

import (
	"bytes"
	"context"
	"encoding/json"
	"path/filepath"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/cli/argparse"
	"frostline/domain/domaintest"
	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/settle"
	"frostline/parity"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service/journal"
	"frostline/service/tap"
)

// settleScript is a device whose settle evidence is scripted. Each Observe takes one millisecond of the fake clock and is
// stamped with the clock's time, so a script says only what each sample shows and never has to guess the wait's schedule.
type settleScript struct {
	*fake.Device
	clock *fake.Clock
	show  func(sample int) model.Evidence
	log   *[]string
	count int
}

func (d *settleScript) Observe(ctx context.Context, scope ports.EvidenceRequest, _ model.Budget) (model.Observation, error) {
	if err := d.clock.WaitUntil(ctx, d.clock.Now()+1e6); err != nil {
		return nil, err
	}
	at := d.clock.Now()
	d.count++
	*d.log = append(*d.log, "observe")
	return model.Presented{Evidence: []model.Evidence{d.show(d.count)}, PresentedAt: at,
		Sample: model.SampleIdentity{Session: scope.Session, AppEpoch: scope.AppEpoch, At: at, Sequence: model.Sequence(at)}}, nil
}

func movedIn(y, height int64) model.Evidence {
	return domaintest.Moved(model.Rect{X: 0, Y: y, Width: 402, Height: height, Space: model.SpaceDisplay})
}

// stillAfter moves in the banner for the first moving samples and is still afterwards.
func stillAfter(moving int) func(int) model.Evidence {
	return func(sample int) model.Evidence {
		if sample <= moving {
			return movedIn(300, 200)
		}
		return domaintest.Still()
	}
}

func screenOf(labels map[string]float64) []locator.Node {
	var nodes []locator.Node
	for label, y := range labels {
		nodes = append(nodes, locator.Node{Label: label, Visible: true, Center: &model.Point{X: 200, Y: y, Space: model.SpaceDisplay}})
	}
	return nodes
}

type settleRun struct { //nolint:govet // read order
	reply  Outcome
	stdout string
	log    []string
}

// waitingTap runs `tap 200 500 --verify-settle` against the scripted device: the screen is before until the input and after
// from then on.
func waitingTap(t *testing.T, show func(int) model.Evidence, before, after []locator.Node, env map[string]string,
	loop ...*settle.LoopPolicy) *settleRun {
	t.Helper()
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	var recorded parity.Case
	decodeTapFixture(t, filepath.Join("..", "parity", "corpus", "tap", "default", "case.json"), &recorded)
	parsed, err := argparse.Parse(&catalog, []string{"tap", "200", "500", "--verify-settle"}, argparse.Options{})
	if err != nil {
		t.Fatal(err)
	}
	encoded, err := json.Marshal(parsed.Args)
	if err != nil {
		t.Fatal(err)
	}
	args, err := SchemaDecoder(&catalog, "tap")(encoded)
	if err != nil {
		t.Fatal(err)
	}
	snap := domaintest.Snapshot()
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
		show: show, log: &run.log}
	verifies := 0
	verify := func(context.Context) (tap.Verification, error) { //nolint:unparam // the signature is tap.Call.Verify
		run.log = append(run.log, "verify")
		verifies++
		if verifies == 1 {
			return tap.Verification{Nodes: before}, nil
		}
		return tap.Verification{Nodes: after, Tree: [32]byte{1}, Pixels: [32]byte{1}}, nil
	}
	handler := TapHandler(tap.New(journal.New(store, clock), clock), func(context.Context, *Call) (tap.Call, error) {
		var policy *settle.LoopPolicy
		if len(loop) != 0 {
			policy = loop[0]
		}
		return tap.Call{Loop: policy, Owner: snap.Owner, Device: device, Snapshot: snap, Budget: model.Budget{Deadline: 1e12},
			Mode: model.ModeControl, Geometry: model.Geometry{Width: 402, Height: 874, Orientation: model.Portrait},
			Recheck: func(context.Context) error { return nil }, Verify: verify, Render: ports.NoRender,
			Hold: func() func() {
				run.log = append(run.log, "hold")
				return func() { run.log = append(run.log, "release") }
			}}, nil
	})
	var stdout, stderr bytes.Buffer
	run.reply = handler(t.Context(), &Call{Args: args, Env: env, Stdout: &stdout, Stderr: &stderr, Reply: wire.ReplyText,
		Output: wire.OutputJSON, RequestID: receipt.RequestID, Device: wire.DeviceID(recorded.Argv[1])})
	run.stdout = stdout.String()
	return run
}

func (r *settleRun) effect(t *testing.T) (settled bool, effect string) {
	t.Helper()
	var reply struct {
		Settled *bool           `json:"settled"`
		Effect  json.RawMessage `json:"effect"`
	}
	if r.reply.Code != 0 || json.Unmarshal([]byte(r.stdout), &reply) != nil || reply.Settled == nil {
		t.Fatalf("tap: %+v, %q", r.reply, r.stdout)
	}
	return *reply.Settled, string(reply.Effect)
}

func TestWaitingTapHoldsUntilTheReplyIsBuilt(t *testing.T) {
	nodes := screenOf(map[string]float64{"Welcome": 400})
	run := waitingTap(t, stillAfter(2), nodes, nodes, nil)
	if settled, _ := run.effect(t); !settled {
		t.Fatalf("the screen went still and the tap did not settle: %s", run.stdout)
	}
	log := strings.Join(run.log, " ")
	// The hold covers the whole wait: it starts before the first read of the screen and ends after the last one.
	if !strings.HasPrefix(log, "hold verify observe observe ") || !strings.HasSuffix(log, " observe verify release") {
		t.Fatalf("order: %s", log)
	}
	if strings.Count(log, "hold") != 1 || strings.Count(log, "release") != 1 {
		t.Fatalf("the hold was not started and ended once: %s", log)
	}
}

func TestNavigatedIgnoresTheRegionStillMoving(t *testing.T) {
	// A banner between y 300 and 500 rewrites its labels. "Title" sits outside it.
	before := screenOf(map[string]float64{"Deal one": 320, "Deal two": 460, "Title": 700})
	after := screenOf(map[string]float64{"Deal three": 320, "Deal four": 460, "Title": 700})
	moved := screenOf(map[string]float64{"Inbox": 700, "Compose": 800, "Deal four": 460})
	was := screenOf(map[string]float64{"Sign Up": 700, "Log In": 800, "Deal two": 460})
	forever := func(int) model.Evidence { return movedIn(300, 200) }

	settled, effect := waitingTap(t, forever, before, after, nil).effect(t)
	if settled || !strings.Contains(effect, `"navigated":false`) {
		t.Fatalf("a banner that never stops counted as navigation: settled %v, %s", settled, effect)
	}
	settled, effect = waitingTap(t, forever, was, moved, nil).effect(t)
	if settled || !strings.Contains(effect, `"navigated":true`) {
		t.Fatalf("labels outside the moving region did not count: settled %v, %s", settled, effect)
	}
	// The same banner that stops moving is a finished transition, so its labels count.
	settled, effect = waitingTap(t, stillAfter(3), before, after, nil).effect(t)
	if !settled || !strings.Contains(effect, `"navigated":true`) {
		t.Fatalf("a settled screen ignored a region: settled %v, %s", settled, effect)
	}
	// A settle that accepts the banner as a loop reports its region, and the labels there are ignored too. The shipped Go tap
	// sets no loop policy yet.
	loop := &settle.LoopPolicy{MaxShare: 0.5, Hold: 8e9}
	settled, effect = waitingTap(t, forever, before, after, nil, loop).effect(t)
	if !settled || !strings.Contains(effect, `"navigated":false`) {
		t.Fatalf("an accepted loop's labels counted as navigation: settled %v, %s", settled, effect)
	}
	// Movement older than a second before the end is not "still moving": the banner stops, then something else moves.
	late := func(sample int) model.Evidence {
		if sample <= 3 {
			return movedIn(300, 200)
		}
		return movedIn(0, 40)
	}
	if _, effect = waitingTap(t, late, before, after, nil).effect(t); !strings.Contains(effect, `"navigated":true`) {
		t.Fatalf("old movement was still ignored: %s", effect)
	}
}

func TestTapNavigatedByOnlyWithStages(t *testing.T) {
	before := screenOf(map[string]float64{"Sign Up": 700, "Log In": 800})
	after := screenOf(map[string]float64{"Email": 700, "Password": 800})
	for name, test := range map[string]struct { //nolint:govet // table order
		env    map[string]string
		after  []locator.Node
		want   string
		absent bool
	}{
		"off":        {after: after, absent: true},
		"other":      {env: map[string]string{"FROSTLINE_STAGES": "yes"}, after: after, absent: true},
		"labels":     {env: map[string]string{"FROSTLINE_STAGES": "1"}, after: after, want: `"navigated":true,"navigated_by":"labels"}`},
		"navigation": {env: map[string]string{"FROSTLINE_STAGES": "1"}, after: screenOf(map[string]float64{"Settings": 60}), want: `"navigated_by":"navigation"}`},
		"unchanged":  {env: map[string]string{"FROSTLINE_STAGES": "1"}, after: before, want: `"navigated":false,"navigated_by":null}`},
	} {
		_, effect := waitingTap(t, stillAfter(1), before, test.after, test.env).effect(t)
		if test.absent == strings.Contains(effect, "navigated_by") || !strings.Contains(effect, test.want) {
			t.Fatalf("%s: %s", name, effect)
		}
	}
}

// The moving region is dropped from both screens. In each case two labels change outside it on one side only while two
// appear on the other side inside it, which is navigation only if one of the two screens keeps its labels in the region.
func TestTheMovingRegionIsDroppedFromBothScreens(t *testing.T) {
	withButtons := screenOf(map[string]float64{"Title": 700, "Sign Up": 780, "Log In": 840})
	withBanner := screenOf(map[string]float64{"Title": 700, "Deal one": 320, "Deal two": 460})
	banner := func(int) model.Evidence { return movedIn(300, 200) }
	for name, pair := range map[string][2][]locator.Node{
		"the buttons vanish as the banner fills":   {withButtons, withBanner},
		"the buttons appear as the banner empties": {withBanner, withButtons},
	} {
		settled, effect := waitingTap(t, banner, pair[0], pair[1], nil).effect(t)
		if settled || !strings.Contains(effect, `"navigated":false`) {
			t.Fatalf("%s: settled %v, %s", name, settled, effect)
		}
	}
}

package inputverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/cli/argparse"
	"frostline/domain/domaintest"
	"frostline/domain/model"
	"frostline/parity"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
	"frostline/service/journal"
	"frostline/service/tap"
)

func TestCoordinateTapCorpus(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	var masks []parity.Mask
	decodeTapFixture(t, filepath.Join("..", "..", "..", "parity", "masks", "tap.json"), &masks)
	masks = append(masks, parity.Mask{Stream: "json-drop", Pattern: "next,hint,or",
		Reason: "The recordings are from before a next step was one command beside its words; testdata/failure_golden.json holds those."})
	for _, name := range []string{"default", "json", "hold", "missing-aim", "no-session", "invalid", "outside-screen", "hard-deadline", "legacy-wait", "step"} {
		t.Run(name, func(t *testing.T) {
			var recorded parity.Case
			decodeTapFixture(t, filepath.Join("..", "..", "..", "parity", "corpus", "tap", name, "case.json"), &recorded)
			diffs, err := parity.Replay(&recorded, masks, func(input *parity.Case) (*parity.Result, error) {
				return replayCoordinateTap(t, &catalog, input), nil
			})
			if err != nil || len(diffs) != 0 {
				t.Fatalf("corpus differences %v, %v", diffs, err)
			}
		})
	}
}

// decodeJSONFile reads a checked-in JSON fixture into target.
func decodeJSONFile(t *testing.T, path string, target any) {
	t.Helper()
	data, err := os.ReadFile(path) //nolint:gosec // a checked-in fixture
	if err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(data, target); err != nil {
		t.Fatal(err)
	}
}

func decodeTapFixture[T parity.Case | []parity.Mask](t *testing.T, path string, target *T) {
	t.Helper()
	decodeJSONFile(t, path, target)
}

func traceTapPlan(t *testing.T, trace json.RawMessage) model.PlanID {
	t.Helper()
	var evidence struct {
		Changed map[string][]byte
	}
	if err := json.Unmarshal(trace, &evidence); err != nil {
		t.Fatal(err)
	}
	for name := range evidence.Changed {
		if number, ok := strings.CutPrefix(name, "frostline-plan-result-"); ok {
			plan, err := strconv.ParseInt(strings.TrimSuffix(number, ".json"), 10, 64)
			if err != nil {
				t.Fatal(err)
			}
			return model.PlanID(plan)
		}
	}
	t.Fatal("tap trace has no plan receipt")
	return 0
}

func replayCoordinateTap(t *testing.T, catalog *schema.Catalog, input *parity.Case) *parity.Result {
	t.Helper()
	parsed, err := argparse.Parse(catalog, input.Argv[2:], argparse.Options{})
	if err != nil {
		t.Fatal(err)
	}
	encoded, err := json.Marshal(parsed.Args)
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.SchemaDecoder(catalog, "tap")(encoded)
	if err != nil {
		t.Fatal(err)
	}
	ctx := t.Context()
	snap := domaintest.Snapshot()
	store := fake.NewStore(0)
	if swapped, err := store.CompareAndSwap(ctx, nil, &snap); !swapped || err != nil {
		t.Fatalf("seed device: %v, %v", swapped, err)
	}
	clock := fake.NewClock(100)
	receipt := domaintest.Receipt()
	wantsInjection := false
	switch input.Name {
	case "default", "json", "hold", "hard-deadline", "legacy-wait", "step":
		wantsInjection = true
	}
	if wantsInjection {
		receipt.InjectorPlan = traceTapPlan(t, input.Trace)
	}
	receipt.At = 1_500_000 // after the baseline read, before the first settle sample
	// The screen moves at once: the tap answers at its first effect, as the recordings answered at delivery.
	device := &settleScript{Device: fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: receipt}}), clock: clock,
		show: stillAfter(3), log: &[]string{}}
	handler := TapHandler(tap.New(journal.New(store, clock), clock), func(_ context.Context, call *service.Request) (tap.Call, error) {
		if input.Name == "no-session" || input.Name == "invalid" {
			return tap.Call{}, &TapNoSession{Device: model.DeviceID(call.Device)}
		}
		return tap.Call{Owner: snap.Owner, Device: device, Snapshot: snap, Budget: model.Budget{Deadline: 1e12},
			Mode: model.ModeControl, Geometry: model.Geometry{Width: 402, Height: 874, Orientation: model.Portrait},
			Recheck: func(context.Context) error { return nil }, Render: ports.NoRender}, nil
	})
	var stdout, stderr bytes.Buffer
	output := wire.OutputHuman
	if parsed.JSON || !input.TTY { // as the front picks it: piped (the corpus was recorded without a terminal) is JSON
		output = wire.OutputJSON
	}
	reply, _ := handler(ctx, &service.Request{Args: args, Stdout: &stdout, Stderr: &stderr, Reply: wire.ReplyText,
		Output: output, RequestID: receipt.RequestID, Device: wire.DeviceID(input.Argv[1]),
		Track: func(func(context.Context) *service.Tail) {}})
	injections := device.Injections()
	if len(injections) > 1 || (len(injections) == 1) != wantsInjection {
		t.Fatalf("got %d injections and %+v", len(injections), reply)
	}
	if input.Name == "hold" && injections[0].Plan.Hold != 100 {
		t.Fatalf("hold: %d", injections[0].Plan.Hold)
	}
	observed := make([]parity.Receipt, 0, len(injections))
	if wantsInjection {
		observed = append(observed, parity.Receipt{Status: "done"})
	}
	return &parity.Result{Stdout: stdout.Bytes(), Stderr: stderr.Bytes(), Exit: reply.Code, Scratch: t.TempDir(),
		Receipts: observed}
}

// TestTapReportsStagesAndReleases checks the stage split the call reports (lab 4 11-25, soak tap p95) and that the target's hold is
// released once, on the success path.
// holdRun runs the recorded default tap with the given argument tail through a handler whose resolver is resolve,
// and counts how often the CPU hold was started and ended.
func holdRun(t *testing.T, tail []string, resolve func(context.Context, *schema.TapArgs) (model.Point, error), injectErr error) (reply service.Reply, stages map[string]int64, started, released int) {
	t.Helper()
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	var recorded parity.Case
	decodeTapFixture(t, filepath.Join("..", "..", "..", "parity", "corpus", "tap", "default", "case.json"), &recorded)
	parsed, err := argparse.Parse(&catalog, append([]string{"tap"}, tail...), argparse.Options{})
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
	store := fake.NewStore(0)
	if swapped, err := store.CompareAndSwap(t.Context(), nil, &snap); !swapped || err != nil {
		t.Fatalf("seed device: %v, %v", swapped, err)
	}
	clock := fake.NewClock(100)
	receipt := domaintest.Receipt()
	receipt.InjectorPlan = traceTapPlan(t, recorded.Trace)
	device := fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: receipt, Err: injectErr}})
	handler := TapHandler(tap.New(journal.New(store, clock), clock), func(context.Context, *service.Request) (tap.Call, error) {
		return tap.Call{Owner: snap.Owner, Device: device, Snapshot: snap, Budget: domaintest.Budget(), Mode: model.ModeControl,
			Geometry: model.Geometry{Width: 402, Height: 874, Orientation: model.Portrait},
			Recheck:  func(context.Context) error { return nil }, Resolve: resolve, Render: ports.NoRender,
			Hold: func() func() { started++; return func() { released++ } }}, nil
	})
	var stdout, stderr bytes.Buffer
	call := &service.Request{Args: args, Stdout: &stdout, Stderr: &stderr, Reply: wire.ReplyText, Stages: &service.Stages{},
		Output: wire.OutputJSON, RequestID: receipt.RequestID, Device: wire.DeviceID(recorded.Argv[1])}
	reply, _ = handler(t.Context(), call)
	return reply, call.Stages.Snapshot(), started, released
}

func TestTapReportsStages(t *testing.T) {
	reply, stages, started, released := holdRun(t, []string{"200", "500"}, nil, nil)
	if reply.Code != 0 {
		t.Fatalf("tap failed: %+v", reply)
	}
	for _, stage := range []string{"target", "ready", "inject", "settle", "journal"} {
		if _, ok := stages[stage]; !ok {
			t.Fatalf("stage %q missing from %v", stage, stages)
		}
		if stages[stage] < 0 {
			t.Fatalf("stage %q is negative: %d", stage, stages[stage])
		}
	}
	if late, ok := stages["late_draw"]; ok {
		t.Fatalf("a tap whose screen drew in time has a late_draw stage: %d", late)
	}
	// A tap that waits for the screen holds the CPU once, and lets it go.
	if started != 1 || released != 1 {
		t.Fatalf("a tap that waits held the CPU: started %d, released %d", started, released)
	}
}

func TestTapHoldNotStartedWhenTheTargetDoesNotResolve(t *testing.T) {
	resolve := func(context.Context, *schema.TapArgs) (model.Point, error) {
		return model.Point{}, &model.InvalidValue{Field: "text"}
	}
	reply, _, started, released := holdRun(t, []string{"--text", "Nowhere"}, resolve, nil)
	if reply.Code == 0 {
		t.Fatalf("an unresolved target succeeded: %+v", reply)
	}
	if started != 0 || released != 0 {
		t.Fatalf("hold started %d, released %d with no target", started, released)
	}
}

func TestTapHoldEndsWhenTheInjectionFails(t *testing.T) {
	reply, _, started, released := holdRun(t, []string{"200", "500"}, nil, errors.New("injector down"))
	if reply.Code == 0 {
		t.Fatalf("a failed injection reported success: %+v", reply)
	}
	if started != 1 || released != 1 {
		t.Fatalf("hold started %d, released %d on the error path, want once each", started, released)
	}
}

func TestReadyReply(t *testing.T) {
	if r, said := readyReply(nil); r != nil || !said.IsZero() {
		t.Fatalf("no wait reported: %+v, %+v", r, said)
	}
	if r, said := readyReply(&tap.Ready{}); r != nil || !said.IsZero() {
		t.Fatalf("a tap that did not wait reported: %+v, %+v", r, said)
	}
	r, said := readyReply(&tap.Ready{Waited: true, Quiet: true, WaitMS: 420, LastPresent: 90 * time.Millisecond})
	if r == nil || !r.Waited || !r.Quiet || r.WaitS != 0.42 || r.LastPresent == nil || *r.LastPresent != 0.09 || !said.IsZero() {
		t.Fatalf("quiet wait: %+v, %+v", r, said)
	}
	r, said = readyReply(&tap.Ready{Waited: true, Quiet: false, WaitMS: 2000, LastPresent: -1})
	if r == nil || r.Quiet || r.LastPresent != nil || said.Next != "" || !strings.Contains(said.Hint, "FROSTLINE_TAP_READY=0") {
		t.Fatalf("screen never quiet: %+v, %+v", r, said)
	}
	raw, err := json.Marshal(r)
	if err != nil || !strings.Contains(string(raw), `"waited":true`) || !strings.Contains(string(raw), `"wait_s":2`) {
		t.Fatalf("encoded %s, %v", raw, err)
	}
}

func TestTapEffectKeyOrder(t *testing.T) {
	yes, no := true, false
	raw, err := json.Marshal(tapEffect{ScreenChanged: true, TreeChanged: &no, Navigated: &yes, TargetHittable: &yes, Covered: &no, Target: "Log In"})
	want := `{"screen_changed":true,"tree_changed":false,"navigated":true,"target_hittable":true,"covered":false,"target":"Log In"}`
	if err != nil || string(raw) != want {
		t.Fatalf("effect encodes as %s, %v", raw, err)
	}
	// What was not read is null, as Python reports it.
	raw, err = json.Marshal(tapEffect{})
	want = `{"screen_changed":false,"tree_changed":null,"navigated":null,"target_hittable":null,"covered":null}`
	if err != nil || string(raw) != want {
		t.Fatalf("effect encodes as %s, %v", raw, err)
	}
}

package inputverbs

import (
	"context"
	"testing"

	"frostline/domain/domaintest"
	"frostline/domain/model"
	"frostline/domain/settle"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service/journal"
	"frostline/service/tap"
)

// activityScript is the display's activity record as a settle reads it beside its pixel captures: one more update per read, the
// first one the menu's box, the rest boxes that marked no region.
type activityScript struct{ reads int64 }

func (a *activityScript) read(context.Context) (model.Activity, bool) {
	a.reads++
	if a.reads == 1 {
		return model.Activity{Count: 3, Damage: &model.Rect{X: 40, Y: 500, Width: 340, Height: 300, Space: model.SpaceDisplay}}, true
	}
	return model.Activity{Count: 3 + a.reads}, true
}

// seenCall is a tap whose settle samples are pixel captures only, as the native tap's are (Render on demand), with the activity
// record read beside them.
func seenCall(t *testing.T, clock *fake.Clock, activity *activityScript, screens ...*tap.Screen) *tap.Call {
	t.Helper()
	var log []string
	snap := domaintest.Snapshot()
	windows, err := settle.WindowsFromApp(snap, 33, 100, 100)
	if err != nil {
		t.Fatal(err)
	}
	reads := 0
	call := &tap.Call{Device: &settleScript{Device: fake.NewDevice(clock, nil, nil), clock: clock, show: stillAfter(0), log: &log},
		Snapshot: snap, Budget: model.Budget{Deadline: 1e12}, Windows: windows,
		Geometry: model.Geometry{Width: 402, Height: 874, Orientation: model.Portrait}, Recheck: func(context.Context) error { return nil },
		PixelsChanged: func(*model.Rect) (bool, bool) { return false, true },
		Screen: func(context.Context, model.Point) (tap.Screen, error) {
			reads++
			return *screens[min(reads, len(screens))-1], nil
		}}
	if activity != nil {
		call.Activity = activity.read
	}
	return call
}

// RN-CORPUS-1207 (Joplin FAB): the settle reads the display's activity record beside each pixel capture, in order, so
// --expect-change judges the menu that drew during the settle and not only the record's last box.
func TestASettleReadsTheActivityRecordBesideItsCaptures(t *testing.T) {
	t.Parallel()
	clock := fake.NewClock(100)
	activity := &activityScript{}
	runner := tap.New(journal.New(fake.NewStore(0), clock), clock)
	watch, err := runner.Rewatch(t.Context(), seenCall(t, clock, activity, &tap.Screen{}), domaintest.Receipt(), 2e9, 0)
	if err != nil || len(watch.Seen) < 2 || int64(len(watch.Seen)) != activity.reads {
		t.Fatalf("seen %+v (reads %d), %v", watch.Seen, activity.reads, err)
	}
	first, second := watch.Seen[0], watch.Seen[1]
	if first.Activity.Count != 3 || first.Activity.Damage == nil || first.Activity.Damage.Width != 340 || second.Activity.Count != 5 ||
		second.Activity.Damage != nil || second.At <= first.At {
		t.Fatalf("seen %+v", watch.Seen)
	}
	got := activitySamples(watch.Seen, watch.Seen[len(watch.Seen)-1].At)
	if got[0].Read.Box[2] != 340 || got[0].Ago <= got[1].Ago || got[len(got)-1].Ago != 0 {
		t.Fatalf("samples %+v", got)
	}
	// a tap that cannot read the record keeps nothing
	clock = fake.NewClock(100)
	runner = tap.New(journal.New(fake.NewStore(0), clock), clock)
	if watch, err = runner.Rewatch(t.Context(), seenCall(t, clock, nil, &tap.Screen{}), domaintest.Receipt(), 2e9, 0); err != nil ||
		len(watch.Seen) != 0 {
		t.Fatalf("seen %+v, %v", watch.Seen, err)
	}
}

// The watches that follow the settle (a screen that had not drawn, a target that was animating) read the record too, and the
// judge gets those reads after the settle's own.
func TestTheWatchesAfterTheSettleAddWhatTheyRead(t *testing.T) {
	t.Parallel()
	before := button(screenOf(map[string]float64{"Add new": 500}), "Add new", false)
	menu := screenOf(map[string]float64{"New note": 300, "New to-do": 400})
	for _, tc := range []struct {
		name    string
		moving  *model.Rect
		screens []*tap.Screen
	}{
		{"late draw", nil, []*tap.Screen{menu}},
		{"after animation", &model.Rect{X: 150, Y: 480, Width: 100, Height: 40, Space: model.SpaceDisplay}, []*tap.Screen{before}},
	} {
		clock := fake.NewClock(100)
		activity := &activityScript{reads: 10} // the settle's own reads came first
		runner := tap.New(journal.New(fake.NewStore(0), clock), clock)
		settled := tap.Seen{Activity: model.Activity{Count: 2}, At: 50}
		result := &tap.Result{Receipt: domaintest.Receipt(), Settlement: settle.Settled, Moving: tc.moving, Seen: []tap.Seen{settled}}
		out := watchedEffect(t.Context(), runner, seenCall(t, clock, activity, tc.screens...),
			&model.TapArgs{Point: model.Point{X: 200, Y: 500, Space: model.SpaceDisplay}}, result, before, false)
		if len(out.activity) < 2 || out.activity[0].Read.Count != 2 || out.activity[1].Read.Count != 14 {
			t.Fatalf("%s: told %+v (effect %+v)", tc.name, out.activity, out.Effect)
		}
	}
}

// Run and SettleAfter hand the settle's reads to their Result: Run is the path a tap on a coordinate takes (review of #2362).
func TestRunAndSettleAfterKeepWhatTheSettleRead(t *testing.T) {
	t.Parallel()
	clock := fake.NewClock(100)
	runner := tap.New(journal.New(fake.NewStore(0), clock), clock)
	result, err := runner.SettleAfter(t.Context(), seenCall(t, clock, &activityScript{}, &tap.Screen{}), domaintest.Receipt())
	if err != nil || len(result.Seen) < 2 {
		t.Fatalf("SettleAfter kept %+v, %v", result.Seen, err)
	}
	clock = fake.NewClock(100)
	store := fake.NewStore(0)
	snap := domaintest.Snapshot()
	if swapped, seedErr := store.CompareAndSwap(t.Context(), nil, &snap); !swapped || seedErr != nil {
		t.Fatalf("seed device: %v, %v", swapped, seedErr)
	}
	runner = tap.New(journal.New(store, clock), clock)
	call := seenCall(t, clock, &activityScript{}, &tap.Screen{})
	receipt := domaintest.Receipt()
	receipt.At = 50
	call.Device = &settleScript{Device: fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: receipt}}), clock: clock,
		show: stillAfter(0), log: &[]string{}}
	call.Args, call.Owner, call.Mode, call.RequestID, call.Render = domaintest.Args(), snap.Owner, model.ModeControl, receipt.RequestID,
		ports.RenderOnDemand
	if result, err = runner.Run(t.Context(), call); err != nil || len(result.Seen) < 2 {
		t.Fatalf("Run kept %+v, %v", result.Seen, err)
	}
}

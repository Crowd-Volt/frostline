package tap_test

import (
	"errors"
	"math"
	"testing"

	"frostline/domain/domaintest"
	"frostline/domain/model"
	"frostline/domain/tap"
)

// Ports TapTest from test_core_v2_domain.py.

func TestInterfaceTransforms(t *testing.T) {
	points := map[model.Orientation][2]float64{
		model.Portrait:       {200, 100},
		model.UpsideDown:     {202, 774},
		model.LandscapeRight: {302, 200},
		model.LandscapeLeft:  {100, 674},
	}
	for orientation, point := range points {
		geometry := domaintest.Geometry()
		geometry.Orientation = orientation
		got, err := tap.Plan(domaintest.Args(), domaintest.Snapshot(), geometry, model.ModeControl)
		want := domaintest.Plan()
		want.Point = model.Point{X: point[0], Y: point[1], Space: model.SpaceDisplay}
		if err != nil || got != want {
			t.Errorf("%s: got %+v, %v; want %+v", orientation, got, err, want)
		}
	}
	display := domaintest.Args()
	display.Point = model.Point{X: 200, Y: 100, Space: model.SpaceDisplay}
	got, err := tap.Plan(display, domaintest.Snapshot(), domaintest.Geometry(), model.ModeControl)
	want := domaintest.Plan()
	want.Point = display.Point
	if err != nil || got != want {
		t.Errorf("display point: got %+v, %v; want %+v", got, err, want)
	}
}

func TestRoutesWaitAndDeadGenerations(t *testing.T) {
	for _, mode := range model.DeviceModes() {
		got, err := tap.Plan(domaintest.Args(), domaintest.Snapshot(), domaintest.Geometry(), mode)
		if err != nil {
			t.Fatal(err)
		}
		wantRoute, wantWait := model.RouteMailbox, model.WaitSettle
		if mode == model.ModeControl {
			wantRoute = model.RouteControl
		}
		if mode == model.ModeFrameStep {
			wantWait = model.WaitImmediate
		}
		if got.Route != wantRoute || got.Wait != wantWait {
			t.Errorf("%s: route %s wait %s", mode, got.Route, got.Wait)
		}
	}
	longPress := domaintest.Args()
	longPress.Hold, longPress.Wait = 10_001, model.WaitImmediate
	got, err := tap.Plan(longPress, domaintest.Snapshot(), domaintest.Geometry(), model.ModeControl)
	want := domaintest.Plan()
	want.Hold, want.Route, want.Wait = longPress.Hold, model.RouteMailbox, model.WaitImmediate
	if err != nil || got != want {
		t.Errorf("long press: got %+v, %v", got, err)
	}
	expecting := domaintest.Args()
	expecting.Expectation = model.Expect(model.ExpectVisible)
	_, err = tap.Plan(expecting, domaintest.Snapshot(), domaintest.Geometry(), model.ModeFrameStep)
	if want := model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone,
		"expectation requires a live clock"); !errors.Is(err, want) {
		t.Errorf("frame step expectation: %v", err)
	}
	slots := []model.Slot{model.Vacant{DeviceID: domaintest.Session().DeviceID}}
	for _, phase := range []model.SessionPhase{model.PhaseEnded, model.PhaseFailed, model.PhaseCleaned,
		model.PhaseStopping, model.PhaseCleaning} {
		snap := domaintest.Snapshot()
		snap.Phase = phase
		slots = append(slots, snap)
	}
	for _, slot := range slots {
		_, err := tap.Plan(domaintest.Args(), slot, domaintest.Geometry(), model.ModeControl)
		var refused model.CommandError
		if !errors.As(err, &refused) || refused.Code != model.CodeStaleSession {
			t.Errorf("%+v: %v", slot, err)
		}
	}
}

func TestDecodeRejectsInvalidValues(t *testing.T) {
	invalid := func(name string, err error) {
		t.Helper()
		var bad *model.InvalidValue
		if !errors.As(err, &bad) {
			t.Errorf("%s: want InvalidValue, got %v", name, err)
		}
	}
	for _, x := range []float64{math.NaN(), math.Inf(1), math.Inf(-1)} {
		invalid("point", model.Point{X: x, Space: model.SpaceDisplay}.Validate())
	}
	for _, hold := range []int64{-1, 1 << 32} {
		_, err := model.NewAppMilliseconds(hold)
		invalid("hold", err)
	}
	g := domaintest.Geometry()
	g.Width = 0
	invalid("geometry", g.Validate())
	snap := domaintest.Snapshot()
	snap.TimeScale = 1001
	invalid("time scale", snap.Validate())
	invalid("generation", model.SessionKey{DeviceID: "d1", Generation: -1}.Validate())
	snap = domaintest.Snapshot()
	snap.Revision = -1
	invalid("revision", snap.Validate())
	snap = domaintest.Snapshot()
	snap.AppEpoch = -1
	invalid("epoch", snap.Validate())
	w := domaintest.Windows()
	w.Interval = 0
	invalid("windows", w.Validate())
	empty := domaintest.Observed(110)
	empty.Evidence = nil
	invalid("evidence", model.ValidateObservation(*empty))
	invalid("presented", model.ValidateObservation(*domaintest.ObservedDrawn(110, 111)))
	invalid("budget", model.Budget{Deadline: -1}.Validate())
	outside := domaintest.Args()
	outside.Point = model.Point{X: 874, Y: 100, Space: model.SpaceInterface}
	_, err := tap.Plan(outside, domaintest.Snapshot(), domaintest.Geometry(), model.ModeControl)
	var refused model.CommandError
	if !errors.As(err, &refused) {
		t.Errorf("outside point: %v", err)
	}
	// A value Python cannot construct is refused by the planner rather than planned.
	nan := domaintest.Args()
	nan.Point.X = math.NaN()
	_, err = tap.Plan(nan, domaintest.Snapshot(), domaintest.Geometry(), model.ModeControl)
	invalid("plan with NaN", err)
}

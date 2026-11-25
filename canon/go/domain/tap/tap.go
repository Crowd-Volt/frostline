// Package tap plans a coordinate tap with the same geometry as the legacy route.
package tap

import (
	"frostline/domain/model"
)

// ControlMaxHoldMS is the longest hold the control socket route accepts. Longer holds use the mailbox.
const ControlMaxHoldMS = 10_000

// OutsideScreen carries the point and dimensions used by the planner.
type OutsideScreen struct {
	Point  model.Point
	Width  int64
	Height int64
}

func (e *OutsideScreen) Error() string {
	return "point is outside the screen"
}

func (e *OutsideScreen) Unwrap() error {
	return model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, e.Error())
}

// Plan turns tap arguments into an InputPlan for the slot's live generation, or returns a model.CommandError. A value
// that breaks a domain invariant returns *model.InvalidValue.
func Plan(args model.TapArgs, slot model.Slot, geometry model.Geometry, mode model.DeviceMode) (model.InputPlan, error) {
	if err := args.Validate(); err != nil {
		return model.InputPlan{}, err
	}
	if err := model.ValidateSlot(slot); err != nil {
		return model.InputPlan{}, err
	}
	if err := geometry.Validate(); err != nil {
		return model.InputPlan{}, err
	}
	if !mode.Valid() {
		return model.InputPlan{}, &model.InvalidValue{Field: "device mode"}
	}
	snapshot, live := slot.(model.Snapshot)
	if !live || (snapshot.Phase != model.PhaseClaimed && snapshot.Phase != model.PhaseBooting &&
		snapshot.Phase != model.PhaseReady) {
		return model.InputPlan{}, model.Fail(model.CodeStaleSession, model.StagePlan, model.EffectNone,
			"no live session generation")
	}
	if snapshot.Phase != model.PhaseReady {
		return model.InputPlan{}, model.Fail(model.CodeBusy, model.StagePlan, model.EffectNone, "session is starting")
	}
	if args.Expectation != model.ExpectNothing && mode == model.ModeFrameStep {
		return model.InputPlan{}, model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone,
			"expectation requires a live clock")
	}

	width, height := float64(geometry.Width), float64(geometry.Height)
	orientation := model.Portrait
	if args.Point.Space == model.SpaceInterface {
		orientation = geometry.Orientation
	}
	x, y := args.Point.X, args.Point.Y
	boundWidth, boundHeight := geometry.Bounds(args.Point.Space)
	if x < 0 || x >= float64(boundWidth) || y < 0 || y >= float64(boundHeight) {
		return model.InputPlan{}, &OutsideScreen{Point: args.Point, Width: boundWidth, Height: boundHeight}
	}
	switch orientation {
	case model.LandscapeRight:
		x, y = width-y, x
	case model.LandscapeLeft:
		x, y = y, height-x
	case model.UpsideDown:
		x, y = width-x, height-y
	case model.Portrait:
	}

	route := model.RouteMailbox
	if mode == model.ModeControl && args.Hold <= ControlMaxHoldMS {
		route = model.RouteControl
	}
	wait := args.Wait
	if mode == model.ModeFrameStep {
		wait = model.WaitImmediate
	}
	return model.InputPlan{
		Session:     snapshot.Session,
		AppEpoch:    snapshot.AppEpoch,
		Point:       model.Point{X: x, Y: y, Space: model.SpaceDisplay},
		Hold:        args.Hold,
		Route:       route,
		Wait:        wait,
		Expectation: args.Expectation,
	}, nil
}

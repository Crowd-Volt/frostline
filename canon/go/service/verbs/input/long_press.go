package inputverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"

	"frostline/domain/gesture"
	"frostline/domain/model"
	"frostline/domain/observe"
	domaintap "frostline/domain/tap"
	"frostline/schema"
	"frostline/service"
)

// A tap held longer than the control socket presses for (domaintap.ControlMaxHoldMS) is one finger's path with keep-alive frames,
// sent as a plan: the finger goes down at the point, rests there for the hold and lifts. The tap handler serves every other tap.

// LongPress serves `tap` for a call whose --hold is a long press, and hands every other tap to next.
func (v *Verbs) LongPress(next service.Handler) service.Handler {
	press := v.Serve(&Press{verbs: v})
	return func(ctx context.Context, call *service.Request) (service.Reply, error) {
		if args, ok := typedArgs[schema.TapArgs](call.Args); ok && IsLongPress(args) {
			return press(ctx, call)
		}
		return next(ctx, call)
	}
}

// IsLongPress reports whether a tap's hold is longer than the control socket presses for.
func IsLongPress(args *schema.TapArgs) bool {
	return args.Hold != nil && *args.Hold > domaintap.ControlMaxHoldMS
}

// Press is a long press.
type Press struct{ verbs *Verbs }

// pressReply keeps the tap's reply key order.
type pressReply struct { //nolint:govet // wire key order
	OK          bool              `json:"ok"`
	X           json.Number       `json:"x"`
	Y           json.Number       `json:"y"`
	Ref         string            `json:"ref,omitempty"`
	Plan        model.PlanID      `json:"plan"`
	Injector    string            `json:"injector"`
	Orientation model.Orientation `json:"orientation,omitempty"`
	*Watched
	footer
}

// Handle resolves the point, plans the press and sends it once.
func (h *Press) Handle(ctx context.Context, request Request) (Reply, error) {
	args, ok := typedArgs[schema.TapArgs](request.Call.Args)
	if !ok {
		return Reply{}, &model.InvalidValue{Field: "tap arguments"}
	}
	if err := supported("tap", request.Call.Args.Flags(), "--hold", "--text", "--contains", "--nth", "--count", "--gap"); err != nil {
		return Reply{}, err
	}
	options := common{settle: args.SettleTimeout, hard: args.HardTimeout, noWait: set(args.NoWait), strict: set(args.Strict), inCall: set(args.Settle),
		expect: conditionsOf(args.ExpectVisible, args.ExpectGone, args.ExpectPixel, args.ExpectChange, args.ExpectNavigated,
			args.ExpectContains, args.ExpectTimeout, args.Step)}
	if err := options.check(); err != nil {
		return Reply{}, err
	}
	if args.Count != nil && *args.Count != 1 || args.Gap != nil {
		return Reply{}, refusal("", "a long press is one press: --count and --gap do not go with --hold over %d ms", domaintap.ControlMaxHoldMS)
	}
	ctx, cancel := deadline(ctx, options)
	defer cancel()
	device, early, err := h.verbs.open(ctx, request, options)
	if err != nil || early != nil {
		return Reply{Early: early}, err
	}
	o := &device
	display := o.device.Call.Geometry
	aim := &pressAim{}
	if aimErr := o.aimPress(ctx, args, aim); aimErr != nil {
		return Reply{}, aimErr
	}
	width, height := display.Bounds(model.SpaceInterface)
	if aim.x < 0 || aim.x >= float64(width) || aim.y < 0 || aim.y >= float64(height) {
		return Reply{}, &domaintap.OutsideScreen{Point: model.Point{X: aim.x, Y: aim.y, Space: model.SpaceInterface}, Width: width, Height: height}
	}
	x, y := display.DisplayPoint(display.Orientation, aim.x, aim.y)
	hold := *args.Hold
	path := []gesture.Sample{{TMS: 0, X: x, Y: y}, {TMS: float64(hold), X: x, Y: y}}
	steps, _, err := gesture.FitFingers([][]gesture.Sample{path}, gesture.DefaultFrameMS, float64(display.Width), float64(display.Height))
	if err != nil {
		return Reply{}, asRefusal(err)
	}
	out, err := h.verbs.send(ctx, o, steps)
	if err != nil {
		return Reply{}, err
	}
	if o.device.Held == nil {
		keepAction(ctx, &o.device.Call, "tap", &[2]float64{x, y}, o.before)
	}
	body := &pressReply{OK: true, X: number(aim.x), Y: number(aim.y), Ref: aim.ref, Plan: out.plan, Injector: out.injector(),
		Watched: out.watched}
	if display.Orientation != model.Portrait {
		body.Orientation = display.Orientation
	}
	reply := Reply{Body: body, Watched: out.watched, DeviceNS: out.deviceNS, Text: fmt.Sprintf("✓ tap %g %g (held %d ms)", aim.x, aim.y, hold)}
	if err := o.strictly(&out, map[string]any{"x": body.X, "y": body.Y}); err != nil {
		return reply, err
	}
	body.end(o.footer(&out))
	return reply, nil
}

// pressAim is where a long press goes, in interface points, and what the caller named it by.
type pressAim struct {
	ref  string
	x, y float64
}

// aimPress resolves the call's target: X Y, a ref of `look --only`, or --text.
func (o *opened) aimPress(ctx context.Context, args *schema.TapArgs, aim *pressAim) error {
	byText := args.Text != nil
	byRef := args.X != nil && args.X.Text != nil
	switch {
	case byText && (args.X != nil || args.Y != nil), byRef && args.Y != nil,
		!byText && !byRef && (args.X == nil || args.X.Number == nil || args.Y == nil):
		return refusal("frostline tap --help", "tap takes X Y or REF")
	case !byText && !byRef:
		aim.x, aim.y = *args.X.Number, *args.Y
		return nil
	}
	resolve := o.device.Call.Resolve
	if resolve == nil {
		return refusal("", "tap takes X Y or REF")
	}
	point, err := resolve(ctx, args)
	var missing *TapFallbackError
	if errors.As(err, &missing) {
		text := ""
		if args.Text != nil {
			text = *args.Text
		}
		return notTyped("not-found", service.ClassNotFound, "frostline ui-tree --compact   (the visible labels), or wait-for LABEL --timeout 10",
			"no visible text %s", observe.PyRepr(text))
	}
	if err != nil {
		return err
	}
	aim.x, aim.y = point.X, point.Y
	if byRef {
		aim.ref = *args.X.Text
	}
	return nil
}

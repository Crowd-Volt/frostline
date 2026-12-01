package inputverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"math"
	"slices"
	"strconv"
	"strings"

	"frostline/domain/gesture"
	"frostline/domain/model"
	"frostline/schema"
	"frostline/service"
)

// Swipe serves `swipe X1 Y1 X2 Y2 [MS]`, `swipe --between REF REF` and the held drag `swipe --hold DUR [--after DUR]`.
type Swipe struct{ verbs *Verbs }

// Swipe returns the swipe handler.
func (v *Verbs) Swipe() *Swipe { return &Swipe{verbs: v} }

const (
	swipeUsage     = "swipe takes X1 Y1 X2 Y2 or --between REF REF"
	swipeMinMS     = 16
	defaultSwipeMS = "300"
)

// swipeCall is a swipe's arguments after every check that needs no device.
type swipeCall struct { //nolint:govet // read order
	args     *schema.SwipeArgs
	raw      string // the duration as given
	ease     string
	refs     []string
	from, to [2]float64
	options  common
}

func parseSwipe(call *service.Request) (swipeCall, error) {
	args, ok := typedArgs[schema.SwipeArgs](call.Args)
	if !ok {
		return swipeCall{}, &model.InvalidValue{Field: "swipe arguments"}
	}
	if err := supported("swipe", call.Args.Flags(), "--between", "--duration", "--ease", "--curve", "--no-kick", "--hold", "--after"); err != nil {
		return swipeCall{}, err
	}
	out := swipeCall{args: args, refs: args.Between, options: common{settle: args.SettleTimeout, hard: args.HardTimeout,
		noWait: set(args.NoWait), strict: set(args.Strict), inCall: set(args.Settle),
		expect: conditionsOf(args.ExpectVisible, args.ExpectGone, args.ExpectPixel, args.ExpectChange, args.ExpectNavigated,
			args.ExpectContains, args.ExpectTimeout, args.Step)}}
	if err := out.options.check(); err != nil {
		return out, err
	}
	points := []*float64{args.X1, args.Y1, args.X2, args.Y2}
	given := 0
	for _, value := range points {
		if value != nil {
			given++
		}
	}
	switch {
	case len(out.refs) != 0 && (len(out.refs) != 2 || given != 0), len(out.refs) == 0 && given != len(points):
		return out, refusal("", swipeUsage)
	case len(out.refs) == 0:
		out.from, out.to = [2]float64{*args.X1, *args.Y1}, [2]float64{*args.X2, *args.Y2}
		for _, value := range points {
			if math.IsNaN(*value) || math.IsInf(*value, 0) || math.Abs(*value) > 1<<20 {
				return out, refusal("", swipeUsage)
			}
		}
	}
	out.raw = text(args.Duration)
	if args.Duration == nil {
		out.raw = text(args.Ms)
	}
	if out.raw == "" {
		out.raw = defaultSwipeMS
	}
	if args.Ease != nil {
		out.ease = *args.Ease
	}
	curve := ""
	if args.Curve != nil {
		curve = *args.Curve
	}
	switch {
	case args.After != nil && args.Hold == nil:
		return out, refusal("", "--after goes with --hold (a drag after a hold)")
	case args.Hold != nil && (curve != "" || out.ease != ""):
		return out, refusal("", "a drag after --hold moves at constant speed: no --ease or --curve")
	case curve != "" && out.ease != "":
		return out, refusal("", "--curve and --ease both shape the swipe: give one (--curve linear|ease|pan, or --ease NAME)")
	case curve != "":
		ease, known := gesture.CurveNamed(curve)
		if !known {
			return out, refusal("", "--curve is linear, ease or pan")
		}
		out.ease = ease
	}
	if _, err := gesture.Ease(out.ease); err != nil {
		return out, asRefusal(err)
	}
	// An app-time duration is checked before the device; a wall-time one needs the device's time scale.
	if parsed, err := gesture.ParseTime(out.raw, "swipe duration", "ms", 1); err != nil {
		return out, asRefusal(err)
	} else if !strings.Contains(out.raw, "wall") {
		if err := swipeLimit(parsed, 1); err != nil {
			return out, err
		}
	}
	return out, nil
}

func durationText(ms float64) string {
	if ms < 1000 {
		return strconv.FormatFloat(ms, 'g', 6, 64) + " ms"
	}
	return strconv.FormatFloat(math.RoundToEven(ms)/1000, 'g', 6, 64) + " s"
}

// swipeLimit keeps a swipe within 16 ms to 60 s of app time.
func swipeLimit(parsed gesture.Time, scale int64) error {
	if parsed.AppMS >= swipeMinMS-1e-9 && parsed.AppMS <= gesture.SwipeMaxMS+1e-9 {
		return nil
	}
	both := durationText(parsed.AppMS) + " of app time"
	if scale > 1 {
		both = fmt.Sprintf("%s of app time = %s on the host at time scale %d", durationText(parsed.AppMS), durationText(parsed.WallMS), scale)
	}
	return refusal(timeHelp, "swipe duration must be %s..%s of app time; '%s' is %s", durationText(swipeMinMS),
		durationText(gesture.SwipeMaxMS), parsed.Given, both)
}

type kick struct {
	PT float64 `json:"pt"`
	MS int     `json:"ms"`
}

// swipeReply keeps the Python reply's key order.
type swipeReply struct { //nolint:govet // wire key order
	OK       bool           `json:"ok"`
	From     [2]json.Number `json:"from"`
	To       [2]json.Number `json:"to"`
	Duration int64          `json:"duration_ms"`
	Ease     string         `json:"ease"`
	Kick     *kick          `json:"kick"`
	Plan     model.PlanID   `json:"plan"`
	Injector string         `json:"injector"`
	*Watched
	footer
}

// dragReply is `swipe --hold`'s.
type dragReply struct { //nolint:govet // wire key order
	OK       bool           `json:"ok"`
	From     [2]json.Number `json:"from"`
	To       [2]json.Number `json:"to"`
	Hold     int64          `json:"hold_ms"`
	After    int64          `json:"after_ms"`
	Duration json.Number    `json:"duration_ms"`
	Frames   int            `json:"frames"`
	Steps    int            `json:"steps"`
	Plan     model.PlanID   `json:"plan"`
	Injector string         `json:"injector"`
	*Watched
	footer
}

// number is a float as Python prints one: 200 is 200.0.
func number(value float64) json.Number {
	out := strconv.FormatFloat(value, 'f', -1, 64)
	if !strings.ContainsAny(out, ".eE") {
		out += ".0"
	}
	return json.Number(out)
}

func numbers(point [2]float64) [2]json.Number {
	return [2]json.Number{number(point[0]), number(point[1])}
}

// aim resolves --between's two refs against the saved screen and the live one.
func (o *opened) aim(ctx context.Context, refs []string) (from, to [2]float64, err error) {
	resolve := o.device.Call.Resolve
	if resolve == nil {
		return from, to, &model.InvalidValue{Field: "swipe references"}
	}
	var out [2][2]float64
	for i, ref := range refs {
		point, resolveErr := resolve(ctx, &schema.TapArgs{X: &schema.NumberOrText{Text: &ref}})
		if resolveErr != nil {
			return from, to, resolveErr
		}
		out[i] = [2]float64{point.X, point.Y}
	}
	return out[0], out[1], nil
}

// onScreen requires the finger to go down on the screen; where it ends is left to the device.
func onScreen(display model.Geometry, from, to [2]float64) error {
	width, height := display.Bounds(model.SpaceInterface)
	inside := func(p [2]float64) bool {
		return p[0] >= 0 && p[0] < float64(width) && p[1] >= 0 && p[1] < float64(height)
	}
	if inside(from) {
		return nil
	}
	both := []([2]float64){from, to}
	message := fmt.Sprintf("point %.6g,%.6g is outside the %dx%d screen (points, not pixels)", from[0], from[1], width, height)
	out := service.Fail(service.ClassUsage, message).WithInts("screen", []int64{width, height})
	out.Next = "frostline ui-tree --compact   (the frames of what is on screen, in points)"
	pixels := !slices.ContainsFunc(both, func(p [2]float64) bool { return !inside([2]float64{p[0] / 3, p[1] / 3}) })
	if pixels {
		fixed := make([]string, len(both))
		for i, p := range both {
			fixed[i] = fmt.Sprintf("%.0f %.0f", math.RoundToEven(p[0]/3), math.RoundToEven(p[1]/3))
		}
		joined := strings.Join(fixed, " ")
		out.Message += ": these look like pixels of a 3x picture; in points they are " + joined
		out.Next = "frostline swipe " + joined + "   (pixels / 3; ui-tree and look --labels give points)"
	}
	return out
}

// Handle plans the swipe and sends it once.
func (h *Swipe) Handle(ctx context.Context, request Request) (Reply, error) {
	parsed, err := parseSwipe(request.Call)
	if err != nil {
		return Reply{}, err
	}
	ctx, cancel := deadline(ctx, parsed.options)
	defer cancel()
	device, early, err := h.verbs.open(ctx, request, parsed.options)
	if err != nil || early != nil {
		return Reply{Early: early}, err
	}
	o := &device
	from, to := parsed.from, parsed.to
	if len(parsed.refs) != 0 {
		if from, to, err = o.aim(ctx, parsed.refs); err != nil {
			return Reply{}, err
		}
	}
	display := o.device.Call.Geometry
	if refused := onScreen(display, from, to); refused != nil {
		return Reply{}, refused
	}
	length, err := o.duration(parsed.raw, "swipe duration", "swipe_duration")
	if err != nil {
		return Reply{}, err
	}
	if refused := swipeLimit(length, o.scale()); refused != nil {
		return Reply{}, refused
	}
	moveMS, err := length.Millis("swipe duration")
	if err != nil {
		return Reply{}, asRefusal(err)
	}
	onDisplay := func(p [2]float64) (x, y float64) { return display.DisplayPoint(display.Orientation, p[0], p[1]) }
	x0, y0 := onDisplay(from)
	x1, y1 := onDisplay(to)
	target := [2]float64{x1, y1}
	if parsed.args.Hold != nil {
		return h.drag(ctx, o, &parsed, from, to, [4]float64{x0, y0, x1, y1}, moveMS)
	}
	plan := gesture.Swipe{X0: x0, Y0: y0, X1: x1, Y1: y1, MS: moveMS, Ease: parsed.ease, NoKick: set(parsed.args.NoKick)}
	steps, err := plan.Plan()
	if err != nil {
		return Reply{}, asRefusal(err)
	}
	kicked, err := plan.Kicked()
	if err != nil {
		return Reply{}, asRefusal(err)
	}
	o.refine = func(_ context.Context, watched *Watched) { noMovement(watched, kicked) }
	out, err := h.verbs.send(ctx, o, steps)
	if err != nil {
		return Reply{}, err
	}
	if o.device.Held == nil {
		keepAction(ctx, &o.device.Call, "swipe", &target, o.before)
	}
	noMovement(out.watched, kicked)
	ease := parsed.ease
	if ease == "" {
		ease = "linear"
	}
	body := &swipeReply{OK: true, From: numbers(from), To: numbers(to), Duration: moveMS, Ease: ease, Plan: out.plan,
		Injector: out.injector(), Watched: out.watched}
	if kicked {
		body.Kick = &kick{PT: gesture.KickPoints, MS: gesture.KickMS}
	}
	reply := Reply{Body: body, Watched: out.watched, DeviceNS: out.deviceNS,
		Text: fmt.Sprintf("✓ swipe %g %g → %g %g", from[0], from[1], to[0], to[1])}
	if err := o.strictly(&out, map[string]any{"from": body.From, "to": body.To}); err != nil {
		return reply, err
	}
	body.end(o.footer(&out))
	return reply, nil
}

// noMovement says what a swipe that changed nothing probably was.
func noMovement(watched *Watched, kicked bool) {
	if !unchanged(watched) {
		return
	}
	note := "no movement recognised: the screen did not change. A drag that starts slowly is read as a long press"
	if !kicked {
		note += " (this one was sent without the start kick)"
	}
	setEffectNote(watched, note)
}

// drag is one finger down at the start, held --hold (app time), moved to the end over the swipe's duration, held there
// --after, then up. points are the start and end on the display.
func (h *Swipe) drag(ctx context.Context, o *opened, parsed *swipeCall, from, to [2]float64, points [4]float64, moveMS int64) (Reply, error) {
	holdMS, err := o.millis(*parsed.args.Hold, "--hold", "hold")
	if err != nil {
		return Reply{}, err
	}
	var afterMS int64
	if parsed.args.After != nil {
		if afterMS, err = o.millis(*parsed.args.After, "--after", "after"); err != nil {
			return Reply{}, err
		}
	}
	display := o.device.Call.Geometry
	path := gesture.DragPath(points[0], points[1], points[2], points[3], holdMS, moveMS, afterMS)
	steps, err := gesture.PlanDrag(path, float64(display.Width), float64(display.Height))
	if err != nil {
		return Reply{}, asRefusal(err)
	}
	o.refine = func(_ context.Context, watched *Watched) { noMovement(watched, false) }
	out, err := h.verbs.send(ctx, o, steps)
	if err != nil {
		return Reply{}, err
	}
	noMovement(out.watched, false) // a held drag never gets the start kick
	target := [2]float64{points[2], points[3]}
	if o.device.Held == nil {
		keepAction(ctx, &o.device.Call, "swipe", &target, o.before)
	}
	frames := 0
	for _, step := range steps {
		if step.Kind == gesture.TouchFrame {
			frames++
		}
	}
	body := &dragReply{OK: true, From: numbers(from), To: numbers(to), Hold: holdMS, After: afterMS,
		Duration: number(path[len(path)-1].TMS), Frames: frames, Steps: len(steps), Plan: out.plan, Injector: out.injector(),
		Watched: out.watched}
	reply := Reply{Body: body, Watched: out.watched, DeviceNS: out.deviceNS,
		Text: fmt.Sprintf("✓ swipe %g %g → %g %g (held %d ms)", from[0], from[1], to[0], to[1], holdMS)}
	if err := o.strictly(&out, map[string]any{"from": body.From, "to": body.To}); err != nil {
		return reply, err
	}
	body.end(o.footer(&out))
	return reply, nil
}

package inputverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"math"

	"frostline/domain/gesture"
	"frostline/domain/model"
	"frostline/schema"
)

const (
	rotateUsage = "gesture rotate takes X Y DEGREES [--distance PT] [--ms N]: DEGREES > 0 turns clockwise"
	// defaultRotateMS and defaultRotateDistance are `gesture rotate` without --ms and --distance.
	defaultRotateMS       = "600"
	defaultRotateDistance = 120.0
	rotateMaxDegrees      = 3600
)

type rotateReply struct { //nolint:govet // wire key order
	OK       bool           `json:"ok"`
	Center   [2]json.Number `json:"center"`
	Degrees  json.Number    `json:"degrees"`
	Distance json.Number    `json:"distance"`
	Duration int64          `json:"duration_ms"`
	Frames   int            `json:"frames"`
	Plan     model.PlanID   `json:"plan"`
	Injector string         `json:"injector"`
	*Watched
	footer
}

// rotate is two fingers opposite each other around X Y, turning by DEGREES.
func (h *Gesture) rotate(ctx context.Context, request Request, args *schema.GestureArgs) (Reply, error) {
	if err := supported("gesture rotate", request.Call.Args.Flags(), "--distance", "--ms"); err != nil {
		return Reply{}, err
	}
	values, err := gestureValues(args, 3, rotateUsage)
	if err != nil {
		return Reply{}, err
	}
	center, degrees := [2]float64{values[0], values[1]}, values[2]
	distance := defaultRotateDistance
	if args.Distance != nil {
		distance = *args.Distance
	}
	if degrees == 0 || math.Abs(degrees) > rotateMaxDegrees || !(distance > 0 && distance <= 1<<20) { //nolint:staticcheck // NaN is refused too
		return Reply{}, refusal("frostline gesture --help", "%s (DEGREES not 0, at most %d; PT > 0)", rotateUsage, rotateMaxDegrees)
	}
	raw := text(args.Ms)
	if raw == "" {
		raw = defaultRotateMS
	}
	options := common{hard: args.Deadline, noSettle: set(args.NoSettle),
		expect: conditionsOf(args.ExpectVisible, nil, nil, nil, args.ExpectTimeout, nil)}
	ctx, cancel := deadline(ctx, options)
	defer cancel()
	device, early, err := h.verbs.open(ctx, request, options)
	if err != nil || early != nil {
		return Reply{Early: early}, err
	}
	o := &device
	length, err := o.duration(raw, "rotate duration", "rotate_duration")
	if err != nil {
		return Reply{}, err
	}
	if refused := durationLimit("rotate", length, o.scale()); refused != nil {
		return Reply{}, refused
	}
	moveMS, err := length.Millis("rotate duration")
	if err != nil {
		return Reply{}, asRefusal(err)
	}
	display := o.device.Call.Geometry
	paths := gesture.RotatePaths(center[0], center[1], degrees, distance, moveMS)
	width, height := display.Bounds(model.SpaceInterface)
	for _, path := range paths {
		for _, s := range path {
			if s.X < 0 || s.X >= float64(width) || s.Y < 0 || s.Y >= float64(height) {
				return Reply{}, refusal("frostline look   (the frames of what is on screen, in points)",
					"gesture rotate: a finger would leave the %dx%d screen at %.0f,%.0f; move the center or use a smaller --distance",
					width, height, s.X, s.Y)
			}
		}
	}
	steps, err := gesture.FitPaths(onDisplay(display, paths), float64(display.Width), float64(display.Height))
	if err != nil {
		return Reply{}, asRefusal(err)
	}
	out, err := h.verbs.send(ctx, o, steps)
	if err != nil {
		return Reply{}, err
	}
	if o.device.Held == nil {
		keepAction(ctx, &o.device.Call, "gesture", nil, o.before)
	}
	body := &rotateReply{OK: true, Center: numbers(center), Degrees: number(degrees), Distance: number(distance), Duration: moveMS,
		Frames: gesture.Frames(steps), Plan: out.plan, Injector: out.injector(), Watched: out.watched}
	reply := Reply{Body: body, Watched: out.watched, DeviceNS: out.deviceNS,
		Text: fmt.Sprintf("✓ rotate %g %g by %g°", center[0], center[1], degrees)}
	if err := o.strictly(&out, map[string]any{"center": body.Center, "degrees": body.Degrees}); err != nil {
		return reply, err
	}
	body.end(o.footer(&out))
	return reply, nil
}

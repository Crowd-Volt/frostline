package inputverbs

import (
	"context"
	"fmt"
	"math"
	"strconv"

	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/schema"
	"frostline/service"
)

// Gesture serves `gesture KIND`: `gesture drag X1 Y1 X2 Y2 [--hold-ms N]` is the held drag of Swipe, `gesture multitouch PLAN` is
// Multitouch, `gesture rotate X Y DEGREES` is two fingers turning. `gesture pinch X Y SCALE` is the Python core's (GestureRoute
// sends it there).
type Gesture struct{ verbs *Verbs }

// Gesture returns the gesture handler.
func (v *Verbs) Gesture() *Gesture { return &Gesture{verbs: v} }

// GestureRoute decides which implementation serves one gesture: the Python core pinches, the Go core does the rest.
func GestureRoute(args service.Args, _ map[string]string) (service.Impl, error) {
	typed, ok := typedArgs[schema.GestureArgs](args)
	if !ok {
		return "", fmt.Errorf("%w: gesture arguments", service.ErrArgs)
	}
	if typed.Kind != nil && *typed.Kind == "pinch" {
		return service.ImplLegacy, nil
	}
	return service.ImplGo, nil
}

// gestureValues are the numbers the kind's positionals name, or a usage refusal in the kind's words.
func gestureValues(args *schema.GestureArgs, count int, usage string) ([]float64, error) {
	if len(args.Values) != count {
		return nil, refusal(nextstep.Help("gesture"), "%s", usage)
	}
	out := make([]float64, count)
	for i, text := range args.Values {
		value, err := strconv.ParseFloat(text, 64)
		if err != nil || math.IsNaN(value) || math.IsInf(value, 0) {
			return nil, refusal(nextstep.Help("gesture"), "%s", usage)
		}
		out[i] = value
	}
	return out, nil
}

// Handle plays the gesture the call names.
func (h *Gesture) Handle(ctx context.Context, request Request) (Reply, error) {
	args, ok := typedArgs[schema.GestureArgs](request.Call.Args)
	if !ok {
		return Reply{}, &model.InvalidValue{Field: "gesture arguments"}
	}
	kind := ""
	if args.Kind != nil {
		kind = *args.Kind
	}
	if args.PlanJson != nil && kind != "multitouch" {
		return Reply{}, refusal(nextstep.Help("gesture"), "--plan-json goes with gesture multitouch")
	}
	if args.Distance != nil && kind != "rotate" {
		return Reply{}, refusal(nextstep.Help("gesture"), "--distance goes with gesture rotate")
	}
	switch kind {
	case "rotate":
		return h.rotate(ctx, request, args)
	case "drag":
		return h.drag(ctx, request, args)
	case "multitouch":
		return (&Multitouch{verbs: h.verbs}).handle(ctx, request, args)
	}
	return Reply{}, refusal(nextstep.Help("gesture"), "gesture is pinch, drag, rotate or multitouch")
}

// drag is `swipe X1 Y1 X2 Y2 --hold-ms N`: a held finger, then the move, at constant speed.
func (h *Gesture) drag(ctx context.Context, request Request, args *schema.GestureArgs) (Reply, error) {
	if err := supported("gesture drag", request.Call.Args.Flags(), "--hold-ms"); err != nil {
		return Reply{}, err
	}
	values, err := gestureValues(args, 4, "gesture drag takes X1 Y1 X2 Y2")
	if err != nil {
		return Reply{}, err
	}
	hold := int64(dragHoldMS)
	if args.HoldMs != nil {
		hold = *args.HoldMs
	}
	call := swipeCall{hold: &hold, raw: defaultSwipeMS, from: [2]float64{values[0], values[1]}, to: [2]float64{values[2], values[3]},
		options: common{hard: args.Deadline, settle: set(args.Settle),
			expect: conditionsOf(args.ExpectVisible, nil, nil, nil, args.ExpectTimeout, nil)}}
	if err := call.finish(""); err != nil {
		return Reply{}, err
	}
	return (&Swipe{verbs: h.verbs}).serve(ctx, request, &call)
}

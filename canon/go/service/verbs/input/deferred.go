package inputverbs

// The settle an input call does not wait for. An input that returns after delivery (the default; --settle, --expect-*, --strict
// and `back` keep the wait in the call) hands its screen watch to the server (service.Request.Track). The reply says
// settled:false; the effect arrives as `previous_input` in the reply of the next call on the device that reads or acts on the
// screen, which first waits for the watch to end.

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"

	"frostline/domain/model"
	"frostline/service"
	tapservice "frostline/service/tap"
)

// deferredNote is what a reply says in place of the effect.
const deferredNote = "settling in the background: the effect is in `previous_input` of the next look, input or wait on this device " +
	"(without --no-settle the call waits for it)"

// previousInput is the object a later reply carries for an input that did not wait: the reply's own watch keys, for the call
// that sent it.
type previousInput struct { //nolint:govet // wire key order
	Command string          `json:"cmd"`
	ID      model.RequestID `json:"id"`
	Watched
}

// handOver runs the settle of a delivered input in the server's tail, with the call's device as it is now. It returns the
// reply's account of it, nil when the input is not one a watch can follow (a queued plan: nothing has happened yet).
func (v *Verbs) handOver(call *service.Request, device *tapservice.Call, input *model.TapArgs, receipt model.ActionReceipt,
	before *tapservice.Screen, release func(), refine func(context.Context, *Watched)) *Watched {
	if _, delivered := receipt.(model.DeliveredReceipt); !delivered || call.Track == nil {
		return nil
	}
	watching := *device // its recheck asks the call's Commit: the server settles that for a tail (the sender is gone by then)
	point := *input
	runner, verb, id := v.runner, string(call.Verb), call.RequestID
	explain := call.Env["FROSTLINE_STAGES"] == "1"
	call.Track(func(ctx context.Context) *service.Tail {
		defer release()
		settled, err := runner.SettleAfter(ctx, &watching, receipt)
		if err != nil {
			return nil
		}
		watched := watchedEffect(ctx, runner, &watching, &point, &settled, before, explain)
		if refine != nil {
			refine(ctx, watched)
		}
		return previousTail(verb, id, watched)
	})
	settling := false
	return &Watched{Settled: &settling, SettleNote: deferredNote}
}

// settleLater is handOver for the injector-plan inputs (swipe, key, type, a tap by label): they aim at no element.
func (v *Verbs) settleLater(o *opened, receipt model.ActionReceipt, release func()) *Watched {
	return v.handOver(o.request.Call, &o.device.Call, &model.TapArgs{}, receipt, o.before, release, o.refine)
}

// settleTapLater is handOver for the coordinate tap, which aims at its point.
func settleTapLater(runner *tapservice.Runner, call *service.Request, device *tapservice.Call, input *model.TapArgs,
	receipt model.ActionReceipt, before *tapservice.Screen, release func()) *Watched {
	return (&Verbs{runner: runner}).handOver(call, device, input, receipt, before, release, nil)
}

func previousTail(verb string, id model.RequestID, watched *Watched) *service.Tail {
	body := previousInput{Command: verb, ID: id}
	if watched != nil {
		body.Watched = *watched
	}
	raw, err := json.Marshal(&body)
	if err != nil {
		return nil
	}
	return &service.Tail{JSON: raw, Line: previousLine(verb, watched)}
}

// previousLine is what a human reads for the last input.
func previousLine(verb string, watched *Watched) string {
	if watched == nil {
		return ""
	}
	var said []string
	if effect := watched.Effect; effect != nil {
		switch {
		case is(effect.Navigated):
			said = append(said, "navigated")
		case effect.ScreenChanged:
			said = append(said, "the screen changed")
		case effect.Note != "":
			said = append(said, effect.Note)
		default:
			said = append(said, "no effect")
		}
		if is(effect.Covered) && effect.Target != "" {
			said = append(said, "covered: "+effect.Target)
		}
	}
	if watched.Settled != nil && watched.SettleMS != nil {
		if *watched.Settled {
			said = append(said, fmt.Sprintf("settled in %d ms", *watched.SettleMS))
		} else {
			said = append(said, fmt.Sprintf("still changing after %d ms", *watched.SettleMS))
		}
	}
	return "  ↳ previous " + verb + ": " + strings.Join(said, "; ")
}

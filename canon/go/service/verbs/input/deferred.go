package inputverbs

// The settle an input call does not wait for. By default an input call (tap, type, swipe, key, gesture) watches the screen only
// until the input's first effect, the first sample that changed within the first-change window, and answers then with
// settled:false and first_effect_ms; it hands the rest of the watch to the server (service.Request.Track), which runs it under
// the device's turn. The effect arrives as `previous_input` in the reply of the next call on the device that reads or acts on the
// screen, which first waits for the watch to end. An input that shows no effect within the window has had its whole settle and
// answers as a call that waited. --settle, --strict and `back` keep the whole wait in the call; --expect-* is judged after the
// first effect, with the activity the first-effect watch read.

import (
	"context"
	"encoding/json"
	"fmt"
	"math"
	"strings"

	"frostline/domain/model"
	"frostline/domain/settle"
	"frostline/ports"
	"frostline/service"
	tapservice "frostline/service/tap"
)

// deferredNote is what a reply says in place of the effect.
const deferredNote = "settling in the background: the effect is in `previous_input` of the next look, input or wait on this device " +
	"(--settle waits for it in the call)"

// previousInput is the object a later reply carries for an input that did not wait: the reply's own watch keys, for the call
// that sent it.
type previousInput struct { //nolint:govet // wire key order
	Command string          `json:"cmd"`
	ID      model.RequestID `json:"id"`
	Watched
}

// handOver watches a delivered input until its first effect, then runs the rest of its settle in the server's tail, with the
// call's device as it is now. handed says the tail took the watch (and release) over; the reply then says settled:false and
// first_effect_ms. Not handed, watched is the call's own account: the whole settle of an input that showed no effect in the
// first-change window, or nil for an input a watch cannot follow (a queued plan: nothing has happened yet).
func (v *Verbs) handOver(ctx context.Context, call *service.Request, device *tapservice.Call, input *model.TapArgs,
	receipt model.ActionReceipt, before *tapservice.Screen, release func(),
	refine func(context.Context, *Watched)) (watched *Watched, handed bool, err error) {
	if _, delivered := receipt.(model.DeliveredReceipt); !delivered || call.Track == nil {
		return nil, false, nil
	}
	explain := call.Env["FROSTLINE_STAGES"] == "1"
	first, err := v.runner.FirstEffect(ctx, device, receipt)
	if err != nil {
		return nil, false, err
	}
	if first.Settlement == settle.Sampling && endOf(ctx, device, ports.EndAccountWait) != nil {
		first.Settlement = settle.EvidenceUnavailable // the first effect was the app's end: nothing is left to watch
	}
	if first.Settlement != settle.Sampling { // no effect in the window, or no app any more: the settle ended in the call
		return watchedEffect(ctx, v.runner, device, input, &first, before, explain), false, nil
	}
	watching := *device // its recheck asks the call's Commit: the server settles that for a tail (the sender is gone by then)
	point := *input
	runner, verb, id := v.runner, string(call.Verb), call.RequestID
	call.Track(func(ctx context.Context) *service.Tail {
		defer release()
		settled, err := runner.SettleRest(ctx, &watching, &first) // settle_ms counts from delivery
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
	scale := float64(max(1, device.Snapshot.TimeScale))
	firstMS := int64(math.RoundToEven(float64(first.Stages.Settle) / 1e6 / scale))
	return &Watched{Settled: &settling, FirstEffectMS: &firstMS, SettleNote: deferredNote,
		activity: activitySamples(first.Seen, v.runner.Now())}, true, nil
}

// settleLater is handOver for the injector-plan inputs (swipe, key, type, a tap by label): they aim at no element.
func (v *Verbs) settleLater(ctx context.Context, o *opened, receipt model.ActionReceipt, release func()) (*Watched, bool, error) {
	return v.handOver(ctx, o.request.Call, &o.device.Call, &model.TapArgs{}, receipt, o.before, release, o.refine)
}

// settleTapLater is handOver for the coordinate tap, which aims at its point.
func settleTapLater(ctx context.Context, runner *tapservice.Runner, call *service.Request, device *tapservice.Call,
	input *model.TapArgs, receipt model.ActionReceipt, before *tapservice.Screen, release func()) (*Watched, bool, error) {
	return (&Verbs{runner: runner}).handOver(ctx, call, device, input, receipt, before, release, nil)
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
	if len(watched.AppExit) != 0 {
		return strings.Join(append([]string{"  ↳ previous " + verb + ": " + watched.SettleNote}, watched.Lines()...), "\n")
	}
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

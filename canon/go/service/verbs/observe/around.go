package observeverbs

import (
	"context"
	"encoding/json"
	"maps"
	"slices"
	"time"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/service"
)

// An input verb's --expect-* is judged here, by the same expectation `frostline expect` runs, in two halves around the input:
// the input verb arms it before it sends, and checks it after. The answer and the failure's evidence are `expect`'s, under
// the input verb's name.

var _ service.Expecter = (*Verbs)(nil)

// prepare opens the screen, reads the conditions and arms them; fromNow: no input comes, the command itself waits for them. ok is false when refused is the call's whole outcome.
func (v *Verbs) prepare(ctx context.Context, c *service.Request, r *run, want *service.Conditions, fromNow bool) (e *expectation,
	refused service.Reply, ok bool) {
	obs, refused, ok := v.opened(ctx, c, r, r.verb)
	if !ok {
		return nil, refused, false
	}
	if hold := obs.Scene(ctx); hold != ports.SceneShown { // a backgrounded app keeps its tree: an expectation of it would pass on a screen nobody sees
		return nil, r.failed(inBackground(hold)), false
	}
	geometry := obs.Geometry()
	e = &expectation{run: r, obs: obs, visible: want.Visible, gone: want.Gone, contains: want.Contains, change: want.Change, fromNow: fromNow,
		navigated: want.Navigated, allowUnread: want.AllowUnread, step: "step", width: int(geometry.Width), height: int(geometry.Height)}
	if want.Step != nil && *want.Step != "" {
		e.step = *want.Step
	}
	for _, text := range want.Pixel {
		spec, err := observe.ParsePixel(text, e.width, e.height)
		if err != nil {
			return nil, r.failed(fail("usage", err.Error()).WithStep(nextstep.Help("expect").Hint("for example --pixel 200,300=ff3b30, or --pixel 0,400,402,200=ff3b30~40@2 for a share of an area"))), false
		}
		e.pixels = append(e.pixels, spec)
	}
	timeout, f := r.duration(want.Timeout, expectTimeoutS, "expect timeout", true, false)
	if f != nil {
		return nil, r.failed(f), false
	}
	e.timeout = timeout
	if f = e.arm(ctx); f != nil {
		return nil, r.failed(f), false
	}
	return e, service.Reply{}, true
}

// judging is one input's armed expectation.
type judging struct{ e *expectation }

// Arm implements service.Expecter.
func (v *Verbs) Arm(ctx context.Context, c *service.Request, started time.Time, want *service.Conditions) (service.Expecting, *service.Reply) {
	r := v.begin(c, string(c.Verb))
	r.started = started
	e, refused, ok := v.prepare(ctx, c, r, want, false)
	if !ok {
		return nil, &refused
	}
	return &judging{e: e}, nil
}

// Check implements service.Expecting.
func (j *judging) Check(ctx context.Context, done *service.InputDone) service.Expected {
	e, r := j.e, j.e.run
	if len(done.Moving) == 4 {
		e.moving = &model.Rect{X: done.Moving[0], Y: done.Moving[1], Width: done.Moving[2], Height: done.Moving[3]}
	}
	e.replay(done.Activity)
	var effect struct {
		ScreenChanged bool `json:"screen_changed"`
	}
	e.drawn = json.Unmarshal(done.Effect, &effect) == nil && effect.ScreenChanged
	e.afterInput = true
	answer, f := e.check(ctx, r.call.RunOwnerOnly)
	if f == nil {
		if err := e.obs.Check(ctx); err != nil {
			f = readFailure(err)
		}
	}
	if f == nil {
		var times map[string]service.Duration
		if err := json.Unmarshal(encode(r.echo), &times); err != nil {
			times = nil
		}
		return service.Expected{Met: encode(answer), Times: times}
	}
	for _, name := range slices.Sorted(maps.Keys(done.Durations)) {
		r.echo.set(name, done.Durations[name])
	}
	if done.Effect != nil {
		f.Set("effect", encode(done.Effect))
	}
	if done.TouchesOff != "" {
		f.Set("touches_off", encode(done.TouchesOff))
		f.Message += "; " + done.TouchesOff
	}
	out := r.failed(f)
	out.Started = true // the input was sent, whatever its conditions found
	if out.Err != nil {
		out.Err.Effect = wire.EffectApplied
	}
	return service.Expected{Failed: &out}
}

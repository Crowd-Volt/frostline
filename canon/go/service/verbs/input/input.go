// Package inputverbs holds the verb handlers of the input family: `tap`, `swipe`, `key`, `back` and `type`. Each injects through the
// journal and the device's request log, each input once; all but the tap plan their steps in domain/gesture.
package inputverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"math"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"

	"frostline/api/wire"
	"frostline/domain/gesture"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/internal/sampler"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
	tapservice "frostline/service/tap"
)

// HeldClock is the frame-step take or freeze that holds the device clock.
type HeldClock struct { //nolint:govet // read order
	Step  json.RawMessage `json:"step"`
	ID    string          `json:"id"`
	State string          `json:"state"`
}

// HeldKeys is the run's record of the keys `key --down` left down. A missing record reads as nil.
type HeldKeys interface {
	HeldKeys(ctx context.Context) []byte
	KeepHeldKeys(ctx context.Context, record []byte) error
}

// Device is a device opened for an already authenticated input call.
type Device struct {
	// Keys is the run's held-key record.
	Keys HeldKeys
	// Send is the device that injects the encoded steps, waiting at most await for the injector to play them (zero: publish
	// them and return a queued receipt), and the digest the plan must carry. With a salt the digest is keyed by it: the
	// journal then keeps nothing a typed secret could be guessed from.
	Send func(steps []byte, await time.Duration, salt []byte) (device ports.Device, digest string)
	// ExpireRefs ends the screen's saved refs before an input that is not a plan (the injector's own path ends them).
	ExpireRefs func(context.Context)
	// Held, when set, says a take holds the device clock: the app cannot answer a read until it steps on.
	Held *HeldClock
	// Call is the admitted call, as the tap's.
	Call tapservice.Call
	// Outdated is set when the device's supervisor was started before it took "plan".
	Outdated bool
	// Waiting is set when the frozen device (Held) still holds an input it has not played: it takes no other.
	Waiting bool
}

// InputWaiting refuses an input to a frozen device that still holds the one before: a frozen device plays its input as
// frames are stepped, and inputs sent without a step would only pile up and then replay on resume. Nothing was sent.
func InputWaiting(device string) error {
	f := service.Fail(service.ClassBusy, "the device is frozen and still holds the input before this one, which is played as frames are "+
		"stepped: a frozen device takes one input at a time (nothing was sent)")
	return f.WithStep(nextstep.Frostline("frame", "step", "60").Hint("it plays the held input; then send this one").
		Or(nextstep.Frostline("frame", "resume"))).For(wire.DeviceID(device)).WithText("why", "frozen")
}

// TapHeld is why the Go tap does not serve a tap on a held clock: the input before is unplayed (refused), or the app
// cannot answer a tree read until the clock steps on, so the Python tap queues the plan for the next step at once (lab 3
// v181) instead of waiting out the 10 s read.
func TapHeld(device string, unplayed bool) error {
	if unplayed {
		return InputWaiting(device)
	}
	return &TapFallbackError{Why: "frame-step", Err: errors.New("a frame-step take holds the device clock")}
}

// Backgrounded refuses an input to an app that `device home` sent to the background or `device lock` locked away: the display
// does not show it, so nothing on it is the app's to act on. Nothing was sent.
func Backgrounded(device string, hold ports.SceneHold) error {
	if hold == ports.SceneLocked {
		f := service.Fail(service.ClassBusy, "the device is locked (device lock): nothing of the app is on the screen to act on (nothing was sent)")
		return f.WithStep(nextstep.Frostline("device", "unlock")).For(wire.DeviceID(device)).WithText("why", "locked")
	}
	f := service.Fail(service.ClassBusy, "the app is in the background (device home): nothing of it is on the screen to act on (nothing was sent)")
	return f.WithStep(nextstep.Frostline("device", "foreground")).For(wire.DeviceID(device)).WithText("why", "background")
}

// sceneHold says what holds the device's app out of sight (`device home`, `device lock`). A device whose observer cannot be
// opened is shown: the input's own path then says what is wrong with it.
func (v *Verbs) sceneHold(ctx context.Context, device string) ports.SceneHold {
	if v.screens == nil {
		return ports.SceneShown
	}
	obs, err := v.screens(ctx, model.DeviceID(device))
	if err != nil || obs == nil {
		return ports.SceneShown
	}
	return obs.Scene(ctx)
}

// foregroundOnly is target refusing a tap of an app that `device home` or `device lock` holds out of sight, before the tap is
// aimed.
func (v *Verbs) foregroundOnly(target TapTarget) TapTarget {
	return func(ctx context.Context, call *service.Request) (tapservice.Call, error) {
		if hold := v.sceneHold(ctx, string(call.Device)); hold != ports.SceneShown {
			return tapservice.Call{}, Backgrounded(string(call.Device), hold)
		}
		return target(ctx, call)
	}
}

// restartFirst refuses an input to a device whose supervisor predates "plan": nothing was sent. The app's relaunch keeps
// the supervisor, so the device is stopped and started.
func restartFirst(device string) error {
	f := service.Fail(service.ClassUsage, "this device was started before this update, so it cannot take a swipe or a key yet: stop it and start it again "+
		"(nothing was sent)")
	return f.WithStep(nextstep.StartAgain("(relaunch keeps the old supervisor)")).For(wire.DeviceID(device))
}

// Target opens a device for a call.
type Target func(context.Context, *service.Request) (Device, error)

// Request is one decoded call of an input verb.
type Request struct {
	Call  *service.Request
	Start time.Time
	// check is the expectation to judge once the handler has answered.
	check *pending
}

// Reply is what an input verb answered.
type Reply struct { //nolint:govet // read order
	// Early, when set, is the whole outcome (the app has exited).
	Early *service.Reply
	// Body is the reply object, and Text the line a human reads.
	Body     Body
	Text     string
	Watched  *Watched
	DeviceNS model.HostDurationNS
}

// Body is one of the input verbs' reply objects.
type Body interface {
	end(*footer)
	foot() *footer
}

// Handler is one input verb.
type Handler interface {
	Handle(context.Context, Request) (Reply, error)
}

// Verbs is what the input handlers share.
type Verbs struct { //nolint:govet // read order
	runner *tapservice.Runner
	target Target
	judge  service.Expecter
	// screens opens the reader of the app's whole screen, which `back` picks its target in and judges the step by.
	screens ports.ObserverOpener
	// millisecond is one millisecond of `back`'s own waits; tests shorten it.
	millisecond time.Duration
	typing      Typing
	// clocks opens the device's clock for --frames; nil: this core steps no frames.
	clocks ports.ClockOpener
	// seal makes the file in which a picture goes to the caller, who writes it to --out.
	seal Sealer
	// finder is the search `tap LABEL` looks for its label with.
	finder service.Finder
	// copies bounds the gesture files read for `gesture multitouch`: a read can stay in the kernel after its call ends.
	copies gestureCopies
	// statusBar is the height of the device's status bar, 0 when it is not known.
	statusBar StatusBar
	// now and pause are `type`'s clock; tests run it in virtual time.
	now   func() time.Time
	pause func(context.Context, time.Duration)
	// byPixels holds the devices whose last tap by label its app could not vouch for, so that pixels said whether its target stood still.
	byPixels sync.Map
	// presents says the display's own presents end a poll (set by New: a test's virtual time has no display to ask).
	presents bool
}

// New returns the input verbs over the journaled runner. judge judges --expect-*.
func New(runner *tapservice.Runner, target Target, screens ports.ObserverOpener, judge service.Expecter) *Verbs {
	return &Verbs{runner: runner, target: target, screens: screens, judge: judge, millisecond: time.Millisecond,
		now: time.Now, pause: hold, presents: true}
}

// hold is a fixed delay: the app is given time and nothing says when it is done.
func hold(ctx context.Context, d time.Duration) { _ = sampler.Pause(ctx, d) }

// pollFloor is the soonest a poll returns after it began: a display that presents every frame does not turn a look at the app
// into one per frame. A poll no longer than the floor is a pause: asking the display costs more than the wait it would save.
const pollFloor = 30 * time.Millisecond

// pollSlack is how long past its period a poll lets the display host answer a wait for a present.
const pollSlack = 500 * time.Millisecond

// poll waits before the next look at what the app is doing: until the display presents, or d at most, so that a field that
// updates is read when it was drawn and not up to d later. Without a display record (or in a test's virtual time) it is a pause of
// d; so it is when the display host cannot be asked, so that a broken wait is never a faster loop.
func (v *Verbs) poll(ctx context.Context, obs ports.Observer, d time.Duration) {
	if !v.presents || obs == nil || d <= pollFloor {
		v.pause(ctx, d)
		return
	}
	began := time.Now()
	count, known := obs.Activity(ctx)
	if !known {
		v.pause(ctx, d)
		return
	}
	waitCtx, cancel := context.WithTimeout(ctx, d+pollSlack)
	err := obs.AwaitPresent(waitCtx, count, d)
	cancel()
	if err != nil && ctx.Err() == nil { // the display could not be waited on: the old period, not a tight loop
		hold(ctx, d-time.Since(began))
		return
	}
	if rest := pollFloor - time.Since(began); rest > 0 {
		hold(ctx, rest)
	}
}

// delivery is a plan that may have reached the device: its failure is not "nothing was sent".
type delivery struct {
	err     error
	fields  map[string]any // added to the failure's reply as they are (back's forced tap)
	device  model.HostDurationNS
	started bool
}

func (d *delivery) Error() string { return d.err.Error() }
func (d *delivery) Unwrap() error { return d.err }

// Serve turns an input verb into the core's handler.
func (v *Verbs) Serve(verb Handler) service.Handler {
	return func(ctx context.Context, call *service.Request) (service.Reply, error) {
		request := Request{Call: call, Start: time.Now(), check: &pending{}}
		reply, err := verb.Handle(ctx, request)
		var unmet *service.Reply
		if err == nil && reply.Early == nil {
			unmet = v.conclude(ctx, request, &reply)
		}
		var out service.Reply
		var failed *noEffect
		var sent *delivery
		var stayed *backFailure
		var untyped *typeFailure
		switch {
		case errors.As(err, &untyped):
			out = untyped.outcome(call, request.Start)
			out.DeviceNS = int64(reply.DeviceNS)
		case errors.As(err, &failed):
			out = failed.outcome(call, request.Start)
			out.Started, out.DeviceNS = true, int64(reply.DeviceNS)
		case errors.As(err, &stayed):
			out = stayed.outcome(call, request.Start)
			out.DeviceNS = int64(reply.DeviceNS)
		case errors.As(err, &sent):
			out = writeTapFailureWith(call, request.Start, sent.err, sent.fields)
			out.Started, out.DeviceNS = sent.started, int64(sent.device)
		case err != nil:
			out = writeTapFailure(call, request.Start, err)
		case reply.Early != nil:
			out = *reply.Early
		case unmet != nil:
			out = *unmet
		default:
			out = render(call, &reply)
		}
		return out, nil
	}
}

func render(call *service.Request, reply *Reply) service.Reply {
	raw, err := plainJSON(reply.Body)
	if err != nil {
		return writeTapFailure(call, time.Now(), err)
	}
	if call.Reply == wire.ReplyText {
		if call.Output == wire.OutputJSON {
			_, _ = fmt.Fprintln(call.Stdout, string(raw))
		} else {
			_, _ = fmt.Fprintln(call.Stdout, reply.Text)
			if line := metLine(reply.Body.foot().Expect); line != "" {
				_, _ = fmt.Fprintln(call.Stdout, line)
			}
			if w := reply.Watched; w != nil && w.Effect != nil && w.Effect.ScreenMayBeStale {
				_, _ = fmt.Fprintf(call.Stdout, "  %s\n  Check  %s\n", w.Effect.Note, w.Effect.Check)
			}
			_, _ = fmt.Fprint(call.Stdout, reply.Watched.endLines())
		}
	}
	return service.Reply{Result: raw, DeviceNS: int64(reply.DeviceNS), Started: true}
}

// refusal is a usage error, in the CLI's words.
func refusal(next nextstep.Step, format string, args ...any) error {
	return service.Fail(service.ClassUsage, fmt.Sprintf(format, args...)).WithStep(next)
}

// asRefusal turns a planner's refusal into the CLI's.
func asRefusal(err error) error {
	var usage *gesture.UsageError
	if errors.As(err, &usage) {
		return refusal(usage.Step, "%s", usage.Message)
	}
	return err
}

// text is a number-or-text argument as the caller spelled it.
func text(value *schema.NumberOrText) string {
	switch {
	case value == nil:
		return ""
	case value.Text != nil:
		return *value.Text
	case value.Number != nil:
		return strconv.FormatFloat(*value.Number, 'f', -1, 64)
	}
	return ""
}

func set(flag *bool) bool { return flag != nil && *flag }

// common is what both input verbs take besides their own input.
type common struct {
	hard *float64
	// expect is the call's --expect-*, nil without a condition.
	expect *service.Conditions
	// out is --out, the caller's file for the sheet of --frames.
	out string
	// frames is how many pictures of what the input sets off go on that sheet, 0 for none.
	frames int
	// settle is --settle: the call waits for the screen to settle and answers with the effect. Without it the call answers at
	// the input's first effect and the server runs the rest of the settle (deferred).
	settle bool
	strict bool
	// immediate is an input the call sends on its own account (back's nudge, a scroll): it never watches the screen. No flag asks for it.
	immediate bool
}

// skipsWatch says the call watches nothing after the input: an input the call sends on its own account.
func (c common) skipsWatch(*service.Request) bool { return c.immediate }

// deferred says the call answers at the input's first effect and leaves the rest of the screen's settle to the server: nothing
// asked to see the whole effect in this call (--settle, --strict), and the server can carry the settle
// (service.Request.Track). A call the server cannot follow up waits in the call. --expect-* is judged after the first effect:
// the first change proves the input landed, the judge waits for what was asked, and the next call waits for the rest of the
// settle. An input with no change in the first-change window still has its whole settle in the call before it is judged.
func (c common) deferred(call *service.Request) bool {
	return !c.settle && !c.immediate && !c.strict && call.Track != nil
}

// afterInput is what only the old Python verb did, each with the command that does it after the input; the verb's help for another option.
// There is no second implementation.
func afterInput(verb, flag string) nextstep.Step {
	without := "after the " + verb + " without " + flag
	switch flag {
	case "--only":
		return nextstep.Frostline("look", "--only", "buttons").Hint(without)
	case "--verify-settle":
		return nextstep.Frostline("wait", "--still").Hint(without)
	case "--surprise-key", "--surprise-config", "--keep-target":
		return nextstep.Frostline("look").Hint(without)
	}
	return nextstep.Help(verb)
}

// supported refuses an option this verb does not take. flags are the canonical argv's option tokens (defaults dropped).
func supported(verb string, flags []string, own ...string) error {
	for _, flag := range flags {
		flag, _, _ = strings.Cut(flag, "=")
		if !strings.HasPrefix(flag, "--") || flag == "--" || slices.Contains(own, flag) || slices.Contains(expectFlags(), flag) ||
			slices.Contains([]string{"--settle", "--strict", "--deadline", "--timeout"}, flag) {
			continue
		}
		return refusal(afterInput(verb, flag), "%s %s is not available: run it as its own command after the %s (next); nothing was sent", verb, flag, verb)
	}
	return nil
}

// opened is a call whose device is open.
type opened struct { //nolint:govet // read order
	request Request
	options common
	device  Device
	times   map[string]service.Duration
	before  *tapservice.Screen
	// refine finishes what a settle watched after the call's reply, where the verb's own call would have (swipe's note on
	// a swipe that moved nothing, type's record of the typed text on the settled screen).
	refine func(context.Context, *Watched)
	// coming is asked last, when everything before the input is done (the baseline of a settle takes 20 to 30 ms): true, and nothing is
	// sent (errComing). nil: not asked.
	coming func(context.Context) bool
}

// errComing is an input that was not sent because its target is on its way out of reach (opened.coming).
var errComing = errors.New("the target is on its way out of reach; nothing was sent")

func (o *opened) scale() int64 { return max(1, int64(o.device.Call.Snapshot.TimeScale)) }

// duration resolves one duration the caller gave, in app time, and keeps it for the reply's `time` block under name.
func (o *opened) duration(value, what, name string) (gesture.Time, error) {
	parsed, err := gesture.ParseTime(value, what, "ms", o.scale())
	if err != nil {
		return gesture.Time{}, asRefusal(err)
	}
	o.times[name] = service.Duration{Given: parsed.Given, AppMS: parsed.AppMS, WallMS: parsed.WallMS}
	return parsed, nil
}

// millis is duration as whole app milliseconds.
func (o *opened) millis(value, what, name string) (int64, error) {
	parsed, err := o.duration(value, what, name)
	if err != nil {
		return 0, err
	}
	whole, err := parsed.Millis(what)
	return whole, asRefusal(err)
}

// open opens the device. ok is false when the reply is already whole.
func (v *Verbs) open(ctx context.Context, request Request, options common) (o opened, early *service.Reply, err error) {
	began := time.Now()
	device, err := v.target(ctx, request.Call)
	request.Call.Stages.Add("target", time.Since(began))
	if err != nil {
		return opened{}, nil, err
	}
	if gone := tapAppExited(ctx, request.Call, request.Start, &device.Call); gone != nil {
		return opened{}, gone, nil // nothing is sent to an app that has exited
	}
	if device.Outdated {
		return opened{}, nil, restartFirst(string(request.Call.Device)) // before anything is asked or sent
	}
	request.Call.Stages.Mark()
	hold := v.sceneHold(ctx, string(request.Call.Device))
	request.Call.Stages.Lap("scene")
	if hold != ports.SceneShown {
		return opened{}, nil, Backgrounded(string(request.Call.Device), hold)
	}
	if options.expect != nil {
		early, err := v.arm(ctx, request, options.expect, &device)
		if err != nil || early != nil {
			return opened{}, early, err
		}
	}
	return opened{request: request, options: options, device: device, times: map[string]service.Duration{}}, nil, nil
}

// The injector's wait: its plan's own time on the host, and a margin.
const injectorMargin = 10 * time.Second

// sent is what one injected plan came back with.
type sent struct {
	watched *Watched
	// filmed is the sheet of an input with --frames.
	filmed   *Filmed
	queued   bool
	plan     model.PlanID
	deviceNS model.HostDurationNS
	// stretched is by how many milliseconds the gesture took longer than planned: the app read it late.
	stretched int64
}

func (s *sent) injector() string {
	if s.queued {
		return "queued"
	}
	return "done"
}

// send injects the steps once and, for a call that waits, watches the screen settle.
func (v *Verbs) send(ctx context.Context, o *opened, steps []gesture.Step) (sent, error) {
	var out sent
	call := o.request.Call
	device := &o.device.Call
	if len(steps) == 0 || len(steps) > gesture.MaxSteps {
		return out, refusal(nextstep.Step{}, "the gesture needs %d injector steps, and a plan takes 1..%d; split it", len(steps), gesture.MaxSteps)
	}
	body := gesture.Encode(steps)
	if o.device.Waiting {
		// A repeat of the held call itself is the journal's to answer: it was sent.
		sent, err := v.runner.Sent(ctx, device, call.RequestID)
		if err != nil {
			return out, fmt.Errorf("look up the request: %w", err)
		}
		if !sent {
			return out, InputWaiting(string(call.Device))
		}
	}
	var await time.Duration
	if o.device.Held == nil {
		await = injectorMargin + time.Duration(gesture.Duration(steps)*o.scale())*time.Millisecond
	}
	var taken *film
	if o.options.frames > 0 {
		await = 0 // the plan waits for the frames that are stepped
	}
	backend, digest := o.device.Send(body, await, nil)
	if o.options.frames > 0 {
		var err error
		if taken, err = v.film(ctx, o, backend, gesture.Duration(steps)); err != nil {
			return out, err
		}
		defer taken.clock.Close()
		backend = taken
	}
	// A held clock: the take runs the plan at its next step, so there is no screen to wait for or to read.
	later := o.options.deferred(call) && o.device.Held == nil
	wait := model.WaitSettle
	if o.options.skipsWatch(call) || o.device.Held != nil || later {
		wait = model.WaitImmediate
	}
	release := func() {}
	if (wait == model.WaitSettle || later) && device.Hold != nil {
		end := device.Hold()
		var once sync.Once
		release = func() { once.Do(end) }
	}
	handed := false
	defer func() {
		if !handed {
			release()
		}
	}()
	device.Device, device.RequestID = backend, call.RequestID
	device.Args = model.TapArgs{Wait: wait}
	device.Planned = &model.InputPlan{Session: device.Snapshot.Session, AppEpoch: device.Snapshot.AppEpoch,
		Point: model.Point{Space: model.SpaceDisplay}, Gesture: digest, Route: model.RouteControl, Wait: wait}
	call.Stages.Mark()
	lap := call.Stages.Lap
	switch {
	case wait == model.WaitSettle || later:
		before, cost, err := armSettle(ctx, device)
		if err != nil {
			return out, err
		}
		o.before, out.deviceNS = before, cost
	case o.device.Held == nil:
		o.before = screenBefore(ctx, device) // wait --new compares with the screen before the input
	}
	stay := o.coming != nil && o.coming(ctx)
	lap("arm")
	if stay {
		return out, errComing
	}
	device.SentAt = v.now()
	res, err := v.runner.Run(ctx, device)
	out.deviceNS += res.DeviceNS
	call.Stages.Mark()
	call.Stages.AddRun(&res.Stages)
	if err != nil {
		var typed model.CommandError
		started := res.Receipt != nil || errors.As(err, &typed) && typed.Effect == model.EffectUnknown
		return out, &delivery{err: err, started: started, device: out.deviceNS}
	}
	info, _ := model.ReceiptOf(res.Receipt)
	out.plan, out.stretched = info.InjectorPlan, info.StretchedMS
	_, out.queued = res.Receipt.(model.QueuedReceipt)
	if taken != nil {
		out.filmed = taken.sheet(call, o.options.out, o.device.Call.Geometry)
	}
	if later {
		began := time.Now()
		if out.watched, handed, err = v.settleLater(ctx, o, res.Receipt, release); err != nil {
			return out, &delivery{err: err, started: true, device: out.deviceNS}
		}
		out.deviceNS += model.HostDurationNS(time.Since(began))
		lap("effect")
	}
	if res.Settlement != 0 {
		began := time.Now()
		out.watched = watchEffect(ctx, v.runner, device, &res, o.before, call.Env["FROSTLINE_STAGES"] == "1")
		out.deviceNS += model.HostDurationNS(time.Since(began))
		lap("effect")
		if late := lateDrawOf(out.watched); late > 0 {
			call.Stages.Add("effect", -late)
			call.Stages.Add("late_draw", late)
		}
	}
	return out, nil
}

// footer is the end of every input reply, in the Python reply's key order.
type footer struct { //nolint:govet // wire key order
	// Filmed is the sheet of an input with --frames.
	Filmed *Filmed `json:"frames,omitempty"`
	// Expect is what the call's expectation found, when it had one.
	Expect    json.RawMessage `json:"expect,omitempty"`
	Command   string          `json:"cmd"`
	Millis    float64         `json:"ms"`
	AppMS     *float64        `json:"app_ms,omitempty"`
	TimeScale int64           `json:"time_scale,omitempty"`
	FrameStep *HeldClock      `json:"frame_step,omitempty"`
	Time      *Times          `json:"time,omitempty"`
}

// end closes a reply object with its footer.
func (f *footer) end(closing *footer) { *f = *closing }

func (f *footer) foot() *footer { return f }

func tenth(v float64) float64 { return math.RoundToEven(v*10) / 10 }

// footer closes a reply: cmd, ms, the time block of the durations the call was given, and the take that holds the clock.
func (o *opened) footer(s *sent) *footer {
	out := &footer{Command: string(o.request.Call.Verb), Millis: tenth(float64(time.Since(o.request.Start)) / float64(time.Millisecond)),
		FrameStep: o.device.Held, Filmed: s.filmed}
	if s.watched != nil {
		if settle := settleTime(o.scale()); settle != nil {
			maps.Copy(o.times, settle.Durations)
		}
	}
	if len(o.times) == 0 {
		return out
	}
	out.Time = &Times{Base: "app", Scale: o.scale(), Durations: o.times}
	if o.scale() > 1 {
		app := tenth(out.Millis / float64(o.scale()))
		out.AppMS, out.TimeScale = &app, o.scale()
	}
	return out
}

// noEffect is --strict on an input that changed nothing: exit status 18, as the Python verb's.
type noEffect struct {
	reply map[string]any
	note  string
}

func (e *noEffect) Error() string { return e.note }

func (e *noEffect) outcome(call *service.Request, start time.Time) service.Reply {
	e.reply["cmd"], e.reply["ok"], e.reply["error"], e.reply["message"] = string(call.Verb), false, "no-effect", e.note
	e.reply["ms"] = tenth(float64(time.Since(start)) / float64(time.Millisecond))
	raw, err := json.Marshal(e.reply)
	if err != nil {
		return writeTapFailure(call, start, err)
	}
	f := service.Fail(service.ClassNoEffect, e.note)
	f.Effect = wire.EffectApplied
	return inputFailure(call, f, raw)
}

// strictly fails a --strict call that showed no effect. keep are the reply's own keys the failure repeats.
func (o *opened) strictly(s *sent, keep map[string]any) error {
	if !o.options.strict || !unchanged(s.watched) {
		return nil
	}
	reply := map[string]any{"effect": s.watched.Effect, "settle_ms": s.watched.SettleMS}
	maps.Copy(reply, keep)
	return &noEffect{reply: reply, note: effectNote(s.watched)}
}

// deadline applies --deadline (--timeout), in host seconds.
func deadline(ctx context.Context, options common) (context.Context, context.CancelFunc) {
	if options.hard == nil || *options.hard <= 0 || *options.hard > 3600 {
		return context.WithCancel(ctx)
	}
	return context.WithTimeout(ctx, time.Duration(*options.hard*float64(time.Second)))
}

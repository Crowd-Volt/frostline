// Package inputverbs holds the verb handlers of the input family: `swipe`, `key`, `back` and `type`. Each plans its steps in
// domain/gesture and injects them through the tap's journal and the device's request log, each input once.
package inputverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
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
}

// restartFirst refuses an input to a device whose supervisor predates "plan": nothing was sent. The app's relaunch keeps
// the supervisor, so the device is stopped and started.
func restartFirst(device string) error {
	command := "frostline"
	if device != "" {
		command += " --device " + device
	}
	return &service.InputRefusal{Next: command + " down   (then " + command + " up APP; relaunch keeps the old supervisor)",
		Message: "this device was started before this update, so it cannot take a swipe or a key yet: stop it and start it again " +
			"(nothing was sent)"}
}

// Target opens a device for a call.
type Target func(context.Context, *service.Call) (Device, error)

// Request is one decoded call of an input verb.
type Request struct {
	Call  *service.Call
	Start time.Time
	// check is the expectation to judge once the handler has answered.
	check *pending
	// Stages is where the handler's time went, in nanoseconds.
	Stages map[string]int64
}

// Reply is what an input verb answered.
type Reply struct { //nolint:govet // read order
	// Early, when set, is the whole outcome (the app has exited).
	Early *service.Outcome
	// Body is the reply object, and Text the line a human reads.
	Body     Body
	Text     string
	Watched  *service.Watched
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
	log    *slog.Logger
	judge  service.Expecter
	// screens opens the reader of the app's whole screen, which `back` picks its target in and judges the step by.
	screens ports.ObserverOpener
	// millisecond is one millisecond of `back`'s own waits; tests shorten it.
	millisecond time.Duration
	typing      Typing
	// now and pause are `type`'s clock; tests run it in virtual time.
	now   func() time.Time
	pause func(context.Context, time.Duration)
}

// New returns the input verbs over the journaled runner. judge judges --expect-*.
func New(runner *tapservice.Runner, target Target, screens ports.ObserverOpener, judge service.Expecter, log *slog.Logger) *Verbs {
	return &Verbs{runner: runner, target: target, screens: screens, judge: judge, log: log, millisecond: time.Millisecond,
		now: time.Now, pause: sleep}
}

func sleep(ctx context.Context, d time.Duration) {
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case <-ctx.Done():
	case <-timer.C:
	}
}

// delivery is a plan that may have reached the device: its failure is not "nothing was sent".
type delivery struct {
	err     error
	stages  map[string]int64
	device  model.HostDurationNS
	started bool
}

func (d *delivery) Error() string { return d.err.Error() }
func (d *delivery) Unwrap() error { return d.err }

// Serve turns an input verb into the core's handler.
func (v *Verbs) Serve(verb Handler) service.Handler {
	return func(ctx context.Context, call *service.Call) service.Outcome {
		request := Request{Call: call, Start: time.Now(), Stages: map[string]int64{}, check: &pending{}}
		reply, err := verb.Handle(ctx, request)
		var unmet *service.Outcome
		if err == nil && reply.Early == nil {
			unmet = v.conclude(ctx, request, &reply)
		}
		if v.log != nil {
			ms := make([]any, 0, 2*len(request.Stages)+4)
			ms = append(ms, "verb", string(call.Verb), "device", string(call.Device))
			for _, name := range slices.Sorted(maps.Keys(request.Stages)) {
				ms = append(ms, name+"_ms", request.Stages[name]/int64(time.Millisecond))
			}
			v.log.Info("input stages", ms...)
		}
		var out service.Outcome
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
			out = service.InputFailure(call, request.Start, sent.err)
			out.Started, out.DeviceNS = sent.started, int64(sent.device)
		case err != nil:
			out = service.InputFailure(call, request.Start, err)
		case reply.Early != nil:
			out = *reply.Early
		case unmet != nil:
			out = *unmet
		default:
			out = render(call, &reply)
		}
		out.Stages = request.Stages
		return out
	}
}

func render(call *service.Call, reply *Reply) service.Outcome {
	raw, err := plainJSON(reply.Body)
	if err != nil {
		return service.InputFailure(call, time.Now(), err)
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
		}
	}
	return service.Outcome{Result: raw, DeviceNS: int64(reply.DeviceNS), Started: true}
}

// refusal is a usage error, in the CLI's words.
func refusal(next, format string, args ...any) error {
	return &service.InputRefusal{Message: fmt.Sprintf(format, args...), Next: next}
}

// asRefusal turns a planner's refusal into the CLI's.
func asRefusal(err error) error {
	var usage *gesture.UsageError
	if errors.As(err, &usage) {
		return &service.InputRefusal{Message: usage.Message, Next: usage.Next}
	}
	return err
}

const timeHelp = "frostline help time   (durations are app time; wall:64s gives host time)"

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
	settle *schema.NumberOrText
	hard   *float64
	// expect is the call's --expect-*, nil without a condition.
	expect *service.Conditions
	noWait bool
	strict bool
}

// refused is what only the old Python verb did, each with the command that does it after the input. There is no second
// implementation.
func refused(verb, flag string) string {
	switch flag {
	case "--only":
		return "frostline " + verb + " ..., then frostline look --only buttons"
	case "--verify-settle":
		return "frostline " + verb + " ..., then frostline wait-stable"
	case "--surprise-key", "--surprise-config", "--keep-target":
		return "frostline " + verb + " ... without it, then frostline look   (the screen after the input)"
	}
	return ""
}

// supported refuses an option this verb does not take. flags are the canonical argv's option tokens (defaults dropped).
func supported(verb string, flags []string, own ...string) error {
	for _, flag := range flags {
		flag, _, _ = strings.Cut(flag, "=")
		if !strings.HasPrefix(flag, "--") || flag == "--" || slices.Contains(own, flag) || slices.Contains(expectFlags(), flag) ||
			slices.Contains([]string{"--no-wait", "--settle-timeout", "--strict", "--deadline", "--timeout"}, flag) {
			continue
		}
		next := refused(verb, flag)
		if next == "" {
			next = "frostline " + verb + " --help"
		}
		return refusal(next, "%s %s is not available: run it as its own command after the %s (next); nothing was sent", verb, flag, verb)
	}
	return nil
}

// check refuses a --settle-timeout that does not read, before the device is opened.
func (c common) check() error {
	if service.SettleTimes(c.settle, 1) == nil {
		return refusal(timeHelp, "--settle-timeout '%s': use a number of seconds, 800ms, 1.5s, app:4s or wall:64s", text(c.settle))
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
}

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
func (v *Verbs) open(ctx context.Context, request Request, options common) (o opened, early *service.Outcome, err error) {
	began := time.Now()
	device, err := v.target(ctx, request.Call)
	request.Stages["target"] += int64(time.Since(began))
	if err != nil {
		return opened{}, nil, err
	}
	if gone := service.AppExited(ctx, request.Call, request.Start, &device.Call); gone != nil {
		return opened{}, gone, nil // nothing is sent to an app that has exited
	}
	if device.Outdated {
		return opened{}, nil, restartFirst(string(request.Call.Device)) // before anything is asked or sent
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
	watched  *service.Watched
	queued   bool
	plan     model.PlanID
	deviceNS model.HostDurationNS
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
	call, stages := o.request.Call, o.request.Stages
	device := &o.device.Call
	if len(steps) == 0 || len(steps) > gesture.MaxSteps {
		return out, refusal("", "the gesture needs %d injector steps, and a plan takes 1..%d; split it", len(steps), gesture.MaxSteps)
	}
	body := gesture.Encode(steps)
	var await time.Duration
	if o.device.Held == nil {
		await = injectorMargin + time.Duration(gesture.Duration(steps)*o.scale())*time.Millisecond
	}
	backend, digest := o.device.Send(body, await, nil)
	// A held clock: the take runs the plan at its next step, so there is no screen to wait for or to read.
	wait := model.WaitSettle
	if o.options.noWait || o.device.Held != nil {
		wait = model.WaitImmediate
	}
	release := func() {}
	if wait == model.WaitSettle && device.Hold != nil {
		end := device.Hold()
		var once sync.Once
		release = func() { once.Do(end) }
	}
	defer release()
	device.Device, device.RequestID = backend, call.RequestID
	device.Args = model.TapArgs{Wait: wait}
	device.Planned = &model.InputPlan{Session: device.Snapshot.Session, AppEpoch: device.Snapshot.AppEpoch,
		Point: model.Point{Space: model.SpaceDisplay}, Gesture: digest, Route: model.RouteControl, Wait: wait}
	mark := time.Now()
	lap := func(name string) {
		now := time.Now()
		stages[name] += now.Sub(mark).Nanoseconds()
		mark = now
	}
	switch {
	case wait == model.WaitSettle:
		before, cost, err := service.ArmSettle(ctx, device, o.options.settle)
		if err != nil {
			return out, err
		}
		o.before, out.deviceNS = before, cost
	case o.device.Held == nil:
		o.before = service.ScreenBefore(ctx, device) // wait-for --new compares with the screen before the input
	}
	lap("arm")
	res, err := v.runner.Run(ctx, device)
	out.deviceNS += res.DeviceNS
	mark = time.Now()
	service.Stages(stages, &res.Stages)
	if err != nil {
		var typed model.CommandError
		started := res.Receipt != nil || errors.As(err, &typed) && typed.Effect == model.EffectUnknown
		return out, &delivery{err: err, started: started, stages: stages, device: out.deviceNS}
	}
	info, _ := model.ReceiptOf(res.Receipt)
	out.plan = info.InjectorPlan
	_, out.queued = res.Receipt.(model.QueuedReceipt)
	if res.Settlement != 0 {
		began := time.Now()
		out.watched = service.WatchEffect(ctx, v.runner, device, &res, o.before, call.Env["FROSTLINE_STAGES"] == "1")
		out.deviceNS += model.HostDurationNS(time.Since(began))
		lap("effect")
		if late := service.LateDraw(out.watched); late > 0 {
			stages["effect"] -= late.Nanoseconds()
			stages["late_draw"] += late.Nanoseconds()
		}
	}
	return out, nil
}

// footer is the end of every input reply, in the Python reply's key order.
type footer struct { //nolint:govet // wire key order
	// Expect is what the call's expectation found, when it had one.
	Expect    json.RawMessage `json:"expect,omitempty"`
	Command   string          `json:"cmd"`
	Millis    float64         `json:"ms"`
	AppMS     *float64        `json:"app_ms,omitempty"`
	TimeScale int64           `json:"time_scale,omitempty"`
	FrameStep *HeldClock      `json:"frame_step,omitempty"`
	Time      *service.Times  `json:"time,omitempty"`
}

// end closes a reply object with its footer.
func (f *footer) end(closing *footer) { *f = *closing }

func (f *footer) foot() *footer { return f }

func tenth(v float64) float64 { return math.RoundToEven(v*10) / 10 }

// footer closes a reply: cmd, ms, the time block of the durations the call was given, and the take that holds the clock.
func (o *opened) footer(s *sent) *footer {
	out := &footer{Command: string(o.request.Call.Verb), Millis: tenth(float64(time.Since(o.request.Start)) / float64(time.Millisecond)),
		FrameStep: o.device.Held}
	if s.watched != nil {
		if settle := service.SettleTimes(o.options.settle, o.scale()); settle != nil {
			maps.Copy(o.times, settle.Durations)
		}
	}
	if len(o.times) == 0 {
		return out
	}
	out.Time = &service.Times{Base: "app", Scale: o.scale(), Durations: o.times}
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

const exitNoEffect = 18

func (e *noEffect) outcome(call *service.Call, start time.Time) service.Outcome {
	e.reply["cmd"], e.reply["ok"], e.reply["error"], e.reply["message"] = string(call.Verb), false, "no-effect", e.note
	e.reply["ms"] = tenth(float64(time.Since(start)) / float64(time.Millisecond))
	raw, err := json.Marshal(e.reply)
	if err != nil {
		return service.InputFailure(call, start, err)
	}
	call.LogResult = raw
	if call.Reply == wire.ReplyText {
		_, _ = fmt.Fprintln(call.Stdout, string(raw))
	}
	id, _ := json.Marshal(struct {
		ID model.RequestID `json:"id"`
	}{call.RequestID})
	data, err := json.Marshal(struct {
		ID    model.RequestID `json:"id"`
		Error string          `json:"error"`
		Next  string          `json:"next"`
	}{call.RequestID, "no-effect", ""})
	if err != nil {
		data = id
	}
	return service.Outcome{Code: exitNoEffect, Err: &wire.Error{Code: wire.CodeDeviceFailure, Message: e.note,
		Effect: wire.EffectApplied, Data: data}}
}

// strictly fails a --strict call that showed no effect. keep are the reply's own keys the failure repeats.
func (o *opened) strictly(s *sent, keep map[string]any) error {
	if !o.options.strict || !service.Unchanged(s.watched) {
		return nil
	}
	reply := map[string]any{"effect": s.watched.Effect, "settle_ms": s.watched.SettleMS}
	maps.Copy(reply, keep)
	return &noEffect{reply: reply, note: service.EffectNote(s.watched)}
}

// deadline applies --deadline (--timeout), in host seconds.
func deadline(ctx context.Context, options common) (context.Context, context.CancelFunc) {
	if options.hard == nil || *options.hard <= 0 || *options.hard > 3600 {
		return context.WithCancel(ctx)
	}
	return context.WithTimeout(ctx, time.Duration(*options.hard*float64(time.Second)))
}

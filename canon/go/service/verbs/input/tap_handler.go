package inputverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"math"
	"strconv"
	"strings"
	"sync"
	"time"

	"frostline/api/wire"
	"frostline/domain/budget"
	"frostline/domain/locator"
	"frostline/domain/logs"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/domain/settle"
	domaintap "frostline/domain/tap"
	"frostline/schema"
	"frostline/service"
	tapservice "frostline/service/tap"
)

// TapTarget opens a device for an already authenticated call and returns its scoped tap context.
type TapTarget func(context.Context, *service.Request) (tapservice.Call, error)

// TapOption configures TapHandler.
type TapOption func(*tapOptions)

type tapOptions struct {
	legacy service.LegacyRunner
}

// TapFallback hands a tap to the Python tap when the Go tap fails before it has sent any input for a reason the Python tap
// can still answer: no control socket (a mailbox device), a stale identity, text the tree does not show (Python has OCR),
// a tree that cannot be read before a waiting tap (a dead app: Python says gone), or a frame-step take that holds the device
// clock (Python queues the plan for the take's next step at once). Never after the input starts. Each such tap's reply names
// the reason (service.Reply.Fallback), which the pipeline's one line carries. These are listed fallbacks (ruling 11-26) and go with the
// Python tap's port.
func TapFallback(legacy service.LegacyRunner) TapOption {
	return func(o *tapOptions) { o.legacy = legacy }
}

// TapFallbackError marks a failure before any input that the Python tap can still answer.
type TapFallbackError struct {
	Err error
	// Cut says what the screen it looked at left out, nil for a whole one.
	Cut *observe.TreeCut
	Why string
}

// TextMiss is the failure of a tap on a text that the screen does not show. Python's tap has OCR and a wait for the text to appear: the
// call goes there before any input.
func TextMiss(cut *observe.TreeCut) error {
	return &TapFallbackError{Why: "text-miss", Cut: cut,
		Err: model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, "visible tap text unavailable")}
}

// PickText is the node that `tap --text` aims at. cut is what was not read of the screen: the last match may be in it, so an index that
// counts from the end finds nothing then.
func PickText(nodes []locator.Node, cut *observe.TreeCut, args *schema.TapArgs) (int, error) {
	index, ok := locator.Pick(nodes, locator.LabelQuery{Label: *args.Text, Contains: args.Contains != nil && *args.Contains}, args.Index)
	if !ok || cut != nil && args.Index != nil && *args.Index < 0 {
		return 0, TextMiss(cut)
	}
	return index, nil
}

func (e *TapFallbackError) Error() string { return e.Err.Error() }
func (e *TapFallbackError) Unwrap() error { return e.Err }

// tapFallbackWhy names why a failure before the input goes to the Python tap, or "" when the Go tap answers it.
func tapFallbackWhy(err error) string {
	var marked *TapFallbackError
	var noSession *TapNoSession
	var typed model.CommandError
	switch {
	case errors.As(err, &marked):
		return marked.Why
	case errors.As(err, &noSession):
		return "no-control-socket"
	case errors.As(err, &typed) && typed.Code == model.CodeStaleSession:
		return "stale-identity"
	}
	return ""
}

// TapNative is the tap, ready to register: journaled (a repeated request id is answered by the journal, not injected again),
// run on the caller's live device, and routed per call to the Python tap for what only it does (TapRoute).
func TapNative(runner *tapservice.Runner, target TapTarget, options ...TapOption) service.Native {
	return service.Native{Name: "tap", Handle: TapHandler(runner, target, options...), Route: TapRoute, Repeat: service.Journaled}
}

// TapHandler serves coordinate input using the shared journaled tap workflow.
func TapHandler(runner *tapservice.Runner, target TapTarget, options ...TapOption) service.Handler {
	var opts tapOptions
	for _, option := range options {
		option(&opts)
	}
	return func(ctx context.Context, call *service.Request) (service.Reply, error) {
		start := time.Now()
		// delegate runs the Python tap for a failure before any input; its reply names why, and the Python tap writes its own call record.
		delegate := func(err error) (service.Reply, bool) {
			why := tapFallbackWhy(err)
			if why == "" || opts.legacy == nil {
				return service.Reply{}, false
			}
			out := opts.legacy.Run(ctx, call)
			out.Fallback = why
			return out, true
		}
		args, ok := typedArgs[schema.TapArgs](call.Args)
		if !ok {
			return tapFailure(call.RequestID, &model.InvalidValue{Field: "tap arguments"}), nil
		}
		input, err := coordinateInput(args)
		if err != nil {
			return writeTapFailure(call, start, err), nil
		}
		lap := call.Stages.Lap
		device, err := target(ctx, call)
		lap("target")
		if err != nil {
			if out, ok := delegate(err); ok {
				return out, nil
			}
			return writeTapFailure(call, start, err), nil
		}
		if gone := tapAppExited(ctx, call, start, &device); gone != nil {
			return *gone, nil // the app has exited: the same answer as Python's, before anything is sent
		}
		if input.Point.Space == 0 {
			if device.Resolve == nil {
				return tapFailure(call.RequestID, errTapAim), nil
			}
			input.Point, err = device.Resolve(ctx, args)
			lap("resolve")
			if err != nil {
				if out, ok := delegate(err); ok {
					return out, nil
				}
				return writeTapFailure(call, start, err), nil
			}
		}
		// The settle the call does not wait for: without --settle it answers at the tap's first effect and the server runs the rest
		// of the watch (deferred.go, tails.go). A call the server cannot follow up waits in the call.
		watching := input.Wait == model.WaitSettle
		later := watching && call.Track != nil && !set(args.Settle)
		if later {
			input.Wait = model.WaitImmediate
		}
		release := func() {}
		handed := false // the settle watch took the hold over
		if watching && device.Hold != nil {
			end := device.Hold() // after the target is resolved, and only for a verb that waits for the screen
			var once sync.Once
			release = func() { once.Do(end) }
			defer func() {
				if !handed {
					release()
				}
			}()
		}
		device.Args = input
		device.RequestID = call.RequestID
		var baselineNS model.HostDurationNS
		var before *tapservice.Screen
		if watching {
			var settleErr error
			if before, baselineNS, settleErr = armSettle(ctx, &device); settleErr != nil {
				return tapFailure(call.RequestID, settleErr), nil
			}
			lap("arm")
			if before == nil && opts.legacy != nil {
				release() // the Python tap holds the CPU itself
				if out, ok := delegate(&TapFallbackError{Why: "tree-unreadable", Err: errTapNoTree}); ok {
					return out, nil
				}
			}
		}
		device.SentAt = time.Now()
		res, err := runner.Run(ctx, &device)
		res.DeviceNS += baselineNS
		call.Stages.Mark()
		call.Stages.AddRun(&res.Stages)
		if err != nil {
			out := writeTapFailure(call, start, err)
			out.Started = res.Receipt != nil || out.Err.Effect == wire.EffectUnknown
			out.DeviceNS = int64(res.DeviceNS)
			return out, nil
		}
		tapKeepAction(ctx, &device, &input, before) // the last-action record, which wait --new reads
		var watched *Watched
		if later && res.Receipt != nil {
			probeStart := time.Now()
			if watched, handed, err = settleTapLater(ctx, runner, call, &device, &input, res.Receipt, before, release); err != nil {
				out := writeTapFailure(call, start, err)
				out.Started = true
				return out, nil
			}
			res.DeviceNS += model.HostDurationNS(time.Since(probeStart))
			lap("effect")
		}
		if res.Settlement != 0 {
			probeStart := time.Now()
			watched = watchedEffect(ctx, runner, &device, &input, &res, before, call.Env["FROSTLINE_STAGES"] == "1")
			res.DeviceNS += model.HostDurationNS(time.Since(probeStart))
			lap("effect")
			if watched.lateDraw > 0 { // the watch for a screen that had not drawn is a stage of its own
				call.Stages.Add("effect", -watched.lateDraw)
				call.Stages.Add("late_draw", watched.lateDraw)
			}
		}
		var timing *Times
		if watching && !handed {
			timing = settleTime(int64(device.Snapshot.TimeScale))
		}
		out := writeTapReply(call, &input, device.Geometry.Orientation, &res, start, watched, device.Ready, timing)
		return out, nil
	}
}

func coordinateInput(args *schema.TapArgs) (model.TapArgs, error) {
	selected := args.Text != nil
	ref := args.X != nil && args.X.Text != nil
	if selected && (args.X != nil || args.Y != nil) ||
		ref && args.Y != nil || !selected && !ref && (args.X == nil || args.X.Number == nil || args.Y == nil) {
		return model.TapArgs{}, errTapAim
	}

	// These options require the target or expectation evidence workflows.
	if args.ExpectChange != nil && *args.ExpectChange ||
		len(args.ExpectVisible)+len(args.ExpectGone) != 0 || args.Only != nil ||
		args.Strict != nil && *args.Strict || (len(args.SurpriseConfig) != 0 && string(args.SurpriseConfig) != "null") {
		return model.TapArgs{}, model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, "tap evidence options unavailable")
	}
	if args.Scroll != nil && *args.Scroll != 0 {
		return model.TapArgs{}, model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, "tap --scroll goes with a LABEL")
	}
	if args.Count != nil && *args.Count != 1 {
		return model.TapArgs{}, model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, "double tap unavailable")
	}
	hold := int64(defaultTapHoldMS)
	if args.HoldMs != nil {
		hold = *args.HoldMs
	}
	duration, err := model.NewAppMilliseconds(hold)
	if err != nil {
		return model.TapArgs{}, fmt.Errorf("tap hold: %w", err)
	}
	wait := model.WaitSettle
	var point model.Point
	if !selected && !ref {
		point = model.Point{X: *args.X.Number, Y: *args.Y, Space: model.SpaceInterface}
	}
	return model.TapArgs{Point: point, Hold: duration, Wait: wait}, nil
}

// settleLimitS is how long a call that waits for the screen waits for it to be still, in app seconds.
const settleLimitS = 5

func configureSettle(device *tapservice.Call) error {
	windows, err := settle.WindowsFromApp(device.Snapshot, settleInterval, settleQuiet, settleFirstChange)
	if err != nil {
		return fmt.Errorf("tap settle windows: %w", err)
	}
	limit, err := model.NewAppMilliseconds(settleLimitS * 1000)
	if err != nil {
		return fmt.Errorf("tap settle timeout: %w", err)
	}
	device.SettleLimit, err = budget.WallDuration(limit, device.Snapshot.TimeScale)
	if err != nil {
		return fmt.Errorf("tap settle duration: %w", err)
	}
	device.Windows = windows
	hold, err := budget.WallDuration(loopHold, device.Snapshot.TimeScale)
	if err != nil {
		return fmt.Errorf("tap settle loop: %w", err)
	}
	device.Loop = &settle.LoopPolicy{MaxShare: loopShare, Hold: hold, FromMovement: true}
	return nil
}

// The settle's sampling windows, in app milliseconds: how often the screen is sampled, how long it must stay still to count as
// settled, and how long to wait for the first change after the input.
const (
	settleInterval    model.AppMilliseconds = 67
	settleQuiet       model.AppMilliseconds = 134
	settleFirstChange model.AppMilliseconds = 700
)

// The loop rule of the Python tap (LOOP_SHARE and LOOP_HOLD_S): movement that stays within this share of the content tiles
// for this long, while the rest is still, is a spinner, a caret or a looping banner, and does not hold the wait. The time is longer
// than the system's own controls move once: the glass of a tab bar, a switch or a segmented control moves for up to 1.5 s, and taken
// for a loop it would be left out of what the tap changed.
const (
	loopShare                       = 0.12
	loopHold  model.AppMilliseconds = 2000
)

// coordinateReply keeps the legacy reply's key order (ok, x, y, plan, injector, ..., cmd, ms), so it is not reordered for alignment.
type coordinateReply struct { //nolint:govet // wire key order
	OK          bool              `json:"ok"`
	X           json.Number       `json:"x"`
	Y           json.Number       `json:"y"`
	Plan        model.PlanID      `json:"plan"`
	Injector    string            `json:"injector"`
	Orientation model.Orientation `json:"orientation,omitempty"`
	Watched
	Command string    `json:"cmd"`
	Millis  float64   `json:"ms"`
	Ready   *tapReady `json:"ready,omitempty"`
	nextstep.Said
	// AppMS and TimeScale: on a --time-scale N device the reply also says the app's time (ms is the host's), as Python does.
	AppMS     *float64 `json:"app_ms,omitempty"`
	TimeScale int64    `json:"time_scale,omitempty"`
	Time      *Times   `json:"time,omitempty"`
}

// Times is Python's `time` block of a reply that parsed a duration: every duration the call was given, in app and host time.
type Times struct { //nolint:govet // wire key order
	Base      string                      `json:"base"`
	Durations map[string]service.Duration `json:"durations"`
	Scale     int64                       `json:"scale"`
}

// settleTime is the `time` block of a call that waits: its settle timeout, in both clocks. Python echoes every duration it parses,
// and a waiting call always parses its settle timeout, "5.0".
func settleTime(scale int64) *Times {
	if scale < 1 {
		scale = 1
	}
	app := float64(settleLimitS * 1000)
	return &Times{Base: "app", Scale: scale,
		Durations: map[string]service.Duration{"settle_timeout": {Given: "5.0", AppMS: app, WallMS: app * float64(scale)}}}
}

// tapReady is the reply's account of a tap-ready wait, in Python's keys.
type tapReady struct {
	LastPresent *float64 `json:"last_present_s"`
	WaitS       float64  `json:"wait_s"`
	Waited      bool     `json:"waited"`
	Quiet       bool     `json:"quiet"`
}

func tapCoordinate(value float64) json.Number {
	text := strconv.FormatFloat(value, 'f', -1, 64)
	if !strings.Contains(text, ".") {
		text += ".0"
	}
	return json.Number(text)
}

func writeTapReply(call *service.Request, input *model.TapArgs, orientation model.Orientation, result *tapservice.Result, start time.Time, watched *Watched, ready *tapservice.Ready, timing *Times) service.Reply {
	info, _ := model.ReceiptOf(result.Receipt)
	reply := coordinateReply{Command: "tap", Injector: "done", X: tapCoordinate(input.Point.X), Y: tapCoordinate(input.Point.Y),
		Millis: float64(time.Since(start)) / float64(time.Millisecond), Plan: info.InjectorPlan, OK: true}
	if orientation != model.Portrait {
		reply.Orientation = orientation
	}
	reply.Ready, reply.Said = readyReply(ready)
	if timing != nil {
		reply.Time = timing
		if timing.Scale > 1 {
			app := math.Round(reply.Millis/float64(timing.Scale)*10) / 10
			reply.AppMS, reply.TimeScale = &app, timing.Scale
		}
	}
	if _, queued := result.Receipt.(model.QueuedReceipt); queued {
		reply.Injector = "queued"
	}
	if watched != nil {
		if reply.Watched = *watched; len(watched.AppExit) != 0 {
			reply.Said = watched.Said // the app ended: what the wait before the tap had to say is past
		}
	}
	raw, err := json.Marshal(&reply)
	if err != nil {
		return tapFailure(call.RequestID, err)
	}
	if call.Reply == wire.ReplyText {
		if call.Output == wire.OutputJSON {
			_, _ = fmt.Fprintln(call.Stdout, string(raw))
		} else {
			_, _ = fmt.Fprintf(call.Stdout, "✓ tap %g %g\n", input.Point.X, input.Point.Y)
			if effect := reply.Effect; effect != nil && effect.ScreenMayBeStale {
				_, _ = fmt.Fprintf(call.Stdout, "  %s\n  Check  %s\n", effect.Note, effect.Check)
			}
			_, _ = fmt.Fprint(call.Stdout, watched.endLines())
		}
	}
	return service.Reply{Result: raw, DeviceNS: int64(result.DeviceNS), Started: true}
}

func tapFailure(id model.RequestID, err error) service.Reply { return tapFailureWith(id, err, nil) }

// withFields is v's JSON object with fields added.
func withFields(v any, fields map[string]any) (json.RawMessage, error) {
	raw, err := json.Marshal(v)
	if err != nil || len(fields) == 0 {
		return raw, err //nolint:wrapcheck // the encoder's own error
	}
	object := map[string]any{}
	if err := json.Unmarshal(raw, &object); err != nil {
		return nil, err //nolint:wrapcheck // the encoder's own error
	}
	for key, value := range fields {
		object[key] = value
	}
	return json.Marshal(object) //nolint:wrapcheck // the encoder's own error
}

// tapFailureWith is tapFailure with fields added to the error's data.
func tapFailureWith(id model.RequestID, err error, fields map[string]any) service.Reply {
	var typed model.CommandError
	var invalid *model.InvalidValue
	switch {
	case errors.As(err, &typed):
	case errors.As(err, &invalid):
		typed = model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, invalid.Error())
	default:
		typed = model.Fail(model.CodeDeviceFailure, model.StagePlan, model.EffectNone, "tap failed")
	}
	code := wire.Code(strings.ReplaceAll(typed.Code.String(), "-", "_"))
	effect := wire.EffectNone
	switch typed.Effect {
	case model.EffectNone:
	case model.EffectQueued, model.EffectDelivered:
		effect = wire.EffectApplied
	case model.EffectUnknown:
		effect = wire.EffectUnknown
	}
	data := struct {
		ID model.RequestID `json:"id"`
	}{ID: id}
	raw, _ := withFields(data, fields)
	f := service.FailCode(code, typed.Reason)
	f.Phase, f.Effect, f.Data = typed.Phase.String(), effect, raw
	return f.Outcome()
}

// verbError names the verb that failed when the error itself says nothing a caller can read.
func verbError(command string, err error) error {
	var typed model.CommandError
	var invalid *model.InvalidValue
	if command == "tap" || errors.As(err, &typed) || errors.As(err, &invalid) {
		return err
	}
	return model.Fail(model.CodeDeviceFailure, model.StagePlan, model.EffectNone, command+" failed")
}

var errTapAim = errors.New("tap takes X Y or REF")

var errTapNoTree = errors.New("the screen cannot be read before the tap")

// TapNoSession marks an absent host session for a coordinate command: why there is none (logs.NoSession), or only the device when nothing
// has been started on it.
type TapNoSession struct {
	Device  model.DeviceID
	Message string
	Fields  []logs.Field
}

func (e *TapNoSession) Error() string {
	if e.Message != "" {
		return e.Message
	}
	if e.Device == "" {
		return "no app is running: nothing has been started"
	}
	return "no app is running: nothing has been started on device " + string(e.Device)
}

//nolint:govet // field order is part of the recorded CLI JSON stream.
type tapLegacyError struct {
	Why string `json:"why,omitempty"`
	nextstep.Said
	Screen  []int64          `json:"screen,omitempty"`
	State   *json.RawMessage `json:"state,omitempty"`
	OK      bool             `json:"ok"`
	Command string           `json:"cmd"`
	Error   string           `json:"error"`
	Message string           `json:"message"`
	Millis  float64          `json:"ms"`
}

func writeTapFailure(call *service.Request, start time.Time, err error) service.Reply {
	return writeTapFailureWith(call, start, err, nil)
}

// writeTapFailureWith is writeTapFailure with fields added to the reply and to the typed error's data, its classification kept.
func writeTapFailureWith(call *service.Request, start time.Time, err error, fields map[string]any) service.Reply {
	reply := tapLegacyError{Command: commandOf(call), Message: err.Error(), Millis: float64(time.Since(start)) / float64(time.Millisecond)}
	var missing *TapNoSession
	var outside *domaintap.OutsideScreen
	var staleRef *locator.StaleReference
	var refused *service.Failure
	switch {
	case errors.As(err, &refused) && refused.Class == service.ClassUsage:
		reply.Error = "usage"
		_ = json.Unmarshal(refused.Fields["screen"], &reply.Screen)
		refused.Default(nextstep.Help(reply.Command))
		reply.Said = refused.For(call.Device).Said()
		err = model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, reply.Message)
	case errors.As(err, &refused) && refused.Class == service.ClassBusy:
		reply.Error, reply.Said = "busy", refused.For(call.Device).Said()
		_ = json.Unmarshal(refused.Fields["why"], &reply.Why)
		err = model.Fail(model.CodeBusy, model.StagePlan, model.EffectNone, reply.Message)
	case errors.As(err, &staleRef):
		reply.Said, reply.Error = nextstep.OfKind("stale-ref", "").Said(string(call.Device)), "stale-ref"
		err = model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, reply.Message)
	case errors.As(err, &outside):
		setOutsideScreenReply(&reply, outside, call.Device)
		err = model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, reply.Message)
	case errors.As(err, &missing):
		reply.Error = "no-session"
		fields = missing.say(&reply, fields)
		err = model.Fail(model.CodeStaleSession, model.StagePlan, model.EffectNone, reply.Message)
	case errors.Is(err, errTapAim):
		reply.Said, reply.Error = nextstep.Help("tap").Said(""), "usage"
		err = model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, reply.Message)
	default:
		return tapFailureWith(call.RequestID, verbError(reply.Command, err), fields)
	}
	out := tapFailureWith(call.RequestID, err, fields)
	raw, encodeErr := withFields(&reply, fields)
	if encodeErr == nil {
		out.Row = raw // the call log keeps the reply the Python tap prints
		switch {
		case call.Reply != wire.ReplyText:
		case call.Output != wire.OutputHuman:
			_, _ = fmt.Fprintln(call.Stdout, string(raw))
		default: // a person at a terminal reads what went wrong and what to run, as the other verbs print it
			_, _ = fmt.Fprintf(call.Stdout, "✗ %s\n", humanSentence(reply.Message))
			for _, line := range reply.Lines() {
				_, _ = fmt.Fprintln(call.Stdout, line)
			}
		}
	}
	return out
}

// say puts why there is no session into a reply, and returns the fields of it that the reply has no place for, beside those of the call.
func (e *TapNoSession) say(reply *tapLegacyError, fields map[string]any) map[string]any {
	state := json.RawMessage("null")
	reply.State = &state
	if len(e.Fields) == 0 {
		reply.Why, reply.Said = "never-started", nextstep.OfKind("no-session", "").Said(string(e.Device))
		return fields
	}
	out := maps.Clone(fields)
	if out == nil {
		out = map[string]any{}
	}
	for _, field := range e.Fields {
		switch field.Key {
		case "why":
			_ = json.Unmarshal(field.Value, &reply.Why)
		case "next":
			_ = json.Unmarshal(field.Value, &reply.Next)
		case "hint":
			_ = json.Unmarshal(field.Value, &reply.Hint)
		case "or":
			_ = json.Unmarshal(field.Value, &reply.Or)
		case "state":
			state = field.Value
		default:
			out[field.Key] = field.Value
		}
	}
	return out
}

func setOutsideScreenReply(reply *tapLegacyError, outside *domaintap.OutsideScreen, device wire.DeviceID) {
	x, y := outside.Point.X, outside.Point.Y
	width, height := outside.Width, outside.Height
	reply.Error = "usage"
	reply.Screen = []int64{width, height}
	reply.Message = fmt.Sprintf("point %.6g,%.6g is outside the %dx%d screen (points, not pixels)", x, y, width, height)
	next := framesNext()
	scale := schema.ScaleOf(int(width), int(height))
	k := float64(scale)
	if x >= 0 && x/k < float64(width) && y >= 0 && y/k < float64(height) {
		fixed := []string{fmt.Sprintf("%.0f", math.RoundToEven(x/k)), fmt.Sprintf("%.0f", math.RoundToEven(y/k))}
		reply.Message += fmt.Sprintf(": these look like pixels of a %dx picture; in points they are %s", scale, strings.Join(fixed, " "))
		next = inPoints("tap", fixed, scale)
	}
	reply.Said = next.Said(string(device))
}

// readyReply reports a tap-ready wait the way Python does: the account, and when the screen never went quiet a hint naming the
// switch that taps without waiting. A tap that did not wait reports nothing.
func readyReply(ready *tapservice.Ready) (*tapReady, nextstep.Said) {
	if ready == nil || !ready.Waited {
		return nil, nextstep.Said{}
	}
	out := &tapReady{Waited: true, Quiet: ready.Quiet, WaitS: float64(ready.WaitMS) / 1000}
	if ready.LastPresent >= 0 {
		age := ready.LastPresent.Seconds()
		out.LastPresent = &age
	}
	if ready.Quiet {
		return out, nextstep.Said{}
	}
	return out, nextstep.Words("the screen did not go quiet within 2 s (a video, a game or a spinner keeps it moving) and the tap went anyway: " +
		"FROSTLINE_TAP_READY=0 taps at once, without this wait").Said("")
}

// humanSentence is a refusal's message as a sentence: its first letter upper case and a full stop at the end.
func humanSentence(message string) string {
	message = strings.TrimSpace(message)
	if message == "" {
		return "The tap was refused."
	}
	if r := message[0]; r >= 'a' && r <= 'z' {
		message = string(r-'a'+'A') + message[1:]
	}
	if !strings.HasSuffix(message, ".") && !strings.HasSuffix(message, "?") {
		message += "."
	}
	return message
}

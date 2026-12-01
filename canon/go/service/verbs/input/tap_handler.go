package inputverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"

	"frostline/api/wire"
	"frostline/domain/budget"
	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/settle"
	domaintap "frostline/domain/tap"
	"frostline/ports"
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
	Why string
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
	return service.Native{Name: "tap", Handle: TapHandler(runner, target, options...), Route: TapRoute, Repeat: service.Journaled,
		Gate: service.GrantRequired, OnLiveDevice: true}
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
		// The settle the call does not wait for: it answers after delivery and the server runs the watch (tails.go).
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
			probeStart := time.Now()
			before = readScreen(ctx, &device)
			baselineNS += model.HostDurationNS(time.Since(probeStart))
			lap("tree_before")
			if before == nil && opts.legacy != nil {
				release() // the Python tap holds the CPU itself
				if out, ok := delegate(&TapFallbackError{Why: "tree-unreadable", Err: errTapNoTree}); ok {
					return out, nil
				}
			}
		}
		if watching {
			if settleErr := configureSettle(&device, args.SettleTimeout); settleErr != nil {
				return tapFailure(call.RequestID, settleErr), nil
			}
			probe := ports.EvidenceRequest{Session: device.Snapshot.Session, AppEpoch: device.Snapshot.AppEpoch,
				Channels: ports.ChannelSet(ports.ChannelActivity, ports.ChannelLayerHash), Render: device.Render}
			measureBaseline := time.Now()
			if evidence, observeErr := device.Device.Observe(ctx, probe, device.Budget); observeErr == nil {
				if presented, observed := evidence.(model.Presented); observed && model.ValidateObservation(presented) == nil {
					device.Baseline = &presented
				}
			}
			baselineNS += model.HostDurationNS(time.Since(measureBaseline))
			lap("baseline")
		}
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
		tapKeepAction(ctx, &device, &input, before) // the last-action record, which wait-for --new reads
		var watched *Watched
		if later && res.Receipt != nil {
			watched = settleTapLater(runner, call, &device, &input, res.Receipt, before, release)
			handed = watched != nil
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
		if watching && !later {
			timing = settleTime(args.SettleTimeout, int64(device.Snapshot.TimeScale))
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

	for _, condition := range args.ExpectPixel {
		if !tapPixelSyntax.MatchString(condition) {
			return model.TapArgs{}, &tapPixelSyntaxError{condition: condition}
		}
	}
	noWait := args.NoWait != nil && *args.NoWait
	// These options require the target or expectation evidence workflows.
	if args.ExpectChange != nil && *args.ExpectChange || args.ExpectNavigated != nil && *args.ExpectNavigated ||
		len(args.ExpectVisible)+len(args.ExpectGone)+len(args.ExpectPixel) != 0 || args.Only != nil && !noWait ||
		args.Strict != nil && *args.Strict || args.VerifySettle != nil && *args.VerifySettle || (len(args.SurpriseConfig) != 0 && string(args.SurpriseConfig) != "null") || args.SurpriseKey != nil || len(args.KeepTarget) != 0 {
		return model.TapArgs{}, model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, "tap evidence options unavailable")
	}
	if args.Count != nil && *args.Count != 1 || args.Gap != nil {
		return model.TapArgs{}, model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, "double tap unavailable")
	}
	hold := int64(80)
	if args.Hold != nil {
		hold = *args.Hold
	}
	duration, err := model.NewAppMilliseconds(hold)
	if err != nil {
		return model.TapArgs{}, fmt.Errorf("tap hold: %w", err)
	}
	wait := model.WaitSettle
	if noWait {
		wait = model.WaitImmediate
	}
	var point model.Point
	if !selected && !ref {
		point = model.Point{X: *args.X.Number, Y: *args.Y, Space: model.SpaceInterface}
	}
	return model.TapArgs{Point: point, Hold: duration, Wait: wait}, nil
}

func configureSettle(device *tapservice.Call, timeout *schema.NumberOrText) error {
	windows, err := settle.WindowsFromApp(device.Snapshot, settleInterval, settleQuiet, settleFirstChange)
	if err != nil {
		return fmt.Errorf("tap settle windows: %w", err)
	}
	seconds, wall, err := parseSettleTimeout(timeout)
	if err != nil {
		return err
	}
	if seconds > float64(math.MaxUint32)/1000 {
		return &model.InvalidValue{Field: "tap settle timeout"}
	}
	limit, err := model.NewAppMilliseconds(int64(math.Ceil(seconds * 1000)))
	if err != nil {
		return fmt.Errorf("tap settle timeout: %w", err)
	}
	scale := device.Snapshot.TimeScale
	if wall {
		scale = 1
	}
	device.SettleLimit, err = budget.WallDuration(limit, scale)
	if err != nil {
		return fmt.Errorf("tap settle duration: %w", err)
	}
	device.Windows = windows
	hold, err := budget.WallDuration(loopHold, device.Snapshot.TimeScale)
	if err != nil {
		return fmt.Errorf("tap settle loop: %w", err)
	}
	device.Loop = &settle.LoopPolicy{MaxShare: loopShare, Hold: hold}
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
// for this long, while the rest is still, is a spinner, a caret or a looping banner, and does not hold the wait.
const (
	loopShare                       = 0.12
	loopHold  model.AppMilliseconds = 1000
)

func parseSettleTimeout(value *schema.NumberOrText) (float64, bool, error) {
	if value == nil {
		return 5, false, nil
	}
	if value.Number != nil && *value.Number > 0 {
		return *value.Number, false, nil
	}
	if value.Text != nil {
		text, wall := strings.CutPrefix(*value.Text, "wall:")
		text, _ = strings.CutPrefix(text, "app:")
		number := strings.TrimSuffix(text, "s")
		multiplier := 1.0
		if strings.HasSuffix(number, "m") && strings.HasSuffix(text, "ms") {
			number = strings.TrimSuffix(number, "m")
			multiplier = 0.001
		}
		if parsed, err := strconv.ParseFloat(number, 64); err == nil && parsed > 0 && !math.IsInf(parsed, 0) {
			return parsed * multiplier, wall, nil
		}
	}
	return 0, false, &model.InvalidValue{Field: "tap settle timeout"}
}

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
	Next    string    `json:"next,omitempty"`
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

// settleTime is the `time` block of a tap that waits: its settle timeout, as given and in both clocks. Python echoes every
// duration it parses, and a waiting tap always parses --settle-timeout, whose default is "5.0".
func settleTime(timeout *schema.NumberOrText, scale int64) *Times {
	seconds, wall, err := parseSettleTimeout(timeout)
	if err != nil {
		return nil
	}
	if scale < 1 {
		scale = 1
	}
	given := "5.0"
	if v := timeout; v != nil {
		switch {
		case v.Text != nil:
			given = *v.Text
		case v.Number != nil:
			given = strconv.FormatFloat(*v.Number, 'f', -1, 64)
		}
	}
	app := seconds * 1000
	if wall {
		app /= float64(scale)
	}
	round := func(f float64) float64 { return math.Round(f*1000) / 1000 }
	return &Times{Base: "app", Scale: scale,
		Durations: map[string]service.Duration{"settle_timeout": {Given: given, AppMS: round(app), WallMS: round(app * float64(scale))}}}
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
	reply.Ready, reply.Next = readyReply(ready)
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
		reply.Watched = *watched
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
		}
	}
	return service.Reply{Result: raw, DeviceNS: int64(result.DeviceNS), Started: true}
}

func tapFailure(id model.RequestID, err error) service.Reply {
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
	raw, _ := json.Marshal(data)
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

var tapPixelSyntax = regexp.MustCompile(`^\s*[0-9]+(?:\.[0-9]+)?,[0-9]+(?:\.[0-9]+)?(?:,[0-9]+(?:\.[0-9]+)?,[0-9]+(?:\.[0-9]+)?)?\s*!?=\s*#?[0-9a-fA-F]{6}(?:~[0-9]+)?(?:@[0-9]+(?:\.[0-9]+)?%?)?\s*$`)

type tapPixelSyntaxError struct{ condition string }

func (e *tapPixelSyntaxError) Error() string {
	text := strconv.Quote(e.condition)
	if !strings.ContainsRune(e.condition, '\'') {
		text = "'" + strings.ReplaceAll(text[1:len(text)-1], `\"`, `"`) + "'"
	}
	return "a pixel condition is X,Y=RRGGBB or X,Y,W,H=RRGGBB@SHARE (points; ~T tolerance, != for \"not\"): got " + text
}

// TapNoSession marks an absent host session for a coordinate command.
type TapNoSession struct{ Device model.DeviceID }

func (e *TapNoSession) Error() string {
	if e.Device == "" {
		return "no app is running: nothing has been started"
	}
	return "no app is running: nothing has been started on device " + string(e.Device)
}

//nolint:govet // field order is part of the recorded CLI JSON stream.
type tapLegacyError struct {
	Why     string           `json:"why,omitempty"`
	Next    string           `json:"next"`
	Screen  []int64          `json:"screen,omitempty"`
	State   *json.RawMessage `json:"state,omitempty"`
	OK      bool             `json:"ok"`
	Command string           `json:"cmd"`
	Error   string           `json:"error"`
	Message string           `json:"message"`
	Millis  float64          `json:"ms"`
}

func writeTapFailure(call *service.Request, start time.Time, err error) service.Reply {
	reply := tapLegacyError{Command: commandOf(call), Message: err.Error(), Millis: float64(time.Since(start)) / float64(time.Millisecond)}
	var missing *TapNoSession
	var outside *domaintap.OutsideScreen
	var pixel *tapPixelSyntaxError
	var staleRef *locator.StaleReference
	var refused *service.Failure
	switch {
	case errors.As(err, &refused) && refused.Class == service.ClassUsage:
		reply.Error, reply.Next = "usage", refused.Next
		_ = json.Unmarshal(refused.Fields["screen"], &reply.Screen)
		if reply.Next == "" {
			reply.Next = "frostline " + reply.Command + " --help"
		}
		err = model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, reply.Message)
	case errors.As(err, &staleRef):
		reply.Next, reply.Error = "frostline look --only buttons", "stale-ref"
		err = model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, reply.Message)
	case errors.As(err, &pixel):
		reply.Next = "frostline expect --pixel 200,300=ff3b30   or   --pixel 0,400,402,200=ff3b30~40@2"
		reply.Error = "usage"
		err = model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, reply.Message)
	case errors.As(err, &outside):
		setOutsideScreenReply(&reply, outside)
		err = model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, reply.Message)
	case errors.As(err, &missing):
		reply.Why, reply.Error = "never-started", "no-session"
		state := json.RawMessage("null")
		reply.State = &state
		command := "frostline"
		if missing.Device != "" {
			command += " --device " + string(missing.Device)
		}
		reply.Next = command + " up NAME   (frostline apps lists the names)"
		err = model.Fail(model.CodeStaleSession, model.StagePlan, model.EffectNone, reply.Message)
	case errors.Is(err, errTapAim):
		reply.Next, reply.Error = "frostline tap --help", "usage"
		err = model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, reply.Message)
	default:
		return tapFailure(call.RequestID, verbError(reply.Command, err))
	}
	out := tapFailure(call.RequestID, err)
	raw, encodeErr := json.Marshal(&reply)
	if encodeErr == nil {
		out.Row = raw // the call log keeps the reply the Python tap prints
		if call.Reply == wire.ReplyText {
			_, _ = fmt.Fprintln(call.Stdout, string(raw))
		}
	}
	return out
}

func setOutsideScreenReply(reply *tapLegacyError, outside *domaintap.OutsideScreen) {
	x, y := outside.Point.X, outside.Point.Y
	width, height := outside.Width, outside.Height
	reply.Error = "usage"
	reply.Screen = []int64{width, height}
	reply.Message = fmt.Sprintf("point %.6g,%.6g is outside the %dx%d screen (points, not pixels)", x, y, width, height)
	reply.Next = "frostline ui-tree --compact   (the frames of what is on screen, in points)"
	if x >= 0 && x/3 < float64(width) && y >= 0 && y/3 < float64(height) {
		fixed := fmt.Sprintf("%.0f %.0f", math.RoundToEven(x/3), math.RoundToEven(y/3))
		reply.Message += ": these look like pixels of a 3x picture; in points they are " + fixed
		reply.Next = "frostline tap " + fixed + "   (pixels / 3; ui-tree and look --labels give points)"
	}
}

// readyReply reports a tap-ready wait the way Python does: the account, and when the screen never went quiet a hint naming the
// switch that taps without waiting. A tap that did not wait reports nothing.
func readyReply(ready *tapservice.Ready) (*tapReady, string) {
	if ready == nil || !ready.Waited {
		return nil, ""
	}
	out := &tapReady{Waited: true, Quiet: ready.Quiet, WaitS: float64(ready.WaitMS) / 1000}
	if ready.LastPresent >= 0 {
		age := ready.LastPresent.Seconds()
		out.LastPresent = &age
	}
	if ready.Quiet {
		return out, ""
	}
	return out, "the screen did not go quiet within 2 s (a video, a game or a spinner keeps it moving) and the tap went anyway: FROSTLINE_TAP_READY=0 taps at once, without this wait"
}

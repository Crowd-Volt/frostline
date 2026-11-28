package service

// What the input handlers of service/verbs share with the tap: the settle windows, the effect a reply reports, the run
// records and the CLI's failure objects.

import (
	"context"
	"encoding/json"
	"time"

	"frostline/domain/model"
	"frostline/ports"
	"frostline/schema"
	tapservice "frostline/service/tap"
)

// InputRefusal is a call an input verb refuses before anything is sent, in the CLI's words. Next is the way on (the verb's
// own help when empty); Screen is the screen's size, for a point outside it.
type InputRefusal struct {
	Message string
	Next    string
	Screen  []int64
}

func (e *InputRefusal) Error() string { return e.Message }

// commandOf is the verb a reply's "cmd" names.
func commandOf(call *Call) string {
	if call.Verb == "" {
		return "tap"
	}
	return string(call.Verb)
}

// Watched is the part of a reply that an input which waited for the screen adds: effect, settled, settle_ms.
type Watched = tapWatched

// Times is a reply's `time` block: every duration the call was given, in app and host time.
type Times = tapTime

// Duration is one duration of a Times block.
type Duration = tapDuration

// SwipeArgs is a swipe call's decoded arguments.
func SwipeArgs(args Args) (*schema.SwipeArgs, bool) {
	decoded, ok := args.(schemaArgs)
	if !ok {
		return nil, false
	}
	typed, ok := decoded.typed.(*schema.SwipeArgs)
	return typed, ok && typed != nil
}

// KeyArgs is a key call's decoded arguments.
func KeyArgs(args Args) (*schema.KeyArgs, bool) {
	decoded, ok := args.(schemaArgs)
	if !ok {
		return nil, false
	}
	typed, ok := decoded.typed.(*schema.KeyArgs)
	return typed, ok && typed != nil
}

// BackArgs is a back call's decoded arguments.
func BackArgs(args Args) (*schema.BackArgs, bool) {
	decoded, ok := args.(schemaArgs)
	if !ok {
		return nil, false
	}
	typed, ok := decoded.typed.(*schema.BackArgs)
	return typed, ok && typed != nil
}

// Arrived corrects an effect for a change that showed only after the settle had ended: the screen did change, the tree did,
// and it is another screen, so nothing the effect said about no effect or a stale screen holds.
func Arrived(watched *Watched) {
	if watched == nil || watched.Effect == nil {
		return
	}
	effect, yes := watched.Effect, true
	effect.ScreenChanged, effect.TreeChanged, effect.Navigated = true, &yes, &yes
	effect.ScreenMayBeStale, effect.Note, effect.Check = false, "", ""
}

// SettleTimes is the Times block of a call that waits for the screen: its settle timeout, "5.0" when none was given. It is
// nil when the value does not parse.
func SettleTimes(timeout *schema.NumberOrText, scale int64) *Times { return settleTime(timeout, scale) }

// ArmSettle readies an admitted input that waits for the screen: it reads the screen before the input, sets the settle's
// windows and takes the baseline observation. The screen is nil when the tree cannot be read; the effect then says
// "unknown". It returns what the reads cost the device.
func ArmSettle(ctx context.Context, device *tapservice.Call, timeout *schema.NumberOrText) (*tapservice.Screen, model.HostDurationNS, error) {
	began := time.Now()
	before := readScreen(ctx, device)
	if err := configureSettle(device, timeout); err != nil {
		return nil, 0, err
	}
	probe := ports.EvidenceRequest{Session: device.Snapshot.Session, AppEpoch: device.Snapshot.AppEpoch,
		Channels: ports.ChannelSet(ports.ChannelActivity, ports.ChannelLayerHash), Render: device.Render}
	if evidence, err := device.Device.Observe(ctx, probe, device.Budget); err == nil {
		if presented, observed := evidence.(model.Presented); observed && model.ValidateObservation(presented) == nil {
			device.Baseline = &presented
		}
	}
	return before, model.HostDurationNS(time.Since(began)), nil
}

// ScreenBefore reads the screen before an input that does not wait, for the run's last-action record.
func ScreenBefore(ctx context.Context, device *tapservice.Call) *tapservice.Screen {
	return readScreen(ctx, device)
}

// WatchEffect builds what the reply says after the settle ended. explain adds effect.navigated_by.
func WatchEffect(ctx context.Context, runner *tapservice.Runner, device *tapservice.Call, result *tapservice.Result,
	before *tapservice.Screen, explain bool) *Watched {
	input := model.TapArgs{} // a swipe or a key aims at no element
	return watchedEffect(ctx, runner, device, &input, result, before, explain)
}

// Unchanged reports whether neither the screen nor the tree showed an effect.
func Unchanged(watched *Watched) bool {
	return watched != nil && watched.Effect != nil && !watched.Effect.ScreenChanged && !is(watched.Effect.TreeChanged)
}

// SetEffectNote replaces what the reply says about an input that showed no effect.
func SetEffectNote(watched *Watched, note string) {
	if watched != nil && watched.Effect != nil {
		watched.Effect.Note = note
	}
}

// EffectNote is the effect's note.
func EffectNote(watched *Watched) string {
	if watched == nil || watched.Effect == nil {
		return ""
	}
	return watched.Effect.Note
}

// LateDraw is the part of the settle spent watching a screen that had not drawn yet.
func LateDraw(watched *Watched) time.Duration {
	if watched == nil {
		return 0
	}
	return watched.lateDraw
}

// KeepAction writes the run's last-action record (wait-for --new and the typed-echo filter read it). target is where the
// input ended, in display points, nil for keys.
func KeepAction(ctx context.Context, device *tapservice.Call, kind string, target *[2]float64, before *tapservice.Screen) {
	keepAction(ctx, device, kind, target, before)
}

// AppExited answers an input to a device whose app has exited, before anything is sent. It is nil while the app runs.
func AppExited(ctx context.Context, call *Call, start time.Time, device *tapservice.Call) *Outcome {
	return tapAppExited(ctx, call, start, device)
}

// InputFailure is the outcome and the CLI's failure object of an input verb that failed.
func InputFailure(call *Call, start time.Time, err error) Outcome {
	return writeTapFailure(call, start, err)
}

// Stages folds a run's stages into a call's stage map.
func Stages(into map[string]int64, from *tapservice.Stages) { tapStages(into, from) }

// Conditions are an input's --expect-*, as `frostline expect` takes them: what must hold after the input.
type Conditions struct { //nolint:govet // read order
	Visible, Gone, Pixel        []string
	Timeout                     *schema.NumberOrText
	Step                        *string
	Contains, Change, Navigated bool
}

// Asked reports whether there is a condition. --step, --expect-timeout and --expect-contains alone ask for nothing.
func (c *Conditions) Asked() bool {
	return len(c.Visible) != 0 || len(c.Gone) != 0 || len(c.Pixel) != 0 || c.Change || c.Navigated
}

// InputDone is what an input that was sent says to the judge of its conditions.
type InputDone struct { //nolint:govet // read order
	// Durations are the reply's own time echo, and Effect its effect (nil for an input that did not wait).
	Durations map[string]Duration
	Effect    json.RawMessage
	// Moving is a region that kept moving (x, y, width, height): it says nothing about navigation.
	Moving []int64
}

// Expected is what a judged input found: Met and its durations when every condition holds, else Failed is the call's outcome,
// already answered.
type Expected struct { //nolint:govet // read order
	Met    json.RawMessage
	Times  map[string]Duration
	Failed *Outcome
}

// Expecter judges an input's conditions as `frostline expect` does.
type Expecter interface {
	// Arm runs before the input: it refuses a mistyped condition and keeps the screen --expect-change and
	// --expect-navigated compare with. A non-nil outcome ends the call, already answered, with nothing sent.
	Arm(ctx context.Context, call *Call, started time.Time, conditions *Conditions) (Expecting, *Outcome)
}

// Expecting is an armed Judge's second half.
type Expecting interface {
	// Check waits until the conditions hold after the input.
	Check(ctx context.Context, done *InputDone) Expected
}

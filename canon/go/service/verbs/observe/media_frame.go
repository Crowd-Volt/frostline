package observeverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
)

// frame serves `frostline frame freeze|step|resume|status|stats` (stats is handed to Stats): the device's clocks stand still and frames advance only on request.
// The runner owns the freeze; adapters/pyruntime speaks its protocol in the host-owned control folder (a request to freeze, one command
// at a time to step or resume, the statuses and replies it writes back) and never reads what the device wrote.

const (
	frameStepList   = 60 // frames listed in one step's result (the rest: the steps log)
	frameFreezeNote = "every device clock stands still at b0_ns; nothing renders until `frostline frame step [N]`. Each step moves device time by one frame (1/hz) and asks for one render. Input sent now (tap, swipe, key) goes out at the next step. The device resumes by itself after %ds without a command."
)

// doc is a JSON object of the runner's (see ports.ClockDoc).
type doc = *ports.ClockDoc

// truthy is Python's truth of a JSON value.
func truthy(raw json.RawMessage) bool {
	var v any
	if json.Unmarshal(raw, &v) != nil {
		return false
	}
	switch x := v.(type) {
	case nil:
		return false
	case bool:
		return x
	case float64:
		return x != 0
	case string:
		return x != ""
	case []any:
		return len(x) > 0
	case map[string]any:
		return len(x) > 0
	}
	return true
}

// integer is a JSON value that is a whole number and no boolean.
func integer(raw json.RawMessage) (int, bool) {
	var n json.Number
	if json.Unmarshal(raw, &n) != nil {
		return 0, false
	}
	i, err := strconv.ParseInt(n.String(), 10, 64)
	return int(i), err == nil
}

// orderedDoc reads a JSON object keeping its keys' order.
func orderedDoc(raw json.RawMessage) *object {
	dec := json.NewDecoder(bytes.NewReader(raw))
	if tok, err := dec.Token(); err != nil || tok != json.Delim('{') {
		return nil
	}
	out := newObject()
	for dec.More() {
		keyTok, err := dec.Token()
		key, ok := keyTok.(string)
		if err != nil || !ok {
			return nil
		}
		var value json.RawMessage
		if dec.Decode(&value) != nil {
			return nil
		}
		out.set(key, value)
	}
	return out
}

func (o *object) drop(key string) {
	if o == nil || o.values[key] == nil {
		return
	}
	delete(o.values, key)
	o.keys = slices.DeleteFunc(o.keys, func(k string) bool { return k == key })
}

// frameCall is one call of the frame verb: the device's clock control.
type frameCall struct {
	v   *Verbs
	m   *mediaCall
	dev ports.ClockControl
}

// failed is a clock fault as the verb's own failure: the class and words, and its fields in the order they were reported.
func failed(f *ports.ClockFault) *service.Failure {
	out := fail(f.Kind, f.Message)
	for _, field := range f.Fields {
		out.Set(field.Key, encode(field.Value))
	}
	return out
}

func (fc *frameCall) frozen() doc {
	if d, held := fc.dev.Hold(); held && truthy(d.Get("interactive")) {
		return d
	}
	return nil
}

func joinInts(values []int, limit int) string {
	if values == nil {
		return ""
	}
	parts := make([]string, 0, min(len(values), limit))
	for _, v := range values[:min(len(values), limit)] {
		parts = append(parts, strconv.Itoa(v))
	}
	return strings.Join(parts, ", ")
}

func (v *Verbs) serveFrame(ctx context.Context, c *service.Request) (service.Reply, error) {
	m := v.mediaBegin(c, "frame")
	args, ok := service.TypedArguments(c.Args).(*schema.FrameArgs)
	if !ok {
		return m.r.failed(fail("usage", "invalid frame arguments")), nil
	}
	if deref(args.Action) == "stats" {
		if v.Stats == nil {
			return m.r.failed(fail("device-failed", "this core cannot measure a window")), nil
		}
		return v.Stats(ctx, c) // the lifecycle family's: the device runtime measures it
	}
	rec, _, f := m.session(ctx)
	if f != nil {
		return m.r.failed(f), nil
	}
	if rec == nil || rec.State != "ready" {
		state := "no session"
		if rec != nil && rec.State != "" {
			state = rec.State
		}
		return m.r.failed(fail("no-session", "frame needs a running device ("+state+")").WithStep(nextstep.OfKind("no-session", ""))), nil
	}
	fc, f := v.frameOpen(ctx, m)
	if f != nil || fc == nil {
		return m.r.failed(orNoSession(f)), nil
	}
	defer fc.dev.Close()
	var reply *object
	var artifact *service.Reply
	switch deref(args.Action) {
	case "freeze":
		reply, f = fc.freeze(ctx, args)
	case "step":
		reply, f, artifact = fc.step(ctx, args)
	case "resume":
		reply, f = fc.resume(ctx)
	default:
		reply, f = fc.status(ctx)
	}
	if artifact != nil {
		return *artifact, nil
	}
	if f != nil {
		return m.r.failed(f), nil
	}
	var launched struct{ Variant string }
	_ = json.Unmarshal(rec.raw, &launched)
	if named := status.Navigation(launched.Variant); named != "" {
		reply.set("navigation", named)
	}
	return m.r.finish(reply), nil
}

func (v *Verbs) frameOpen(ctx context.Context, m *mediaCall) (*frameCall, *service.Failure) {
	if v.Frame == nil {
		return nil, fail("device-failed", "this core cannot reach the device's frame control")
	}
	if err := m.c.Commit(); err != nil {
		return nil, denial(&authz.Denial{Message: "authorization changed"})
	}
	dev, err := v.Frame(ctx, model.DeviceID(m.c.Device), ports.Waiter{Now: v.Clock.Now, Wait: v.Clock.Wait})
	if err != nil || dev == nil {
		return nil, readFailure(err)
	}
	return &frameCall{v: v, m: m, dev: dev}, nil
}

func (fc *frameCall) status(ctx context.Context) (*object, *service.Failure) {
	off := fc.dev.Unavailable(ctx)
	if off == nil && fc.dev.Alive() == ports.AliveNo {
		return nil, failed(fc.dev.RunnerGone("frame status"))
	}
	held := fc.frozen()
	unknown, isUnknown := fc.dev.Unknown()
	out := newObject().set("ok", true)
	if isUnknown {
		out.set("frozen", "unknown")
	} else {
		out.set("frozen", held != nil)
	}
	out.set("available", off == nil)
	if off != nil {
		out.set("why", off.Why)
		if off.CoreLacks {
			out.set("code", "core-lacks-d251")
		}
		fc.m.r.way(out, off.Step)
	}
	if isUnknown {
		out.set("clock", "unknown").set("clock_why", unknown)
	}
	if held != nil {
		out.set("id", held.Get("id")).set("index", held.Get("step")).set("state", held.Get("state"))
	}
	return out, nil
}

// frameIdleTimeoutS is how long a freeze holds the clock without a command before it resumes by itself.
const frameIdleTimeoutS = 300

// frameFreezeUsage is what `frame freeze` refuses of its own arguments, whether or not the device has an app.
func frameFreezeUsage(a *schema.FrameArgs) *service.Failure {
	if hz := intOr(a.Hz, 60); hz < 1 || hz > 240 {
		return fail("usage", "--hz is 1..240")
	}
	return nil
}

// frameUsage is the check the server runs before any gate (service.Native.Usage).
func frameUsage(a service.Args) *service.Failure {
	args, ok := service.TypedArguments(a).(*schema.FrameArgs)
	if !ok {
		return nil
	}
	action := deref(args.Action)
	if args.Scale != nil && action != "step" {
		return fail("usage", "--scale is for frame step: the scale its pictures are rendered at").WithStep(nextstep.Frostline("frame", "step", "--scale", "native"))
	}
	if action != "freeze" {
		return nil
	}
	return frameFreezeUsage(args)
}

// frameScale is --scale as the clock takes it: the presented frame (1) unless a larger one is asked for.
func frameScale(a *schema.FrameArgs) int {
	switch deref(a.Scale) {
	case "native":
		return ports.ScaleNative
	case "2":
		return 2
	case "3":
		return 3
	}
	return 1
}

func (fc *frameCall) freeze(ctx context.Context, a *schema.FrameArgs) (*object, *service.Failure) {
	if off := fc.dev.Unavailable(ctx); off != nil {
		if off.CoreLacks {
			return nil, fail("unsupported", off.Why).With("code", encode("core-lacks-d251")).WithStep(nextstep.Update(""))
		}
		return nil, fail("unsupported", "frame stepping is not available here: "+off.Why).WithStep(off.Step)
	}
	if fc.dev.Alive() == ports.AliveNo {
		return nil, failed(fc.dev.RunnerGone("frame freeze"))
	}
	if held, isHeld := fc.dev.Hold(); isHeld {
		if truthy(held.Get("interactive")) && held.Str("state") == "frozen" {
			return fc.m.r.way(newObject().set("ok", true).set("frozen", true).set("already", true).set("id", held.Get("id")).
				set("index", held.Get("step")).set("b0_ns", held.Get("b0_ns")), nextstep.Frostline("frame", "step")), nil
		}
		return nil, fail("busy", "a frame-step take or command holds this device clock").With("code", encode("busy")).WithStep(nextstep.Words("wait for it to end"))
	}
	if why, unknown := fc.dev.Unknown(); unknown {
		return nil, fail("device-failed", "the device clock state is unknown: "+pyText(why)).With("code", encode("clock-unknown")).WithStep(startAgain)
	}
	if f := frameFreezeUsage(a); f != nil {
		return nil, f
	}
	hz, idle := intOr(a.Hz, 60), int64(frameIdleTimeoutS)
	rid, status, fault := fc.dev.Freeze(ctx, int(hz), int(idle))
	if fault != nil {
		return nil, failed(fault)
	}
	return fc.m.r.way(newObject().set("ok", true).set("frozen", true).set("id", rid).set("hz", hz).set("index", -1).set("b0_ns", status.Get("b0_ns")).
		set("idle_timeout_s", idle).set("note", fmt.Sprintf(frameFreezeNote, idle)), nextstep.Frostline("frame", "step")), nil
}

func (fc *frameCall) step(ctx context.Context, a *schema.FrameArgs) (*object, *service.Failure, *service.Reply) {
	n := int(intOr(a.N, 1))
	if n < 1 || n > 600 {
		return nil, fail("usage", "N is 1..600 frames per step command"), nil
	}
	held := fc.frozen()
	var froze *object
	if held == nil {
		var f *service.Failure
		if froze, f = fc.freeze(ctx, a); f != nil {
			return nil, f, nil
		}
		if held = fc.frozen(); held == nil {
			return nil, fail("device-failed", "the device froze but its freeze is no longer there").WithStep(nextstep.Frostline("frame", "status")), nil
		}
	}
	scale := frameScale(a)
	got, final, fault := fc.dev.Step(ctx, held, n, scale)
	if fault != nil {
		return nil, failed(fault), nil
	}
	if final != nil {
		why := final.Str("error")
		switch {
		case truthy(final.Get("resumed")):
			why = "it was resumed"
		case truthy(final.Get("idle_timeout")):
			why = "no command for its idle timeout"
		case why == "":
			why = "unknown"
		}
		return nil, fail("device-failed", fmt.Sprintf("the freeze ended before this step ran (%s); nothing was stepped", why)).With("code", encode("ended")).
			With("take", encode(final.Raw)).WithStep(nextstep.Frostline("frame", "step").Hint("it freezes again first")), nil
	}
	if !truthy(got.Get("ok")) {
		text := got.Str("error")
		if got.Str("code") == "ended" {
			if text == "" {
				text = "the freeze ended"
			}
			return nil, fail("device-failed", text).With("code", encode("ended")).WithStep(nextstep.Frostline("frame", "step").Hint("it freezes again first")), nil
		}
		if text == "" {
			text = "refused"
		}
		return nil, fail("usage", text).WithStep(nextstep.Frostline("frame", "step", "1")), nil
	}
	return fc.stepAnswer(held, got, froze, n, scale, deref(a.Out))
}

func (fc *frameCall) stepAnswer(held doc, got doc, froze *object, n, scale int, out string) (*object, *service.Failure, *service.Reply) {
	id := held.Str("id")
	var frames []*object
	var rawFrames []json.RawMessage
	_ = json.Unmarshal(got.Get("frames"), &rawFrames)
	pngs := tarFiles{}
	defer pngs.close()
	for _, raw := range rawFrames {
		frame := orderedDoc(raw)
		if frame == nil {
			continue
		}
		frame.drop("png")
		index, saved := frame.values["index"], truthy(frame.values["saved"])
		frame.drop("index")
		frame.drop("saved")
		if index == nil {
			index = json.RawMessage("null")
		}
		frame.set("index", index)
		frames = append(frames, frame)
		k, isInt := integer(index)
		if !saved || !isInt || k < 0 || k >= 100000 {
			continue
		}
		name := fmt.Sprintf("%06d.png", k)
		if out != "" {
			if data := fc.dev.PNG(id, k); data != nil {
				if file, err := temp(data); err == nil {
					pngs[name] = file
					frame.set("png", filepath.Join(out, name))
				}
			}
		} else if fc.dev.PNG(id, k) != nil {
			frame.set("png", fc.dev.FramePath(id, k))
		}
	}
	log := fc.dev.StepsLog(id)
	result := newObject()
	for _, key := range []string{"index", "changed", "expected", "presented", "exact", "dropped", "inexact", "inexact_why", "frame_exact", "clock", "wall_s"} {
		result.set(key, got.Get(key))
	}
	result.set("frame_exact", string(got.Get("frame_exact")) == "true")
	if froze != nil {
		result.set("froze_first", true).set("b0_ns", froze.values["b0_ns"]).set("idle_timeout_s", froze.values["idle_timeout_s"])
	}
	var walls []float64
	for _, frame := range frames {
		var wall float64
		if json.Unmarshal(frame.values["wall_ms"], &wall) == nil {
			walls = append(walls, wall)
		}
	}
	result.set("ok", true).set("frozen", true).set("id", id)
	if len(walls) > 0 {
		var sum float64
		for _, w := range walls {
			sum += w
		}
		result.set("wall_ms_per_frame", py(observe.Round(sum/float64(len(walls)), 2)))
	} else {
		result.set("wall_ms_per_frame", nil)
	}
	listed := []*object{}
	if len(frames) > 0 {
		listed = frames[max(0, len(frames)-frameStepList):]
	}
	result.set("frames", listed).set("steps_log", log)
	if len(frames) > frameStepList {
		result.set("frames_listed", fmt.Sprintf("the last %d of %d; every frame is in steps_log", frameStepList, len(frames)))
	}
	var flags []string
	var indexes []int
	for _, frame := range frames {
		if k, ok := integer(frame.values["index"]); ok {
			indexes = append(indexes, k)
		}
	}
	var missing []int
	if len(indexes) > 0 {
		missing = fc.dev.MissingRows(id, slices.Min(indexes), slices.Max(indexes))
	}
	if len(missing) > 0 || len(indexes) != n {
		result.set("steps_log_complete", false)
		flags = append(flags, fmt.Sprintf("steps_log is missing %d of %d rows of this step (frames %s)", len(missing), n, joinInts(missing, 20)))
	}
	var dropped []int
	var droppedRaw []json.RawMessage
	if json.Unmarshal(got.Get("dropped"), &droppedRaw) == nil {
		for _, raw := range droppedRaw {
			k, _ := integer(raw)
			dropped = append(dropped, k)
		}
	}
	if len(dropped) > 0 {
		flags = append(flags, fmt.Sprintf("NOT frame-exact: %d of %s frames were not presented whole (frames %s)", len(dropped), pyText(got.Get("expected")), joinInts(dropped, 20)))
	}
	if string(result.values["frame_exact"]) != "true" {
		var inexact []json.RawMessage
		_ = json.Unmarshal(got.Get("inexact"), &inexact)
		total := fmt.Sprint(n)
		if truthy(got.Get("expected")) {
			total = pyText(got.Get("expected"))
		}
		var reasons []string
		if why := orderedDoc(got.Get("inexact_why")); why != nil {
			for _, key := range why.keys[:min(len(why.keys), 4)] {
				reasons = append(reasons, fmt.Sprintf("%s x%s", key, pyText(why.values[key])))
			}
		}
		text := strings.Join(reasons, "; ")
		if text == "" {
			text = "see frames"
		}
		flags = append(flags, fmt.Sprintf("NOT frame-exact: %d of %s frames were not exact (%s)", len(inexact), total, text))
	}
	if why, unsaved := unsavedFrames(frames); len(unsaved) > 0 {
		flags = append(flags, fmt.Sprintf("NO picture of %d of %d frames (frames %s): %s", len(unsaved), len(frames), joinInts(unsaved, 20), why))
	}
	if len(flags) > 0 {
		result.set("flags", flags)
	}
	if scale != 1 {
		result.set("scale", pictureScale(frames))
	}
	if out != "" {
		if sent := fc.m.sendFolderAs("out", pngs); sent != nil {
			return nil, nil, sent
		}
	}
	return result, nil, nil
}

// unsavedFrames are the frames the runner has no picture of though one was asked for, and its reason for the first.
func unsavedFrames(frames []*object) (why string, unsaved []int) {
	for _, frame := range frames {
		var said string
		if json.Unmarshal(frame.values["unsaved"], &said) != nil || said == "" {
			continue
		}
		if why == "" {
			why = said
		}
		k, _ := integer(frame.values["index"])
		unsaved = append(unsaved, k)
	}
	return why, unsaved
}

// pictureScale is the scale the frames' pictures were rendered at (--scale native: the app's own); null when none was made.
func pictureScale(frames []*object) any {
	for _, frame := range frames {
		if n, ok := integer(frame.values["scale"]); ok {
			return n
		}
	}
	return nil
}

func (fc *frameCall) resume(ctx context.Context) (*object, *service.Failure) {
	if off := fc.dev.Unavailable(ctx); off == nil && fc.dev.Alive() == ports.AliveNo {
		return nil, failed(fc.dev.RunnerGone("frame resume"))
	}
	held := fc.frozen()
	if held == nil { // declarative: already live; a fixed take's hold is not this verb's to end
		if _, taken := fc.dev.Hold(); taken {
			return nil, fail("busy", "a frame-step take holds this device clock; it gives it back when it ends").With("code", encode("busy")).WithStep(nextstep.Words("wait for the take to end"))
		}
		if why, unknown := fc.dev.Unknown(); unknown {
			return nil, fail("device-failed", "the device clock state is unknown: "+pyText(why)).With("code", encode("clock-unknown")).WithStep(startAgain)
		}
		return newObject().set("ok", true).set("frozen", false).set("already", true), nil
	}
	final, fault := fc.dev.Resume(ctx, held)
	if fault != nil {
		return nil, failed(fault)
	}
	rid := held.Str("id")
	if final == nil {
		if final, fault = fc.dev.Ended(ctx, rid, 30*time.Second); fault != nil {
			return nil, failed(fault)
		}
	}
	steps, _ := integer(final.Get("steps"))
	missed, _ := integer(final.Get("missed"))
	inexactSteps, _ := integer(final.Get("inexact_steps"))
	okay := truthy(final.Get("ok"))
	if final.Str("clock") == "unknown" {
		okay = false
	}
	result := newObject().set("ok", okay).set("frozen", false).set("id", rid).set("frames", steps).set("presented", steps-missed).set("expected", steps).
		set("exact", steps-inexactSteps).set("frame_exact", string(final.Get("frame_exact")) == "true").set("released", final.Get("released")).
		set("n_after", final.Get("n_after")).set("clock", final.Get("clock")).set("wall_s", final.Get("wall_s"))
	for _, key := range []string{"inexact", "release_error", "clock_release_error", "cleanup_error", "stalled_k", "error"} {
		if truthy(final.Get(key)) {
			result.set(key, final.Get(key))
		}
	}
	if !okay {
		text := final.Str("error")
		if text == "" {
			var inexact []string
			_ = json.Unmarshal(final.Get("inexact"), &inexact)
			text = strings.Join(inexact, "; ")
		}
		result.set("error", "device-failed").set("message", "the device was not given back cleanly: "+text)
	}
	return result, nil
}

// sendFolderAs gives the caller the files as the folder its slot names. A nil result means it was sent.
func (m *mediaCall) sendFolderAs(slot string, files tarFiles) *service.Reply {
	return m.sendTar(wire.SlotName(slot), files)
}

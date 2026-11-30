// Package observeverbs holds the verbs that wait for the screen and look for things on it: wait-for, wait-stable, find and expect.
// They read the app's whole screen through a ports.Observer and wake on the display's own presentation signal, never on a timer's
// guess; a flag that has no answer here is refused in words.
package observeverbs

import (
	"bytes"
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
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
)

// Clock is the time the waits run on. Now carries a monotonic reading; Wait returns after d or when ctx ends.
type Clock struct {
	Now  func() time.Time
	Wait func(ctx context.Context, d time.Duration) error
}

// RealClock is the host's clock.
func RealClock() Clock {
	return Clock{Now: time.Now, Wait: func(ctx context.Context, d time.Duration) error {
		timer := time.NewTimer(d)
		defer timer.Stop()
		select {
		case <-ctx.Done():
			return fmt.Errorf("wait: %w", ctx.Err())
		case <-timer.C:
			return nil
		}
	}}
}

// Verbs serves the waiting observation verbs for one core.
type Verbs struct {
	// Logs and Facts are what `logs` reads: the box's records and logs, and the accounts its read gate asks about.
	Logs  ports.LogHost
	Facts authz.Facts
	// Report is what `report` reads beyond the logs: the kit and host facts, and the doctor's findings.
	Report ports.ReportHost
	// Autopsy reads a retained run and says what killed it (nil: this box has no autopsy tool).
	Autopsy ports.AutopsyEngine
	// Text reads the text on a frame, for find --drawn's OCR when no match has ink (nil: none).
	Text  ports.TextReader
	Clock Clock
	Open  ports.ObserverOpener
	// Pages moves the screen for find --scroll; nil: this core cannot, and --scroll is refused in words.
	Pages *service.PageSlot
	// URL opens a device for `open-url` and `net probe` (nil: this core serves neither). Probe is what a probe reads of the box and
	// Browser what open-url asks of the lifecycle verbs when a web link needs Safari.
	URL     ports.URLOpener
	Probe   ports.ProbeFacts
	Browser Browser
	// Media reaches a live device's observer for motion start, stop and status (nil: this core cannot).
	Media ports.MediaOpener
	// Frame reaches a device's frame-step control folder for the frame verb (nil: this core cannot).
	Frame ports.ClockOpener
	// live and last are the capture verbs' own memory (media_motion_store.go): a started export's record, and each caller's last stop.
	live    map[string]liveRecord
	last    map[string]*lastStop
	mediaMu sync.Mutex
}

// Natives are the verbs, ready to register. Each is a device read whose read gate (authz.LateReadGate) depends on the session's own
// records: authz defers it, and the call reaches the handler on a deferral. logs applies its gate itself; the others are wrapped
// in the gate by the caller that composes the core (cmd/frostline-core).
func (v *Verbs) Natives() []service.Native {
	read := func(name string, handle service.Handler, live bool) service.Native {
		return service.Native{Name: name, Handle: handle, Repeat: service.ReadOnly, Gate: service.LateRead, OnLiveDevice: live}
	}
	return append([]service.Native{read("wait-for", v.waitFor, false), read("wait-stable", v.waitStable, false), read("find", v.find, false),
		read("expect", v.expect, false), read("logs", v.serveLogs, true), read("audio", v.serveAudio, true), read("report", v.serveReport, false), read("autopsy", v.serveAutopsy, false), v.motionNative(), v.frameNative()}, v.NetNatives()...)
}

// OwnsDevice reports whether the caller may act as the owner of a run in the observation verbs that take the owner's authority (refs
// that authorize input, and owner-only calls). A run the caller owns is theirs. A run with no recorded owner belongs to a box with a
// single user: the admin, root and the service account use it, but a member of a team box must own what they touch. The service's own
// authorization has already decided who may reach the device.
func OwnsDevice(caller *principal.Principal, owner model.Owner) bool {
	if caller.Account == "" || owner == model.Owner(caller.Account) {
		return true
	}
	// An allow-list, so a role added later fails closed.
	switch caller.Role {
	case principal.RoleAdmin, principal.RoleRoot, principal.RoleService:
		return owner == ""
	case principal.RoleMember:
		return false
	}
	return false
}

// exitCode is the Python CLI's exit code for an error name.
func exitCode(kind string) int {
	switch kind {
	case "usage", "permission":
		return 2
	case "no-session", "stale-session":
		return 3
	case "busy":
		return 4
	case "timeout":
		return 5
	case "gone":
		return 6
	case "not-found":
		return 7
	case "unsupported", "no-first-frame":
		return 12
	case "launch-failed":
		return 8
	case "disk":
		return 9
	case "verify":
		return 10
	case "full":
		return 4
	case "internal":
		return 22
	case "ambiguous":
		return 13
	case "audit":
		return 14
	case "expectation":
		return 16
	case "device-failed":
		return 20
	case "evidence-unavailable", "tool-failed":
		return 21
	}
	return 1
}

// object is a JSON object that keeps the order its keys were set in, as the Python CLI's dicts do.
type object struct {
	values map[string]json.RawMessage
	keys   []string
}

func newObject() *object { return &object{values: map[string]json.RawMessage{}} }

func encode(v any) json.RawMessage {
	var out bytes.Buffer
	enc := json.NewEncoder(&out)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(v); err != nil {
		return json.RawMessage("null")
	}
	return bytes.TrimRight(out.Bytes(), "\n")
}

func (o *object) set(key string, v any) *object {
	if o == nil {
		return nil
	}
	raw, ok := v.(json.RawMessage)
	if !ok {
		raw = encode(v)
	}
	if _, present := o.values[key]; !present {
		o.keys = append(o.keys, key)
	}
	o.values[key] = raw
	return o
}

func (o *object) has(key string) bool { return o != nil && o.values[key] != nil }

// MarshalJSON writes the keys in the order they were set.
func (o *object) MarshalJSON() ([]byte, error) {
	var out bytes.Buffer
	out.WriteByte('{')
	for i, key := range o.keys {
		if i != 0 {
			out.WriteByte(',')
		}
		out.Write(encode(key))
		out.WriteByte(':')
		out.Write(o.values[key])
	}
	out.WriteByte('}')
	return out.Bytes(), nil
}

// py is a float as Python's json prints it.
func py(v float64) json.RawMessage { return encode(observe.PyFloat(v)) }

func pyList(values []float64) json.RawMessage {
	list := make([]observe.PyFloat, len(values))
	for i, v := range values {
		list[i] = observe.PyFloat(v)
	}
	return encode(list)
}

// failure is a Python Fail: an error name, a message, and the fields the answer carries beside them.
type failure struct {
	extra   *object
	kind    string
	message string
	// after is what a human reads below the sentence: the lines of a probe that did not pass.
	after []string
	gate  bool // the read gate's refusal (permission, or no-session for a device nobody has started)
}

func fail(kind, message string) *failure {
	return &failure{kind: kind, message: message, extra: newObject()}
}

func (f *failure) with(key string, v any) *failure { f.extra.set(key, v); return f }

// run is one call of one verb: the arguments' decoded form, the timings and the answer under construction.
type run struct {
	call    *service.Request
	clock   Clock
	echo    *object
	started time.Time
	verb    string
	lines   []string // the readable answer of a verb whose text is written elsewhere (autopsy's)
	scale   int64
}

func (v *Verbs) begin(c *service.Request, verb string) *run {
	return &run{call: c, clock: v.Clock, verb: verb, started: v.Clock.Now(), scale: 1, echo: newObject()}
}

var durationText = regexp.MustCompile(`^\s*(?:(app|wall)\s*:\s*)?(\d+(?:\.\d+)?)\s*(ms|s)?\s*$`)

// duration is the app-time value of a duration argument in unit seconds (true) or milliseconds, as Python's dur(): a bare number is in
// the unit, "800ms" and "1.5s" say theirs, "wall:64s" is host time divided by the time scale. It records the answer's time echo.
func (r *run) duration(value *schema.NumberOrText, fallback float64, what string, seconds, integer bool) (float64, *failure) {
	defaultInteger := integer
	var text, given string
	switch {
	case value == nil:
		text, given = strconv.FormatFloat(fallback, 'f', -1, 64), pyNumber(fallback, defaultInteger)
	case value.Number != nil:
		// the front sends the default as a number too: that spelling is the default's own
		text, given = strconv.FormatFloat(*value.Number, 'f', -1, 64), pyNumber(*value.Number, !seconds || defaultInteger && *value.Number == fallback)
	case value.Text != nil:
		text, given = *value.Text, strings.TrimSpace(*value.Text)
	}
	match := durationText.FindStringSubmatch(text)
	if match == nil {
		return 0, fail("usage", fmt.Sprintf("%s %s: use a number of %s, 800ms, 1.5s, app:4s or wall:64s", what, observe.PyRepr(text),
			map[bool]string{true: "seconds", false: "ms"}[seconds])).with("next", "frostline help time   (durations are app time; wall: gives host time)")
	}
	number, _ := strconv.ParseFloat(match[2], 64)
	unit := match[3]
	if unit == "" {
		unit = map[bool]string{true: "s", false: "ms"}[seconds]
	}
	ms := number
	if unit == "s" {
		ms *= 1000
	}
	app := ms
	if match[1] == "wall" {
		app = ms / float64(r.scale)
	}
	r.echo.set(strings.ReplaceAll(strings.ReplaceAll(strings.TrimLeft(what, "-"), " ", "_"), "-", "_"), newObject().
		set("app_ms", observe.PyFloat(roundMillis(app))).set("wall_ms", observe.PyFloat(roundMillis(app*float64(r.scale)))).set("given", given))
	if seconds {
		return app / 1000, nil
	}
	return app, nil
}

func pyNumber(v float64, integer bool) string {
	if integer || v != math.Trunc(v) {
		return strconv.FormatFloat(v, 'f', -1, 64)
	}
	return strconv.FormatFloat(v, 'f', 1, 64)
}

// roundMillis is v to three places, as Python's round(v, 3).
func roundMillis(v float64) float64 { return math.RoundToEven(v*1000) / 1000 }

// finish adds what the Python CLI adds to every answer (ms, the app's time on a scaled device, the durations given) and writes it.
func (r *run) finish(reply *object, failed *failure) service.Reply {
	ms := float64(r.clock.Now().Sub(r.started).Microseconds()) / 1000
	if failed == nil {
		reply.set("cmd", r.verb)
	}
	reply.set("ms", py(math.Round(ms*10)/10))
	if r.scale > 1 {
		reply.set("app_ms", py(math.Round(ms/float64(r.scale)*10)/10)).set("time_scale", r.scale)
	}
	if len(r.echo.keys) != 0 {
		reply.set("time", newObject().set("base", "app").set("scale", r.scale).set("durations", r.echo))
	}
	body := encode(reply)
	out := r.answer(reply, failed, body)
	out.Row = body // the call log keeps what the CLI prints
	return out
}

// answer is the outcome of a finished answer: its text on stdout, or its typed result, or the failure object.
func (r *run) answer(reply *object, failed *failure, body json.RawMessage) service.Reply {
	c := r.call
	if failed == nil {
		switch {
		case c.Reply == wire.ReplyText && c.Output == wire.OutputHuman:
			return r.human(reply)
		case c.Reply == wire.ReplyTyped:
			if len(body) > wire.MaxFrame-4096 {
				return service.Reply{Code: 21, Err: &wire.Error{Code: wire.CodeEvidenceUnavailable, Message: "the " + r.verb + " result exceeds the typed reply limit"}}
			}
			return service.Reply{Started: true, Result: body}
		}
		if _, err := fmt.Fprintln(c.Stdout, string(body)); err != nil {
			return service.Reply{Code: 20, Err: &wire.Error{Code: wire.CodeDeviceFailure, Message: "could not write " + r.verb}}
		}
		return service.Reply{Started: true}
	}
	exit := exitCode(failed.kind)
	code := wire.CodeDeviceFailure
	switch failed.kind {
	case "timeout":
		code = wire.CodeDeadline
	case "usage":
		code = wire.CodeUsage
	case "busy", "full":
		code = wire.CodeBusy
	case "no-session":
		code = wire.CodeNoSession
	case "stale-session":
		code = wire.CodeStaleSession
	case "permission":
		code = wire.CodeDenied
	case "evidence-unavailable":
		code = wire.CodeEvidenceUnavailable
	}
	var nextText string
	_ = json.Unmarshal(failed.extra.values["next"], &nextText)
	out := service.Reply{Code: exit, Err: &wire.Error{Code: code, Message: failed.message, Effect: wire.EffectNone, Data: body}}
	switch {
	case c.Reply != wire.ReplyText:
	case c.Output == wire.OutputJSON:
		_, _ = fmt.Fprintln(c.Stdout, string(body))
	default:
		_, _ = fmt.Fprintf(c.Stderr, "x %s\n", failed.message)
		for _, line := range failed.after {
			_, _ = fmt.Fprintln(c.Stderr, line)
		}
		if nextText != "" {
			_, _ = fmt.Fprintf(c.Stderr, "  Next:  %s\n", nextText)
		}
	}
	return out
}

// defaultNext is the next step an error that names none gets (frostline_core.NEXT_BY_KIND).
func defaultNext(kind, verb string) string {
	switch kind {
	case "expectation":
		return "open the screenshot named in this error; the step before it did not do what the drive assumed"
	case "timeout":
		return "frostline screenshot, then frostline wait-for LABEL --timeout 20 (or wait-stable --timeout 20)"
	case "not-found":
		return "frostline ui-tree --compact   (the visible labels), or wait-for LABEL --timeout 10"
	case "usage":
		return "frostline " + verb + " --help"
	case "gone":
		return "frostline doctor --last   (why the app exited), then frostline up NAME"
	case "ambiguous":
		return "add --index N or a longer label"
	case "device-failed":
		return "frostline status   (is the app still up?), then repeat; frostline doctor --last if it repeats"
	case "permission":
		return "write under /tmp, e.g. frostline " + verb + " /tmp/out"
	}
	return ""
}

// failed is finish for a failure: the answer is ok false, the command, the error and its message, then the fields.
func (r *run) failed(f *failure) service.Reply {
	if !f.extra.has("next") {
		if next := defaultNext(f.kind, r.verb); next != "" {
			f.extra.set("next", next)
		}
	}
	reply := newObject()
	for _, key := range f.extra.keys {
		reply.set(key, f.extra.values[key])
	}
	reply.set("ok", false).set("cmd", r.verb).set("error", f.kind).set("message", f.message)
	return r.finish(reply, f)
}

// human is the readable line of an answer.
func (r *run) human(reply *object) service.Reply {
	if reply == nil {
		return service.Reply{Started: true}
	}
	var text string
	switch r.verb {
	case "wait-stable":
		var still bool
		_ = json.Unmarshal(reply.values["still"], &still)
		text = "✓ Screen is still"
		if !still {
			var note string
			_ = json.Unmarshal(reply.values["note"], &note)
			text = "✓ " + sentence(note, "still animating")
		}
	case "find":
		text = findLines(reply)
	case "logs":
		text = logsHuman(reply)
	case "forward":
		text = forwardHuman(reply)
	case "net":
		text = strings.Join(netLines(reply), "\n")
	case "open-url":
		text = openURLLine(reply)
	case "report":
		text = reportHuman(reply)
	case "autopsy":
		text = strings.Join(r.lines, "\n")
	default:
		text = "✓ " + r.verb
		var label string
		if json.Unmarshal(reply.values["label"], &label) == nil && label != "" {
			text += " " + label
		}
		if reply.has("gone") {
			text += " (gone)"
		}
	}
	if _, err := fmt.Fprintln(r.call.Stdout, text); err != nil {
		return service.Reply{Code: 20, Err: &wire.Error{Code: wire.CodeDeviceFailure, Message: "could not write " + r.verb}}
	}
	return service.Reply{Started: true}
}

func sentence(text, fallback string) string {
	if text == "" {
		text = fallback
	}
	return strings.ToUpper(text[:1]) + text[1:]
}

// opened is a device's observer for a call that passed its checks; when it did not, ok is false and out is the answer.
func (v *Verbs) opened(ctx context.Context, c *service.Request, r *run, verb string) (obs ports.Observer, out service.Reply, ok bool) {
	if err := c.Commit(); err != nil {
		return nil, service.Reply{Code: 2, Err: &wire.Error{Code: wire.CodeDenied, Message: verb + " authorization changed"}}, false
	}
	opened, err := v.Open(ctx, model.DeviceID(c.Device))
	if err != nil || opened == nil {
		return nil, r.failed(readFailure(err)), false
	}
	if c.RunOwnerOnly && !OwnsDevice(&c.Principal, opened.Owner()) {
		return nil, service.Reply{Code: 2, Err: &wire.Error{Code: wire.CodeDenied, Message: "the run is private to its owner"}}, false
	}
	r.scale = opened.TimeScale()
	return opened, service.Reply{}, true
}

// readFailure is the answer to a read of the screen that did not come.
func readFailure(err error) *failure {
	var read *ports.ReadError
	if err == nil || !errors.As(err, &read) || read == nil {
		text := "no answer"
		if err != nil {
			text = err.Error()
		}
		return fail("device-failed", "the screen could not be read: "+text)
	}
	switch read.Kind {
	case ports.ReadNoSocket:
		return fail("evidence-unavailable", "nothing serves this device's observer socket (an older kit launched it, or its supervisor stopped)").
			with("why", "evidence-unavailable").with("next", "frostline relaunch   (restarts the app and keeps its data)")
	case ports.ReadRelaunching:
		return fail("no-session", "the device is relaunching").with("next", "frostline wait-stable   (then try again)")
	case ports.ReadNoSession:
		return fail("no-session", "no current device session").with("next", "frostline up NAME   (frostline apps lists the names; frostline status says what is running)")
	case ports.ReadStale:
		return fail("stale-session", "the device session changed while observing").with("next", "frostline status   (the session changed), then repeat")
	case ports.ReadStalled:
		return stallFailure(read)
	case ports.ReadTimedOut:
		return fail("timeout", "the observation timed out").with("next", "frostline screenshot, then frostline wait-for LABEL --timeout 20 (or wait-stable --timeout 20)")
	case ports.ReadFailed:
	}
	return fail("device-failed", "the resident could not observe the device").with("next", "frostline status   (is the app still up?), then repeat; frostline doctor --last if it repeats")
}

const relaunchAdvice = "if reads keep timing out, frostline relaunch restarts the app and keeps its data"

// stallFailure says why a read timed out: not picked up, not started by the app's main thread, blocked, or started and not finished.
func stallFailure(read *ports.ReadError) *failure {
	waited := read.WaitedMS / 1000
	f := fail("timeout", "").with("read_state", read.State).with("waited_ms", int64(math.Round(read.WaitedMS)))
	switch read.State {
	case "no-pickup":
		f.message = fmt.Sprintf("the in-app observer did not pick the read up in %.1f s (it is not running)", waited)
		f.with("next", "frostline screenshot (to see the screen), then frostline relaunch (restarts the app, keeps its data)")
	case "blocked":
		f.message = "the app's main thread has not started this read or the one before it (blocked)"
		f.with("next", "frostline relaunch (restarts the app, keeps its data); retrying only helps if the app is busy rather than blocked")
	case "queued":
		f.message = fmt.Sprintf("the app's main thread has not started the read after %.1f s (busy or blocked)", waited)
		f.with("next", "retry in a moment (frostline status shows how busy the host is), or frostline wait-for LABEL --timeout 20, which waits longer; "+relaunchAdvice)
	default:
		f.message = fmt.Sprintf("the app's main thread has not finished the read after %.1f s (busy or blocked)", waited)
		if read.HasQueued {
			queued := int64(math.Round(read.QueuedMS))
			f.with("queued_ms", queued)
			f.message = fmt.Sprintf("the read started after %.1f s in the app's main-thread queue and has not finished after %.1f s (busy or blocked)", float64(queued)/1000, waited)
		}
		f.with("next", "retry in a moment, or frostline ui-tree --compact to read less; "+relaunchAdvice)
	}
	return f
}

// treeWait reads the screen when the display has presented since the last read, and waits on the display's own signal otherwise: no
// poll. A read is forced every two seconds.
type treeWait struct {
	obs    ports.Observer
	clock  Clock
	screen *ports.Screen
	at     time.Time
	// deadline bounds every read: a read that has not finished by then is not waited for.
	deadline time.Time
	period   time.Duration
	runS     float64
	reads    int
	checks   int
	seen     uint64
	seenOK   bool
	fresh    bool
}

const (
	treeWaitCheck  = 100 * time.Millisecond
	treeWaitForce  = 2 * time.Second
	treeWaitBudget = 0.06
	treeWaitMax    = time.Second
)

func newTreeWait(obs ports.Observer, clock Clock, period time.Duration) *treeWait {
	return &treeWait{obs: obs, clock: clock, period: period}
}

func (t *treeWait) gap() time.Duration {
	gap := time.Duration(t.runS / treeWaitBudget * float64(time.Second))
	return min(treeWaitMax, max(t.period, gap))
}

func (t *treeWait) due(now time.Time, count uint64, known bool) bool {
	switch {
	case t.screen == nil || !known || !t.seenOK:
		return true
	case now.Sub(t.at) >= treeWaitForce:
		return true
	}
	return count != t.seen && now.Sub(t.at) >= t.gap()
}

// read is the screen: a new read when the display presented since the last one (or force), else the last one.
func (t *treeWait) read(ctx context.Context, force, all bool) (ports.Screen, error) {
	t.checks++
	count, known := t.obs.Activity(ctx) // before the read: a frame presented during it is not missed
	now := t.clock.Now()
	t.fresh = force || t.due(now, count, known)
	if t.fresh {
		readCtx := ctx
		if !t.deadline.IsZero() {
			var cancel context.CancelFunc
			readCtx, cancel = context.WithDeadline(ctx, t.deadline)
			defer cancel()
		}
		screen, err := t.obs.Read(readCtx, all)
		if err != nil {
			return ports.Screen{}, err
		}
		t.screen = &screen
		t.reads++
		t.seen, t.seenOK, t.at = count, known, t.clock.Now()
		t.runS = screen.RunMS / 1000
	}
	if t.screen == nil {
		return ports.Screen{}, nil
	}
	return *t.screen, nil
}

// last is the newest screen for a final answer: one more read when the last check reused an older one.
func (t *treeWait) last(ctx context.Context, all bool) (ports.Screen, error) {
	if t.fresh && t.screen != nil {
		return *t.screen, nil
	}
	return t.read(ctx, true, all)
}

// pause waits for the display to present again, at most remaining and at most until the next forced read.
func (t *treeWait) pause(ctx context.Context, remaining time.Duration) {
	remaining = max(remaining, 0)
	if !t.seenOK {
		_ = t.clock.Wait(ctx, min(t.period, remaining)) // no display record to wake on
		return
	}
	now := t.clock.Now()
	if wait := t.at.Add(t.gap()).Sub(now); wait > 0 {
		_ = t.clock.Wait(ctx, min(wait, remaining)) // the last read is too new to read again
		return
	}
	wait := min(remaining, max(t.at.Add(treeWaitForce).Sub(now), time.Millisecond), time.Second)
	_ = t.obs.AwaitPresent(ctx, t.seen, wait)
}

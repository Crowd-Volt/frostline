// Package observeverbs holds the verbs that wait for the screen and look for things on it: wait, wait --still, find and expect.
// They read the app's whole screen through a ports.Observer and wake on the display's own presentation signal, never on a timer's
// guess; a flag that has no answer here is refused in words.
package observeverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"frostline/domain/status"
	"math"
	"regexp"
	"strconv"
	"strings"
	"sync/atomic"
	"time"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/internal/sampler"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// Clock is the time the waits run on. Now carries a monotonic reading; Wait returns after d or when ctx ends.
type Clock struct {
	Now  func() time.Time
	Wait func(ctx context.Context, d time.Duration) error
}

// RealClock is the host's clock.
func RealClock() Clock {
	return Clock{Now: time.Now, Wait: func(ctx context.Context, d time.Duration) error {
		if err := sampler.Pause(ctx, d); err != nil {
			return fmt.Errorf("wait: %w", err)
		}
		return nil
	}}
}

// Verbs serves the waiting observation verbs for one core.
type Verbs struct {
	// Logs is what `logs` reads: the box's records and logs.
	Logs ports.LogHost
	// Refused is the machine's ports that the device of a launch unit was refused (nil, or no answer: none), which `logs` tells.
	Refused func(ctx context.Context, unit string) []ports.RefusedPort
	// Report is what `report` reads beyond the logs: the kit and host facts.
	Report ports.ReportHost
	// Autopsy reads a retained run and says what killed it (nil: this box has no autopsy tool).
	Autopsy ports.AutopsyEngine
	// Threads is the runtime's read of a live session's threads: an autopsy of a running device carries them (nil: it carries none).
	Threads ports.Reader
	// Text reads the text on a frame, for find --drawn's OCR when no match has ink (nil: none).
	Text  ports.TextReader
	Clock Clock
	Open  ports.ObserverOpener
	// Pages moves the screen for find --scroll; nil: this core cannot, and --scroll is refused in words.
	Pages *service.Lent
	// URL opens a device for `open-url` and `net probe` (nil: this core serves neither). Probe is what a probe reads of the box and
	// Browser what open-url asks of the lifecycle verbs when a web link needs Safari.
	URL ports.URLOpener
	// Forwards is what `net status` reads: the records the box's forward agents keep for a device (nil: this core serves none).
	Forwards ports.ForwardHost
	Probe    ports.ProbeFacts
	Browser  Browser
	// Claims keeps each installed app's universal-link domains, for open-url to tell which app a link opens in when more than
	// one claims it (nil: the app on the screen decides alone).
	Claims ports.AppClaims
	// Media reaches a live device's observer for status's capture state and frame stepping (nil: this core cannot).
	Media ports.MediaOpener
	// Frame reaches a device's frame-step control folder for the frame verb (nil: this core cannot).
	Frame ports.ClockOpener
	// Stats answers `frame stats` (the lifecycle family's handler; nil: this core cannot).
	Stats service.Handler
	// Conditions puts a device under a slower network or CPU (nil: this core cannot).
	Conditions ports.DeviceConditions
	// Leased says whether something is reading a device's frames now (nil: this core cannot tell).
	Leased func(ctx context.Context, device model.DeviceID) bool
}

// Family is the verbs, ready to register. Each is a device read; logs, report and autopsy judge the run they resolve.
func (v *Verbs) Family() service.Family {
	if v.URL != nil {
		v.Pages.LendOpenURL(v.openURL)
	}
	read := func(name string, handle service.Handler, usage func(service.Args) *service.Failure) service.Native {
		return service.Native{Name: name, Handle: handle, Usage: usage, Repeat: service.ReadOnly}
	}
	verbs := append([]service.Native{
		read("expect", v.expect, usageOf(v, "expect", expectUsage)), read("logs", v.serveLogs, nil),
		read("report", v.serveReport, nil), read("autopsy", v.serveAutopsy, nil),
		v.frameNative()}, v.NetNatives()...)
	verbs = append(append(verbs, v.DeviceToolNatives()...), v.ConditionNatives()...)
	return service.Family{Name: "observe", Verbs: verbs}
}

// AppGone answers a screen read of a device whose app has exited, before anything is asked of the app: nothing draws and no
// observer answers, so look, screenshot and ui-tree could only time out (and their next step named each other). It refuses one
// of an app that `device home` sent to the background too: the display does not show it. ok is false when the read should go
// on, whatever else may be wrong with it.
func (v *Verbs) AppGone(ctx context.Context, c *service.Request, verb string) (reply service.Reply, ok bool) {
	r := v.begin(c, verb)
	obs, _, opened := v.opened(ctx, c, r, verb)
	if !opened {
		return service.Reply{}, false
	}
	if exited, reason := obs.AppExited(ctx); exited {
		return r.failed(appGone("the app exited while the session stayed up", reason)), true
	}
	if hold := obs.Scene(ctx); hold != ports.SceneShown {
		return r.failed(inBackground(hold)), true
	}
	return service.Reply{}, false
}

// ScreenRun reads one device's screen for a call: the body of look, screenshot or ui-tree.
type ScreenRun func(context.Context, *service.Request) service.Reply

// ScreenRead registers a screen read. A device whose app has exited is answered by AppGone before the read; render words
// what the read itself answers.
func (v *Verbs) ScreenRead(name string, run ScreenRun, render func(*service.Request, service.Reply) service.Reply) service.Native {
	return service.Native{Name: name, Repeat: service.ReadOnly, Handle: func(ctx context.Context, c *service.Request) (service.Reply, error) {
		if gone, ok := v.AppGone(ctx, c, name); ok {
			return gone, nil
		}
		return render(c, run(ctx, c)), nil
	}}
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

// fail is a Python Fail: an error name, a message, and (With) the fields the answer carries beside them.
func fail(kind, message string) *service.Failure { return service.Fail(service.Class(kind), message) }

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
func (r *run) duration(value *schema.NumberOrText, fallback float64, what string, seconds, integer bool) (float64, *service.Failure) {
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
			map[bool]string{true: "seconds", false: "ms"}[seconds])).With("next", encode("frostline help time   (durations are app time; wall: gives host time)"))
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
func (r *run) finish(reply *object) service.Reply {
	reply.set("cmd", r.verb)
	r.stamp(reply)
	body := encode(reply)
	out := r.answer(reply, body)
	out.Row = body // the call log keeps what the CLI prints
	return out
}

// stamp adds what every answer carries: ms, the app's time on a scaled device and the durations given.
func (r *run) stamp(reply *object) {
	ms := float64(r.clock.Now().Sub(r.started).Microseconds()) / 1000
	reply.set("ms", py(math.Round(ms*10)/10))
	if r.scale > 1 {
		reply.set("app_ms", py(math.Round(ms/float64(r.scale)*10)/10)).set("time_scale", r.scale)
	}
	if len(r.echo.keys) != 0 {
		reply.set("time", newObject().set("base", "app").set("scale", r.scale).set("durations", r.echo))
	}
}

// failedWith answers a failure whose object is the reply itself (a probe's whole result), not the standard failure object.
func (r *run) failedWith(f *service.Failure, reply *object) service.Reply {
	r.stamp(reply)
	f.Cmd, f.Body, f.Human = r.verb, encode(reply), terseLines(f)
	return f.Reply(r.call, status.ASCIIMarks)
}

// answer is the outcome of a finished answer: its text on stdout, or its typed result.
func (r *run) answer(reply *object, body json.RawMessage) service.Reply {
	c := r.call
	switch {
	case c.Reply == wire.ReplyText && c.Output == wire.OutputHuman:
		return r.human(reply)
	case c.Reply == wire.ReplyTyped:
		if len(body) > wire.MaxFrame-4096 {
			return service.FailCode(wire.CodeEvidenceUnavailable, "the "+r.verb+" result exceeds the typed reply limit").Outcome()
		}
		return service.Reply{Started: true, Result: body}
	}
	if _, err := fmt.Fprintln(c.Stdout, string(body)); err != nil {
		return service.FailCode(wire.CodeDeviceFailure, "could not write "+r.verb).Outcome()
	}
	return service.Reply{Started: true}
}

// defaultNext is the next step an error that names none gets (frostline_core.NEXT_BY_KIND).
func defaultNext(kind, verb string) string {
	switch kind {
	case "expectation":
		return "open the screenshot named in this error; the step before it did not do what the drive assumed"
	case "timeout":
		return "frostline look --out PATH, then frostline wait LABEL --timeout 20 (or wait --still --timeout 20)"
	case "not-found":
		return "frostline look   (the visible labels), or wait LABEL --timeout 10"
	case "usage":
		return "frostline " + verb + " --help"
	case "gone":
		return "frostline autopsy   (why the app exited), then frostline up NAME"
	case "ambiguous":
		return "add --index N or a longer label"
	case "device-failed":
		return "frostline status   (is the app still up?), then repeat; frostline autopsy if it repeats"
	case "permission":
		return "write under /tmp, e.g. frostline " + verb + " /tmp/out"
	}
	return ""
}

// failed answers a failure: ok false, the command, the error and its message, then the fields, with what every answer carries (ms,
// the app's time on a scaled device, the durations given).
func (r *run) failed(f *service.Failure) service.Reply {
	if f.Next == "" && f.Text("next") == "" {
		f.Next = defaultNext(string(f.Class), r.verb)
	}
	ms := float64(r.clock.Now().Sub(r.started).Microseconds()) / 1000
	f.Cmd = r.verb
	f.Set("ms", encode(py(math.Round(ms*10)/10)))
	if r.scale > 1 {
		f.With("app_ms", encode(py(math.Round(ms/float64(r.scale)*10)/10))).Set("time_scale", encode(r.scale))
	}
	if len(r.echo.keys) != 0 {
		f.Set("time", encode(newObject().set("base", "app").set("scale", r.scale).set("durations", r.echo)))
	}
	f.Human = terseLines(f)
	return f.Reply(r.call, status.ASCIIMarks)
}

// terseLines is how a failed observation reads: the sentence behind a mark, the lines of what did not pass, the next step.
func terseLines(f *service.Failure) func(status.Marks) []string {
	return func(m status.Marks) []string {
		lines := append([]string{m.Fail + " " + f.Message}, f.After...)
		next := f.Next
		if t := f.Text("next"); t != "" {
			next = t
		}
		if next != "" {
			lines = append(lines, "  Next:  "+next)
		}
		return lines
	}
}

// human is the readable line of an answer.
func (r *run) human(reply *object) service.Reply {
	if reply == nil {
		return service.Reply{Started: true}
	}
	var text string
	switch {
	case r.verb == "wait" && reply.has("still"):
		var still bool
		_ = json.Unmarshal(reply.values["still"], &still)
		text = "✓ Screen is still"
		if !still {
			var note string
			_ = json.Unmarshal(reply.values["note"], &note)
			text = "✓ " + sentence(note, "still animating")
		}
	case r.verb == "logs":
		text = logsHuman(reply)
	case r.verb == "net":
		if _, status := reply.values["forwards"]; status {
			text = forwardHuman(reply)
		} else {
			text = strings.Join(netLines(reply), "\n")
		}
	case r.verb == "device open-url":
		text = openURLLine(reply)
	case r.verb == "device clipboard" && reply.has("types"):
		text = clipboardHuman(reply)
	case r.verb == "device conditions":
		text = conditionsHuman(reply)
	case r.verb == "report":
		text = reportHuman(reply)
	case r.verb == "autopsy":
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
		return service.FailCode(wire.CodeDeviceFailure, "could not write "+r.verb).Outcome()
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
		return nil, service.FailCode(wire.CodeDenied, verb+" authorization changed").Outcome(), false
	}
	opened, err := v.Open(ctx, model.DeviceID(c.Device))
	if err != nil || opened == nil {
		return nil, r.failed(readFailure(err)), false
	}
	r.scale = opened.TimeScale()
	return opened, service.Reply{}, true
}

// readFailure is the answer to a read of the screen that did not come.
func readFailure(err error) *service.Failure {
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
		return fail("evidence-unavailable", "nothing serves this device's observer socket (an older kit launched it, or its supervisor stopped)").With("why", encode("evidence-unavailable")).With("next", encode("frostline relaunch   (restarts the app and keeps its data)"))
	case ports.ReadRelaunching:
		return fail("no-session", "the device is relaunching").With("next", encode("frostline wait --still   (then try again)"))
	case ports.ReadNoSession:
		return fail("no-session", "no current device session").With("next", encode("frostline up NAME   (frostline app list lists the names; frostline status says what is running)"))
	case ports.ReadStale:
		return fail("stale-session", "the device session changed while observing").With("next", encode("frostline status   (the session changed), then repeat"))
	case ports.ReadStalled:
		return stallFailure(read)
	case ports.ReadTimedOut:
		return fail("timeout", "the observation timed out").With("next", encode("frostline look --out PATH, then frostline wait LABEL --timeout 20 (or wait --still --timeout 20)"))
	case ports.ReadNoTarget:
		return fail("gone", "the app under test is not running: the UI test starts it and ends it").With("next", encode("frostline wait LABEL   (a text of the app: it runs then), then repeat"))
	case ports.ReadFailed:
	}
	return fail("device-failed", "the resident could not observe the device").With("next", encode("frostline status   (is the app still up?), then repeat; frostline autopsy if it repeats"))
}

const relaunchAdvice = "if reads keep timing out, frostline relaunch restarts the app and keeps its data"

// stallFailure says why a read timed out: not picked up, not started by the app's main thread, blocked, or started and not finished.
func stallFailure(read *ports.ReadError) *service.Failure {
	waited := read.WaitedMS / 1000
	f := fail("timeout", "").With("read_state", encode(read.State)).With("waited_ms", encode(int64(math.Round(read.WaitedMS))))
	switch read.State {
	case "no-pickup":
		f.Message = fmt.Sprintf("the in-app observer did not pick the read up in %.1f s (it is not running)", waited)
		f.Set("next", encode("frostline look --out PATH (to see the screen), then frostline relaunch (restarts the app, keeps its data)"))
	case "blocked":
		f.Message = "the app's main thread has not started this read or the one before it (blocked)"
		f.Set("next", encode("frostline relaunch (restarts the app, keeps its data); retrying only helps if the app is busy rather than blocked"))
	case "queued":
		f.Message = fmt.Sprintf("the app's main thread has not started the read after %.1f s (busy or blocked)", waited)
		f.Set("next", encode("retry in a moment (frostline status shows how busy the host is), or frostline wait LABEL --timeout 20, which waits longer; "+relaunchAdvice))
	default:
		f.Message = fmt.Sprintf("the app's main thread has not finished the read after %.1f s (busy or blocked)", waited)
		if read.HasQueued {
			queued := int64(math.Round(read.QueuedMS))
			f.Set("queued_ms", encode(queued))
			f.Message = fmt.Sprintf("the read started after %.1f s in the app's main-thread queue and has not finished after %.1f s (busy or blocked)", float64(queued)/1000, waited)
		}
		f.Set("next", encode("retry in a moment, or frostline look to read less; "+relaunchAdvice))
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
	// top is the last screen that was read from the top. Its Cut is what the reads that went on from it have left unread. The rest of
	// a screen is only searched: whatever is said of the screen is said of this one.
	top    ports.Screen
	period time.Duration
	runS   float64
	reads  int
	checks int
	seen   uint64
	// reader is the number of a wait for something that is there: its reads go on where the last one stopped
	// (ports.Observer.Search). 0: every read begins at the top.
	reader uint32
	seenOK bool
	fresh  bool
	// quick is how many more reads may follow the last at the display's next frame, without waiting out the gap.
	quick int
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

// lastReader is the number of the reader that began last, in this process.
var lastReader atomic.Int64 //nolint:gochecknoglobals // two readers of one process must not have the same number

// readerNumber is a new number for a wait that searches: the time in tens of microseconds, in 31 bits, and of two that begin together
// the second one's is higher. Of two readers at the same time the observer lets the one read on that began last (text_input.m,
// ax_tour_t), so a command never waits for the one before it.
func readerNumber(now time.Time) uint32 {
	for {
		last := lastReader.Load()
		next := max(last+1, now.UnixMicro()/10)
		if lastReader.CompareAndSwap(last, next) {
			return max(1, uint32(next&math.MaxInt32)) //nolint:gosec // 31 bits
		}
	}
}

// held is how long the last read kept the app's main thread: the app has as long for itself before the next one. 0 for a short one, which
// the gap between two reads outlasts anyway.
func (t *treeWait) held() time.Duration {
	if held := time.Duration(t.runS * float64(time.Second)); held > t.period {
		return held
	}
	return 0
}

func (t *treeWait) gap() time.Duration {
	gap := time.Duration(t.runS / treeWaitBudget * float64(time.Second))
	return max(t.held(), min(treeWaitMax, max(t.period, gap)))
}

// goesOn says that the next read has the rest of a screen that the last one had no time for.
func (t *treeWait) goesOn() bool {
	return t.reader != 0 && t.screen != nil && t.screen.Cut != nil && t.screen.Cut.Unfinished
}

func (t *treeWait) due(now time.Time, count uint64, known bool) bool {
	since := now.Sub(t.at)
	switch {
	case t.screen == nil || !known || !t.seenOK:
		return true
	case since < t.held():
		return false
	case since >= treeWaitForce:
		return true
	}
	return (count != t.seen || t.goesOn()) && (t.quick > 0 || since >= t.gap())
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
		if t.screen != nil && t.quick > 0 {
			t.quick--
		}
		screen, err := t.look(readCtx, all)
		if err != nil {
			t.fresh = false // nothing new was read: a final answer reads again
			return ports.Screen{}, err
		}
		t.screen = &screen
		if screen.Cut.IsRest() {
			t.top.Cut = t.top.Cut.With(screen.Cut)
		} else {
			t.top = screen
		}
		t.reads++
		t.seen, t.seenOK, t.at = count, known, t.clock.Now()
		t.runS = screen.RunMS / 1000
	}
	if t.screen == nil {
		return ports.Screen{}, nil
	}
	return *t.screen, nil
}

func (t *treeWait) look(ctx context.Context, all bool) (ports.Screen, error) {
	if t.reader != 0 && !all {
		return t.obs.Search(ctx, t.reader) //nolint:wrapcheck // the callers name the failure (readFailure)
	}
	return t.obs.Read(ctx, all) //nolint:wrapcheck // as above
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
		_ = t.clock.Wait(ctx, min(max(t.period, t.held()), remaining)) // no display record to wake on
		return
	}
	now := t.clock.Now()
	if wait := t.at.Add(t.held()).Sub(now); wait > 0 && t.quick > 0 {
		_ = t.clock.Wait(ctx, min(wait, remaining))
		return
	}
	if wait := t.at.Add(t.gap()).Sub(now); wait > 0 && t.quick > 0 {
		_ = t.obs.AwaitPresent(ctx, t.seen, max(min(wait, remaining), time.Millisecond)) // a quick read: at the next frame
		return
	}
	if wait := t.at.Add(t.gap()).Sub(now); wait > 0 {
		_ = t.clock.Wait(ctx, min(wait, remaining)) // the last read is too new to read again
		return
	}
	wait := min(remaining, max(t.at.Add(treeWaitForce).Sub(now), time.Millisecond), time.Second)
	_ = t.obs.AwaitPresent(ctx, t.seen, wait)
}

package inputverbs

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"
	"unicode/utf8"

	"frostline/domain/gesture"
	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/domain/request"
	"frostline/domain/typing"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// Type serves `type [TEXT]`: the text goes into the focused field as hardware keys (or, for characters no US key types,
// through the observer's own insert), and the field is read to check that it holds the text. --into finds the field by its
// label or ref and taps it unless it has focus; --clear clears it first; --submit presses a key after the text.
//
// The check never deletes anything this call is not proved to have typed (domain/typing). Every input goes through the
// journal under the call's request id (the first) or one derived from it, so a repeated request types nothing.
type Type struct{ verbs *Verbs }

// Type returns the type handler.
func (v *Verbs) Type() *Type { return &Type{verbs: v} }

// Typing is what `type` needs besides what every input verb has: the opener of the in-app observer's text channel, and the
// class prefixes of fields whose app writes their value back (from the kit's shipped extensions), typed one acknowledged
// key at a time.
type Typing struct {
	Open       ports.TypistOpener
	Controlled []string
}

// Sealer holds size bytes of src in a file without a name, to be read from its start.
type Sealer func(label string, src io.Reader, size int64) (*os.File, error)

// WithClocks sets what opens a device's clock, which --frames steps, and what the picture of those frames is sent in.
func (v *Verbs) WithClocks(open ports.ClockOpener, seal Sealer) *Verbs {
	v.clocks, v.seal = open, seal
	return v
}

// WithTyping sets what `type` needs.
func (v *Verbs) WithTyping(t Typing) *Verbs {
	v.typing = t
	return v
}

const (
	// maxSecret bounds the line --secret reads.
	maxSecret = 64 << 10
	// The default wall limit of a type call, and what each character adds in app time (Python's guard).
	typeLimit        = 120 * time.Second
	typeLimitPerRune = 500 * time.Millisecond

	secureFieldLabel = "<secure field>"
)

const (
	noFocusMessage = "nothing was typed: no focused text input. Tap the field first"
	heldType       = "type reads the focused field to check it, and a frame-step take holds the device clock (the app cannot answer " +
		"until it steps on): use frostline key"
)

// typeCall is a type call's arguments after every check that needs no device.
type typeCall struct { //nolint:govet // read order
	text    string
	into    string
	via     string
	submit  string
	chord   []gesture.Key // --submit's
	options common
	wait    float64 // --into-wait, seconds
	secret  bool
	verify  bool
	check   bool
	replace bool
}

// readSecret is the first line of stdin, without its line ending.
func readSecret(stdin io.Reader) (string, error) {
	if stdin == nil {
		return "", nil
	}
	line, err := bufio.NewReader(io.LimitReader(stdin, maxSecret+1)).ReadString('\n')
	if err != nil && !errors.Is(err, io.EOF) {
		return "", fmt.Errorf("read the secret from stdin: %w", err)
	}
	line = strings.TrimSuffix(line, "\n")
	if len(line) > maxSecret || !utf8.ValidString(line) {
		return "", refusal(typeHelpNext(), "--secret: the line on stdin is too long or not UTF-8 text")
	}
	return strings.TrimRight(line, "\r\n"), nil
}

func parseType(call *service.Request) (typeCall, error) {
	args, ok := typedArgs[schema.TypeArgs](call.Args)
	if !ok {
		return typeCall{}, &model.InvalidValue{Field: "type arguments"}
	}
	if err := supported("type", call.Args.Flags(), "--via", "--no-verify", "--secret", "--into", "--into-wait", "--submit",
		"--clear", "--no-check"); err != nil {
		return typeCall{}, err
	}
	out := typeCall{wait: 5, secret: set(args.Secret), replace: set(args.Clear),
		verify: args.Verify == nil || *args.Verify, check: args.Check == nil || *args.Check,
		options: common{hard: args.Deadline, settle: set(args.Settle),
			expect: conditionsOf(args.ExpectVisible, nil, nil, nil, args.ExpectTimeout, nil)}}
	value := func(p *string) string {
		if p == nil {
			return ""
		}
		return *p
	}
	first, given := value(args.Text), args.Text != nil
	out.into, out.via, out.submit = value(args.Into), value(args.Via), value(args.Submit)
	if args.IntoWait != nil {
		out.wait = *args.IntoWait
	}
	switch {
	case args.Text2 != nil: // `type f1 "text"`: a ref and then the text
		if !locator.IsReference(first) || out.into != "" {
			return out, refusal(typeHelpNext(), "type takes TEXT, or REF TEXT (a ref from `look --only fields`), not two words")
		}
		out.into, first = first, *args.Text2
	case out.secret && given && out.into == "" && locator.IsReference(first): // `type --secret f1 < pass.txt`
		out.into, given = first, false
	}
	if out.submit != "" {
		chord, err := gesture.Chord(out.submit)
		if err != nil {
			return out, asRefusal(err)
		}
		out.chord = chord
	}
	if out.wait < 0 || out.wait > 600 {
		return out, refusal(typeHelpNext(), "--into-wait is 0 to 600 seconds")
	}
	if out.secret {
		if given && first != "-" {
			return out, refusal(nextstep.Step{}, "--secret reads the text from stdin: frostline type --secret < FILE")
		}
		secret, err := readSecret(call.Stdin)
		if err != nil {
			return out, err
		}
		if secret == "" {
			return out, refusal(nextstep.Step{}, "--secret: no text on stdin")
		}
		out.text = secret
	} else {
		if !given {
			return out, refusal(nextstep.Step{}, "frostline type TEXT (or --secret with the text on stdin)")
		}
		out.text = first
	}
	if out.via == "" {
		out.via = "text"
		if out.secret || gesture.PlainText(out.text) {
			out.via = "hid"
		}
	}
	if out.secret && out.via != "hid" {
		return out, refusal(nextstep.Step{}, "--secret types HID key events only: the observer text path logs the field contents to the app stderr")
	}
	if out.via == "hid" {
		if _, missing, ok := gesture.TextKeys(out.text); !ok {
			what := "a character"
			if !out.secret {
				what = gesture.Repr(missing)
			}
			return out, refusal(nextstep.Step{}, "no US-keyboard key for %s; use --via text", what)
		}
	}
	return out, nil
}

// typed is one type call in progress.
type typed struct { //nolint:govet // read order
	v      *Verbs
	o      *opened
	typist ports.Typist
	call   typeCall
	// last is the receipt of the last input delivered, and plan its injector plan.
	last model.ActionReceipt
	plan model.PlanID
	// ids counts the journal ids this call has used, and inputs the inputs that may have reached the device.
	ids      int
	inputs   int
	deviceNS model.HostDurationNS
	// scale is how many times longer than app time a host second lasts.
	scale int64
	// consumedRef says --into resolved a ref, which the first input spends.
	consumedRef bool
	// caretVerb says a tree read named the observer's caret verb, and selected is what it said before the text was typed.
	caretVerb bool
	selected  *caretAnswer
	// display is the call's reader of the screen, opened by the first poll.
	display       ports.Observer
	displayFailed bool
	// checkKey is the typed-field check's hash key, made before the read before typing.
	checkKey string
	// leadWait is how long the call waited for the app to take first keys typed alone into an empty field.
	leadWait time.Duration
}

// typeFailure is a type call that failed: before any input, or with the field not holding the text. body is the whole reply
// of the latter.
type typeFailure struct { //nolint:govet // read order
	body          *fields
	kind, message string
	next          nextstep.Step
	// said is the way on in place of next where it is written already: a search's own.
	said    nextstep.Said
	extra   []member
	class   service.Class
	applied bool
}

func (e *typeFailure) Error() string {
	if e.message != "" {
		return e.message
	}
	return "type failed: " + e.kind
}

func typeHelpNext() nextstep.Step { return nextstep.Frostline("help", "type") }

func notTyped(kind string, class service.Class, next nextstep.Step, format string, args ...any) *typeFailure {
	return &typeFailure{kind: kind, class: class, next: next, message: fmt.Sprintf(format, args...)}
}

// searched adds to the failure of a label that was not found what the screen it was looked for in left out.
func (e *typeFailure) searched(cut *observe.TreeCut, label string) *typeFailure {
	if cut != nil {
		e.message += cut.But()
		e.next = cut.SearchStep(label)
		e.extra = append(e.extra, member{"truncated", true})
	}
	return e
}

// hidden is what a reply shows in place of a text it must not say.
func hidden(text string) string {
	return fmt.Sprintf("<secret: %d chars>", utf8.RuneCountInString(text))
}

// inputID is the journal's name for one call's n'th input: the first is the call's own, so that a repeated request is found
// before anything is typed.
func inputID(id model.RequestID, n int) model.RequestID {
	if n == 0 {
		return id
	}
	suffix := ".t" + strconv.Itoa(n)
	return id[:min(len(id), request.MaxRequestID-len(suffix))] + model.RequestID(suffix)
}

// Handle types the text.
func (h *Type) Handle(ctx context.Context, req Request) (Reply, error) {
	call := req.Call
	parsed, err := parseType(call)
	if err != nil {
		return Reply{}, err
	}
	ctx, cancel := typeDeadline(ctx, &parsed)
	defer cancel()
	o, early, err := h.verbs.open(ctx, req, parsed.options)
	if err != nil || early != nil {
		return Reply{Early: early}, err
	}
	if o.device.Held != nil {
		return Reply{}, refusal(nextstep.Frostline("frame", "resume"), "%s", heldType)
	}
	if h.verbs.typing.Open == nil || h.verbs.screens == nil {
		return Reply{}, errors.New("this service cannot read the screen for type")
	}
	t := &typed{v: h.verbs, o: &o, call: parsed, scale: o.scale()}
	repeated, err := h.verbs.runner.Sent(ctx, &o.device.Call, call.RequestID)
	if err != nil {
		return Reply{}, fmt.Errorf("look up the request: %w", err)
	}
	if repeated {
		return Reply{}, t.repeated()
	}
	mark := time.Now()
	typist, err := h.verbs.typing.Open(ctx, model.DeviceID(call.Device))
	if err != nil {
		return t.unread(ctx, err)
	}
	defer typist.Close()
	t.typist = typist
	req.Call.Stages.Add("typist", time.Since(mark))
	reply, err := t.run(ctx)
	reply.DeviceNS = t.deviceNS
	var failed *typeFailure
	var readFail *ports.ReadError
	switch {
	case errors.As(err, &failed):
		failed.applied = t.inputs > 0
		return reply, failed
	case errors.As(err, &readFail):
		return t.unread(ctx, err)
	}
	var sentAlready *delivery
	if err != nil && t.inputs > 0 && !errors.As(err, &sentAlready) {
		// A deadline or a lost read after an input must not read as "nothing was sent": a caller would type it again.
		err = &delivery{err: err, started: true, device: t.deviceNS}
	}
	return reply, err
}

// typeDeadline is --deadline, else Python's default: two minutes and half a second of host time for each character.
func typeDeadline(ctx context.Context, parsed *typeCall) (context.Context, context.CancelFunc) {
	if parsed.options.hard != nil && *parsed.options.hard > 0 {
		return deadline(ctx, parsed.options)
	}
	return context.WithTimeout(ctx, typeLimit+time.Duration(utf8.RuneCountInString(parsed.text))*typeLimitPerRune)
}

// repeated answers a request whose id has sent input before: nothing is typed again.
func (t *typed) repeated() error {
	text := t.call.text
	if t.call.secret {
		text = hidden(text)
	}
	body := newFields()
	body.set("text", text)
	body.set("via", t.call.via)
	body.set("ok", false)
	body.set("error", "verify")
	body.set("check", "unverified: this request already reached the device; nothing was typed again")
	return &typeFailure{body: body, kind: "verify", class: service.ClassVerify,
		message: "this request already reached the device; nothing was typed again"}
}

// unread is a screen or observer read that did not answer: an app that exited says so.
func (t *typed) unread(ctx context.Context, err error) (Reply, error) {
	sent := t.inputs > 0
	if gone := tapAppExited(ctx, t.o.request.Call, t.o.request.Start, &t.o.device.Call); gone != nil {
		if sent {
			gone.Started = true
			if gone.Err != nil {
				gone.Err.Effect = effectApplied
			}
		}
		return Reply{Early: gone, DeviceNS: t.deviceNS}, nil
	}
	failed := unreadType(err)
	failed.applied = sent
	return Reply{DeviceNS: t.deviceNS}, failed
}

func (t *typed) pause(ctx context.Context, d time.Duration) { t.v.pause(ctx, d) }

// poll is pause that ends when the display presents (Verbs.poll).
func (t *typed) poll(ctx context.Context, d time.Duration) {
	if t.display == nil && !t.displayFailed && t.v.presents && t.v.screens != nil {
		var err error
		if t.display, err = t.v.screens(ctx, model.DeviceID(t.o.request.Call.Device)); err != nil {
			t.displayFailed = true // not opened again for the rest of the call
		}
	}
	t.v.poll(ctx, t.display, d)
}

func (t *typed) now() time.Time { return t.v.now() }

// run is the whole call: the field, the text, the submit key, then the screen's settle and the run's record.
func (t *typed) run(ctx context.Context) (Reply, error) {
	call := t.o.request.Call
	device := &t.o.device.Call
	waiting := !t.o.options.skipsWatch(call)
	later := waiting && t.o.options.deferred(call) && t.o.device.Held == nil
	call.Stages.Mark()
	lap := call.Stages.Lap
	release := func() {}
	handed := false // the settle watch took the hold over
	if waiting && device.Hold != nil {
		end := device.Hold()
		var once sync.Once
		release = func() { once.Do(end) }
		defer func() {
			if !handed {
				release()
			}
		}()
	}
	// The whole screen before the input: --into picks the field in it, and the record of the typed text compares with it.
	before, beforeErr := t.screen(ctx)
	lap("before")
	if waiting {
		screen, cost, err := armSettle(ctx, device)
		if err != nil {
			return Reply{}, err
		}
		t.o.before, t.deviceNS = screen, t.deviceNS+cost
	} else {
		t.o.before = readScreen(ctx, device)
	}
	lap("arm")
	var into *target
	if t.call.into != "" {
		if beforeErr != nil {
			return Reply{}, beforeErr
		}
		found, err := t.focusField(ctx, before)
		if err != nil {
			return Reply{}, err
		}
		into = &found
		lap("into")
	}
	if t.call.replace { // select everything in the field and delete it, so the text replaces what was there
		if err := t.replaceAll(ctx); err != nil {
			return Reply{}, err
		}
	}
	body, err := t.text(ctx)
	lap("type")
	if err != nil {
		return Reply{}, err
	}
	if t.call.replace {
		body.set("replaced", true)
	}
	if into != nil {
		body.set("into", into.info())
		switch {
		case into.secure || strings.EqualFold(strings.TrimSpace(into.label), secureFieldLabel) ||
			strings.Contains(strings.ToLower(into.class), "secure"):
			body.set("field_secure", true)
		case body.unknownSecure() && into.known && !into.secure:
			body.set("field_secure", false)
		}
	}
	if t.call.submit != "" && body.ok() {
		pressed, err := t.submit(ctx)
		if err != nil {
			return Reply{}, err
		}
		body.set("submit", pressed)
		lap("submit")
	}
	var watched *Watched
	kept := body.ok() // the run's record of the typed text is written once the screen has settled when the settle is left to the server
	if later && t.last != nil {
		record := func(ctx context.Context, _ *Watched) {
			if kept {
				t.keep(ctx, before, into)
			}
		}
		var err error
		if watched, handed, err = t.v.handOver(ctx, call, device, &model.TapArgs{}, t.last, t.o.before, release, record); err != nil {
			return Reply{}, &delivery{err: err, started: true, device: t.deviceNS}
		}
		lap("effect")
	} else if waiting && t.last != nil {
		settled, err := t.v.runner.SettleAfter(ctx, device, t.last)
		if err != nil {
			return Reply{}, &delivery{err: err, started: true, device: t.deviceNS}
		}
		watched = watchEffect(ctx, t.v.runner, device, &settled, t.o.before, t.o.request.Call.Env["FROSTLINE_STAGES"] == "1")
		t.deviceNS += settled.DeviceNS
		lap("effect")
		if late := lateDrawOf(watched); late > 0 {
			call.Stages.Add("effect", -late)
			call.Stages.Add("late_draw", late)
		}
	}
	if kept && !handed {
		t.keep(ctx, before, into)
		lap("record")
	}
	out := &sent{watched: watched, plan: t.plan, deviceNS: t.deviceNS}
	body.watched = watched
	if !body.ok() {
		if t.o.options.expect != nil {
			body.set("expect", map[string]string{"skipped": "the action itself failed"})
		}
		kind, _ := body.get("error").(string)
		class := service.ClassFailed
		if kind == "verify" {
			class = service.ClassVerify
		}
		if kind == "" {
			kind = "error"
		}
		check, _ := body.get("check").(string)
		body.end(t.o.footer(out))
		return Reply{Watched: watched}, &typeFailure{body: body, kind: kind, class: class, message: check}
	}
	reply := Reply{Body: body, Watched: watched, Text: typedText(body, t.call.secret)}
	if err := t.o.strictly(out, map[string]any{}); err != nil {
		return reply, err
	}
	body.end(t.o.footer(out))
	return reply, nil
}

// typedText is the reply for a person to read. Where the field does not hold the text as it was sent it says so, and what the
// field reads.
func typedText(body *fields, secret bool) string {
	shown, _ := body.get("text").(string)
	out := "✓ Typed " + strconv.QuoteToASCII(shown)
	check, _ := body.get("check").(string)
	if check == "" || check == "ok" || strings.HasPrefix(check, "ok after ") {
		return out
	}
	out += " (" + strings.TrimPrefix(check, "ok: ")
	if field, _ := body.get("field").(*string); field != nil && !secret && *field != "" && *field != shown && !typing.IsSecure(*field) {
		out += "; the field reads " + strconv.Quote(*field)
	}
	return out + ")"
}

// screen reads the whole screen, in the interface points a caller sees.
func (t *typed) screen(ctx context.Context) (*seen, error) {
	obs, err := t.v.screens(ctx, model.DeviceID(t.o.request.Call.Device))
	if err != nil {
		return nil, err
	}
	screen, err := obs.Read(ctx, false)
	if err != nil {
		return nil, err
	}
	return &seen{obs: obs, screen: screen,
		upright: observe.ToInterface(screen.Nodes, &screen.Geometry, screen.Orientation)}, nil
}

// seen is one read of the whole screen: as the observer wrote it, and turned into interface points.
type seen struct { //nolint:govet // read order
	obs     ports.Observer
	screen  ports.Screen
	upright []observe.Node
}

// keep writes the run's last-action record: the screen before the input, and, for what a `wait` must not read as the
// app's answer, the typed text's fingerprint and the one editable surface it went into.
func (t *typed) keep(ctx context.Context, before *seen, into *target) {
	echo := TypedEcho{}
	if !t.call.secret {
		echo.Text = t.call.text
	}
	if after, err := t.screen(ctx); err == nil {
		var earlier []observe.Node
		if before != nil {
			earlier = before.upright
		}
		var at []float64
		if into != nil {
			at = into.center
		}
		echo.Scope = func(salt string) *observe.TypedScope {
			return typing.EchoScope(earlier, after.upright, at, echo.Text, t.call.secret, salt)
		}
	}
	KeepTypedAction(ctx, &t.o.device.Call, t.o.before, &echo)
}

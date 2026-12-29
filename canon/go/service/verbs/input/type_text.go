package inputverbs

// The text itself: the HID plan and its check (the typed-field check, domain/typing), the paced fill of a controlled field,
// the one-key-at-a-time echo, and the observer's own insert.

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"frostline/service"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"frostline/domain/gesture"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/domain/typing"
	"frostline/ports"
)

const (
	textAsk      = 10 * time.Second // a query or a caret command's wait for the observer's answer
	textInsert   = 30 * time.Second // the observer's own insert
	focusWait    = 3 * time.Second  // no field has focus yet: how long the insert is asked again
	focusPoll    = 250 * time.Millisecond
	verifyPause  = 150 * time.Millisecond
	keyGapMS     = gesture.DefaultGapMS
	starvedShare = 0.2 // of the time since the last look that the app's main thread waited for a CPU
	// maxSecureReport bounds the bullets made from a secure field's report.
	maxSecureReport = 1 << 16
)

var secureValue = regexp.MustCompile(`^<secure: (\d+) chars>$`)

// masked turns the observer's report of a secure input ("<secure: N chars>") into N bullets, so that it is judged by its
// length.
func masked(value string) string {
	if m := secureValue.FindStringSubmatch(value); m != nil {
		if n, err := strconv.Atoi(m[1]); err == nil && n <= maxSecureReport {
			return strings.Repeat(string(typing.Bullet), n)
		}
	}
	return value
}

// flag is a yes or no from the observer. It writes some as 1 and 0 (a C conditional of two BOOLs is an int:
// still_first_responder), and the Python reader took either; a missing or null one is no.
type flag bool

// UnmarshalJSON reads true, false, a number (non-zero is yes) or null.
func (f *flag) UnmarshalJSON(raw []byte) error {
	var value any
	if err := json.Unmarshal(raw, &value); err != nil {
		return fmt.Errorf("read a flag: %w", err)
	}
	switch v := value.(type) {
	case bool:
		*f = flag(v)
	case float64:
		*f = v != 0
	case nil:
		*f = false
	default:
		return fmt.Errorf("read a flag: %s is no yes or no", raw)
	}
	return nil
}

// focus is the observer's answer about the focused text input.
type focus struct { //nolint:govet // read order
	Status        string `json:"status"`
	Responder     string `json:"responder"`
	FieldClass    string `json:"field_class"`
	First         flag   `json:"still_first_responder"`
	Secure        flag   `json:"secure"`
	IsSecure      flag   `json:"isSecure"`
	after, before json.RawMessage
	// earlier is what the field held before an insert.
	earlier json.RawMessage
}

// value is the field's text as the answer gives it ("after", else "field_text"); nil when it gives none.
func (f *focus) value() *string {
	raw := f.after
	if raw == nil {
		raw = f.before
	}
	var text *string
	if raw == nil || json.Unmarshal(raw, &text) != nil {
		return nil
	}
	return text
}

func (f *focus) class() string {
	if f.Responder != "" {
		return f.Responder
	}
	return f.FieldClass
}

func (f *focus) focused() bool { return f.Status == "ok" && bool(f.First) }

func decodeFocus(raw json.RawMessage) (focus, error) {
	var out focus
	var members map[string]json.RawMessage
	if err := json.Unmarshal(raw, &out); err != nil {
		return out, unreadable(err)
	}
	if err := json.Unmarshal(raw, &members); err != nil {
		return out, unreadable(err)
	}
	out.after, out.before, out.earlier = members["after"], members["field_text"], members["before"]
	return out, nil
}

// unreadable is an observer answer that does not read: a read that failed, and the caller hears why.
func unreadable(err error) error {
	return &ports.ReadError{Cause: fmt.Errorf("the observer's answer does not read: %w", err), Kind: ports.ReadFailed}
}

// ask sends one text command. Every command is forgotten once answered: a field's text does not stay in the guest's folder.
func (t *typed) ask(ctx context.Context, verb, argument string, wait time.Duration) (focus, error) {
	raw, err := t.typist.Ask(ctx, verb, argument, wait, true)
	if err != nil {
		return focus{}, err
	}
	return decodeFocus(raw)
}

func (t *typed) query(ctx context.Context) (focus, error) { return t.ask(ctx, "query", "", textAsk) }

// values reads every field's value. key (the typed-field check's own, never reported) asks for each secure field's keyed
// hash; pid above zero reads that hosted process alone. ok is false when the tree cannot be read. The reads pass "noax": a
// check read never switches the accessibility runtime on right before or between the keys.
func (t *typed) values(ctx context.Context, key string, pid int) (*typing.Values, bool) {
	argument := "noax"
	if key != "" {
		argument += " hash=" + key
	}
	tree, err := t.typist.Tree(ctx, argument, pid, true)
	if err != nil {
		return nil, false
	}
	// an observer without the verb may answer an unknown one with the field's text: it is asked only when the tree says so
	t.caretVerb = t.caretVerb || slices.Contains(tree.Caps, "caret")
	out := typing.ValuesOf(tree.Nodes)
	if pid == 0 {
		t.readWhole(ctx, out)
	}
	return out, true
}

// readWhole asks for the focused input's text where the tree cut it: a text of 300 characters read as 240 looked like lost
// keys, was deleted and typed again. A secret in a field that shows it is not asked for: the query carries what the field reads.
func (t *typed) readWhole(ctx context.Context, values *typing.Values) {
	field, known := values.Focused()
	value, _ := values.Get(field)
	if !known || !value.Cut() || t.call.secret && !typing.IsSecure(value.Text) {
		return
	}
	held, err := t.query(ctx)
	if err != nil || !held.focused() {
		return
	}
	if text := held.value(); text != nil && strings.HasPrefix(masked(*text), value.Text) {
		value.Text, value.Whole = masked(*text), true
		values.Set(field, value)
	}
}

// classify says whether the focused field is secure: true, false when focus is proved and every visible field of its class is
// not, else "unknown". A recipe keeps literal text only for false.
func (t *typed) classify(ctx context.Context, held *focus) any {
	if bool(held.Secure) || bool(held.IsSecure) {
		return true
	}
	class := held.class()
	if strings.Contains(strings.ToLower(class), "secure") {
		return true
	}
	if raw := held.value(); raw != nil && (typing.IsSecure(*raw) || masked(*raw) != *raw) {
		return true
	}
	proved := held.Status == "ok" && (bool(held.First) || class != "")
	// What the screen shows answers for nearly every field, and no table builds a row for it. That read leaves out a field with
	// no text, name or placeholder, so its "not secure" counts only when it lists the focused field itself; else the whole tree.
	tree, err := t.typist.Tree(ctx, "noax noweb", 0, true)
	if err == nil && !tree.Truncated {
		switch found := fieldsOf(tree.Nodes, class); {
		case found.secure:
			return true
		case found.focused && proved:
			return false
		}
	}
	if tree, err = t.typist.Tree(ctx, "all noweb", 0, true); err != nil || tree.Truncated {
		return "unknown"
	}
	switch found := fieldsOf(tree.Nodes, class); {
	case !found.matched:
		return "unknown"
	case found.secure:
		return true
	case proved:
		return false
	}
	return "unknown"
}

// classFields is what a tree says about its visible fields of one class (of every class when it is empty): whether there is one,
// whether one is secure, and whether one is marked as the field that has focus.
type classFields struct{ matched, secure, focused bool }

func fieldsOf(nodes []observe.Node, class string) classFields {
	var out classFields
	for i := range nodes {
		n := &nodes[i]
		if n.Visible != nil && !*n.Visible || n.Synthetic != "" || !isFieldNode(n) || class != "" && n.Class != class {
			continue
		}
		out.matched = true
		out.secure = out.secure || n.Secure || n.IsSecure || strings.Contains(strings.ToLower(n.Class), "secure")
		out.focused = out.focused || typing.HoldsFocus(n)
	}
	return out
}

func isField(field, secure, isSecure bool, class string) bool {
	return field || secure || isSecure || strings.Contains(class, "TextField") || strings.Contains(class, "TextView")
}

func (t *typed) controlled(class string) bool {
	return class != "" && slices.ContainsFunc(t.v.typing.Controlled, func(prefix string) bool { return strings.HasPrefix(class, prefix) })
}

// text types the call's text into the focused field and says what the check found.
func (t *typed) text(ctx context.Context) (*fields, error) {
	if t.call.via != "hid" {
		return t.insert(ctx)
	}
	secret, text := t.call.secret, t.call.text
	body := newFields()
	if secret {
		body.set("text", hidden(text))
	} else {
		body.set("text", text)
	}
	body.set("via", "hid")
	var held focus
	fieldSecure := any(true)
	if !secret { // a secret is typed without any query: the query logs the field's contents
		found, err := t.query(ctx)
		if err != nil {
			return nil, err
		}
		if !found.focused() {
			return nil, notTyped("no-effect", service.ClassNoEffect, nextstep.Frostline("look"), "%s", noFocusMessage)
		}
		held, fieldSecure = found, t.classify(ctx, &found)
	}
	keys, _, _ := gesture.TextKeys(text)
	if class := held.class(); t.call.check && !secret && t.controlled(class) {
		// A field whose app sets its value back (a controlled text input of a script framework) gets one acknowledged key at
		// a time. A field not proved plain is handled like a secure one.
		secretField, err := t.paced(ctx, body, keys, fieldSecure != false)
		if err != nil {
			return nil, err
		}
		if secretField { // not even the text the caller gave is echoed
			body.set("field_secure", true)
			body.set("text", hidden(text))
		} else {
			body.set("field_secure", fieldSecure)
		}
		if t.call.verify {
			if got, shown := body.lookup("got"); shown {
				body.set("field", got)
			} else {
				body.set("field", nil)
			}
			body.set("responder", class)
		}
		return body, nil
	}
	var before *typing.Values
	if t.call.check {
		t.checkKey = hex.EncodeToString(newSalt()) // the check's own hash key, never written to a report: a secure field's
		before, _ = t.values(ctx, t.checkKey, 0)   // hash before typing tells a field that already held the text
	}
	if t.call.check && before != nil && t.echoes(ctx, before) {
		if err := t.echo(ctx, body, keys, before); err != nil {
			return nil, err
		}
		if how := body.get("compare"); how == typing.ByHash || how == typing.ByLength {
			fieldSecure = true
		}
		body.set("field_secure", fieldSecure)
		return body, nil
	}
	if t.call.check && before != nil {
		t.selected = t.caretBefore(ctx, before)
	}
	empty := false
	if shown := held.value(); !secret && shown != nil && *shown == "" {
		empty = true
	}
	done, err := t.typeKeys(ctx, keys, keyGapMS, secret, empty)
	if err != nil {
		return nil, err
	}
	body.set("plan", done.plan)
	body.set("injector", done.status)
	body.set("ok", done.done())
	if t.call.check {
		// A plan the injector did not report done may still land: it is never sent again, only the field is read.
		if err := t.checkField(ctx, body, keys, before, done.done()); err != nil {
			return nil, err
		}
	}
	if empty && len(keys) > 1 { // the waits for the app to take a first key alone, retypes included
		body.set("lead_ms", t.leadWait.Round(time.Millisecond).Milliseconds())
	}
	if t.call.verify {
		t.pause(ctx, verifyPause)
	}
	if err := t.verified(ctx, body); err != nil {
		return nil, err
	}
	field, _ := body.get("field").(*string)
	if how := body.get("compare"); how == typing.ByHash || how == typing.ByLength || field != nil && typing.IsSecure(*field) {
		fieldSecure = true
	}
	body.set("field_secure", fieldSecure)
	return body, nil
}

// verified adds what the field shows after the call, unless the text is a secret.
func (t *typed) verified(ctx context.Context, body *fields) error {
	switch {
	case !t.call.verify:
	case t.call.secret:
		body.set("verify", "skipped: the field query logs the field contents")
	default:
		held, err := t.query(ctx)
		if err != nil {
			return err
		}
		body.set("field", held.value())
		var responder *string
		if held.Responder != "" {
			responder = &held.Responder
		}
		body.set("responder", responder)
		if held.Status == "no-first-responder" {
			body.set("warning", "no focused text input")
		}
	}
	return nil
}

// insert is the observer's own insert, for characters no US key types. It asks again only after an explicit "no field has
// focus", which guarantees nothing was inserted.
func (t *typed) insert(ctx context.Context) (*fields, error) {
	body := newFields()
	body.set("text", t.call.text)
	body.set("via", "text")
	began := t.now()
	var held focus
	for {
		answer, err := t.insertOnce(ctx)
		if err != nil {
			return nil, err
		}
		held = answer
		if held.Status != "no-first-responder" || t.now().Sub(began) >= focusWait {
			break
		}
		t.poll(ctx, focusPoll)
		body.set("focus_wait_s", number(round2(t.now().Sub(began).Seconds())))
	}
	if held.Status == "no-first-responder" || held.Status == "responder-not-key-input" {
		return nil, notTyped("no-effect", service.ClassNoEffect, nextstep.Frostline("look"), "%s", noFocusMessage)
	}
	body.set("observer", held.Status)
	body.set("ok", held.Status == "ok")
	// This path reads no tree: fail closed ("unknown", or true on an explicit secure signal).
	fieldSecure := any("unknown")
	if bool(held.Secure) || bool(held.IsSecure) || strings.Contains(strings.ToLower(held.class()), "secure") {
		fieldSecure = true
	}
	if t.call.check && held.Status == "ok" {
		// the app's own answer to the change: a field that cuts, formats or empties what it is given. The whole time, and not until the
		// display presents: the text itself brings a picture, before the app has answered
		t.pause(ctx, verifyPause)
	}
	if err := t.verified(ctx, body); err != nil {
		return nil, err
	}
	if field, _ := body.get("field").(*string); field != nil && typing.IsSecure(*field) {
		fieldSecure = true
	}
	body.set("field_secure", fieldSecure)
	if t.call.check && held.Status == "ok" {
		if err := t.checkInsert(ctx, body, &held); err != nil {
			return nil, err
		}
	}
	return body, nil
}

// Into an empty field the first key goes alone and the rest once the app has taken it. MEASURED (lab 3, sealed 4.38.33.1, 8
// Wikipedia devices, `type --clear` of 30 characters into the search field, 200 plans an arm): the whole text as one plan
// typed the start of the text twice in 10 plans ("70de7e" + "70de7e0xy3zu6..."; the injector sent each key once: UIKit typed
// again the keys that landed while the app took its first character); the first key alone, then the rest once the field
// showed it and a second passed, in none of 200 (and in none of 800 with three seconds).
const (
	leadEcho  = 5 * time.Second        // how long the first key's echo is waited for
	leadQuiet = 500 * time.Millisecond // the display unchanged this long, with no animation running, is an app that took it
	leadWait  = time.Second            // how long the app is waited for once the field shows the key (a blinking caret keeps
	// the display from going quiet, so a lead takes this long: MEASURED 12-08, none of 200 duplicated at 1 s, none of 800 at 3 s)
	leadPoll = 50 * time.Millisecond
)

// typeKeys types keys, each once: one plan, or into an empty field (lead) the first key alone, then the rest once the field
// shows it and the screen is quiet. A first key whose end the injector did not report is not followed by the rest.
func (t *typed) typeKeys(ctx context.Context, keys []gesture.TextKey, gap int64, secret, lead bool) (injected, error) {
	whole := gesture.PlanText(keys, gap)
	if !lead || len(keys) < 2 || len(whole) > gesture.MaxSteps { // a text too long for one plan is refused before any key
		return t.keys(ctx, whole, secret)
	}
	first, err := t.keys(ctx, gesture.PlanText(keys[:1], gap), secret)
	if err != nil || !first.done() {
		return first, err
	}
	t.led(ctx)
	return t.keys(ctx, gesture.PlanText(keys[1:], gap), secret)
}

// led waits until the focused field shows a character (at most leadEcho), then until the display has been quiet leadQuiet (at
// most leadWait). A device whose display cannot say waits leadQuiet past the echo.
func (t *typed) led(ctx context.Context) {
	began := t.now()
	defer func() { t.leadWait += t.now().Sub(began) }()
	end := t.now().Add(leadEcho)
	for {
		if found, err := t.query(ctx); err == nil && found.focused() {
			if shown := found.value(); shown != nil && *shown != "" {
				break
			}
		}
		if ctx.Err() != nil || !t.now().Before(end) {
			return // no echo: the rest goes now, and the check judges what arrived
		}
		t.poll(ctx, leadPoll)
	}
	end = t.now().Add(leadWait)
	for ctx.Err() == nil && t.now().Before(end) {
		t.poll(ctx, leadPoll)
		if t.display == nil {
			t.pause(ctx, leadQuiet)
			return
		}
		if age, known := t.display.LastChangeAge(ctx); !known {
			t.pause(ctx, leadQuiet)
			return
		} else if age >= leadQuiet && !t.display.AnimationPending(ctx) {
			return
		}
	}
}

// paced is the acknowledged fill of a controlled field: ok only when the field shows the whole text (exactly, or with
// formatting added). It reports whether the field's contents must stay hidden.
func (t *typed) paced(ctx context.Context, body *fields, keys []gesture.TextKey, sensitive bool) (bool, error) {
	text := t.call.text
	field := &ackField{t: t, keys: keys, sensitive: sensitive, caretVerb: true}
	// A field may still be taking an erase or a selection right before typing: start from what settled.
	before := settled(ctx, t, 300*time.Millisecond, 2*time.Second, func() readValue {
		value, ok := field.Read(ctx)
		return readValue{value: value, ok: ok}
	}).value
	field.before = before
	began := t.now()
	result, err := typing.RunAck(ctx, field, before, text)
	if err != nil {
		return false, err
	}
	value := ""
	if result.Value != nil {
		value = *result.Value
	}
	hide := sensitive || field.sawSecure || typing.IsSecure(value) || typing.IsSecure(before)
	body.set("pacing", "ack")
	body.set("keys_sent", field.sent)
	body.set("repairs", result.Repairs)
	body.set("still_ms", result.StillFor.Round(time.Millisecond).Milliseconds())
	body.set("echo_ms", result.EchoSeen.Round(time.Millisecond).Milliseconds())
	body.set("type_s", number(round2(t.now().Sub(began).Seconds())))
	if result.FirstWaited { // a starved device's first key was waited for past the usual limit
		body.set("first_key_wait_ms", result.FirstKeyWait.Round(time.Millisecond).Milliseconds())
	}
	if result.LeftFocus { // the field showed the whole text, then left focus: the app took it (a code field that submits)
		body.set("left_focus", true)
	}
	// one key over a selection: the field holds the whole text where the selection was
	replaced := result.Reason == "changed" && before != "" && !typing.IsSecure(value) && typing.Inserted(before, value, text)
	if result.OK || replaced {
		body.set("ok", true)
		check := "ok"
		if result.Repairs != 0 {
			check = fmt.Sprintf("ok after %d repair%s", result.Repairs, plural(result.Repairs))
		}
		body.set("check", check)
		switch {
		case replaced:
			body.set("compare", typing.ByInsertion)
		case hide && typing.IsSecure(value):
			body.set("compare", typing.ByLength)
		default:
			body.set("compare", typing.CompareKind(before, value, text))
		}
		if !hide {
			body.set("got", result.Value)
		}
		return hide, nil
	}
	body.set("ok", false)
	body.set("error", "verify")
	body.set("reason", result.Reason)
	if result.Reason == typing.ReasonUnconfirmed {
		body.set("check", unknownEnd)
	} else {
		body.set("check", "mismatch: "+typing.Mismatch(before, result.Value, text, hide, result.Typed))
	}
	if hide {
		body.set("expected_chars", utf8.RuneCountInString(text))
	} else {
		body.set("expected", before+text)
		body.set("got", result.Value)
	}
	body.set("matched_chars", result.Typed)
	return hide, nil
}

func plural(n int) string {
	if n > 1 {
		return "s"
	}
	return ""
}

// ackField is typing.AckPorts on the focused field: one observer query per read, one journaled input per key.
type ackField struct { //nolint:govet // read order
	t         *typed
	keys      []gesture.TextKey
	before    string
	sent      int
	sensitive bool
	sawSecure bool
	caretVerb bool
	waitAt    time.Time
	waited    time.Duration
}

func (f *ackField) send(ctx context.Context, steps []gesture.Step) error {
	done, err := f.t.keys(ctx, steps, f.sensitive || f.sawSecure)
	if err != nil {
		return err
	}
	f.sent++
	if !done.done() { // it may still land: the fill goes on only if the field shows it did
		return typing.ErrUnconfirmed
	}
	return nil
}

func (f *ackField) Key(ctx context.Context, index int) error {
	return f.send(ctx, gesture.PlanText(f.keys[index:index+1], keyGapMS))
}

func (f *ackField) Backspace(ctx context.Context) error {
	return f.send(ctx, gesture.Taps([]uint32{backspaceUsage}, 0, keyGapMS))
}

// CaretEnd is the observer's caret verb (never a key chord): only a single-line left-to-right input is moved, and its answer
// carries offsets and flags, never text.
func (f *ackField) CaretEnd(ctx context.Context) bool {
	if !f.caretVerb {
		return false
	}
	raw, err := f.t.typist.Ask(ctx, "caret", "end", textAsk, true)
	if err != nil {
		return false
	}
	var answer struct {
		Status string `json:"status"`
		Moved  flag   `json:"moved"`
	}
	if json.Unmarshal(raw, &answer) != nil {
		return false
	}
	if answer.Status == "unknown-verb" {
		f.caretVerb = false
	}
	return answer.Status == "ok" && bool(answer.Moved)
}

func (f *ackField) Read(ctx context.Context) (string, bool) {
	held, err := f.t.query(ctx)
	if err != nil || !held.focused() {
		return "", false
	}
	raw := held.value()
	if raw == nil {
		return "", false
	}
	value := masked(*raw)
	f.sawSecure = f.sawSecure || value != *raw
	return value, true
}

// Starved: has the app's main thread waited for a CPU a fifth of the time since the last call.
func (f *ackField) Starved() bool {
	waited, ok := f.t.typist.MainThreadWait(context.Background())
	if !ok {
		return false
	}
	at, previous, earlier := f.t.now(), f.waited, f.waitAt
	f.waitAt, f.waited = at, waited
	if earlier.IsZero() || !at.After(earlier) {
		return false
	}
	return float64(waited-previous)/float64(at.Sub(earlier)) >= starvedShare
}

func (f *ackField) Now() time.Time { return f.t.now() }

func (f *ackField) Sleep(ctx context.Context, d time.Duration) { f.t.poll(ctx, d) }

// readValue is one read of a field that may be unreadable.
type readValue struct {
	value string
	ok    bool
}

// settled is read's value once it stopped changing (still, within at most limit).
func settled[T comparable](ctx context.Context, t *typed, still, limit time.Duration, read func() T) T {
	end := t.now().Add(limit)
	last, since := read(), t.now()
	for ctx.Err() == nil && t.now().Before(end) {
		t.poll(ctx, 100*time.Millisecond)
		if current := read(); current != last {
			last, since = current, t.now()
		} else if t.now().Sub(since) >= still {
			break
		}
	}
	return last
}

// injected is what one input plan came back with.
type injected struct {
	status string
	plan   model.PlanID
}

func (i injected) done() bool { return i.status == "done" }

// unfinished reports a plan that was published and whose end is not a reported "done": the field says what arrived.
func unfinished(err error) bool {
	var typed model.CommandError
	return errors.As(err, &typed) && typed.Effect == model.EffectUnknown && typed.Code == model.CodeOutcomeUnknown
}

var errNoInput = errors.New("an input needs at least one step")

// keys injects one plan of keys, once, through the journal. A secret's plan is journaled under a salted digest (the journal
// keeps no hash a text could be guessed from) and its files are removed from the guest's folder whatever happens. A plan the
// injector did not report done is not an error: its status says so.
func (t *typed) keys(ctx context.Context, steps []gesture.Step, secret bool) (injected, error) {
	if len(steps) == 0 {
		return injected{}, errNoInput
	}
	if len(steps) > gesture.MaxSteps {
		return injected{}, refusal(nextstep.Step{}, "the text needs %d injector steps, and a plan takes 1..%d; split it", len(steps), gesture.MaxSteps)
	}
	var salt []byte
	if secret {
		salt = newSalt()
	}
	body := gesture.Encode(steps)
	await := injectorMargin + time.Duration(gesture.Duration(steps)*t.scale)*time.Millisecond
	backend, digest := t.o.device.Send(body, await, salt)
	result, err := t.run1(ctx, backend, digest)
	if secret {
		plan := result.plan
		if err != nil {
			plan = 0
		}
		t.typist.ForgetPlan(ctx, plan)
	}
	return result, err
}

// run1 sends one prepared plan through the journal.
func (t *typed) run1(ctx context.Context, backend ports.Device, digest string) (injected, error) {
	receipt, err := t.journal(ctx, backend, digest)
	if err != nil {
		if unfinished(err) {
			return injected{status: "unknown"}, nil
		}
		return injected{}, err
	}
	info, _ := model.ReceiptOf(receipt)
	if info.InjectorPlan != 0 {
		t.plan = info.InjectorPlan
	}
	return injected{status: "done", plan: info.InjectorPlan}, nil
}

// journal sends one input of this call, once, under the call's next id. A failure whose delivery is unknown is returned as
// it is (unfinished says so) after being counted as sent.
func (t *typed) journal(ctx context.Context, backend ports.Device, digest string) (model.ActionReceipt, error) {
	device := t.o.device.Call
	device.Device, device.RequestID = backend, inputID(t.o.request.Call.RequestID, t.ids)
	t.ids++
	device.Args = model.TapArgs{Wait: model.WaitImmediate}
	device.Planned = &model.InputPlan{Session: device.Snapshot.Session, AppEpoch: device.Snapshot.AppEpoch,
		Point: model.Point{Space: model.SpaceDisplay}, Gesture: digest, Route: model.RouteControl, Wait: model.WaitImmediate}
	res, err := t.v.runner.Run(ctx, &device)
	if t.consumedRef {
		// The target's step before an input spends the ref --into resolved; run again, it would refuse the keys that follow.
		t.o.device.Call.BeforeInject = nil
	}
	t.deviceNS += res.DeviceNS
	t.o.request.Call.Stages.Add("inject", time.Duration(res.Stages.Inject))
	t.o.request.Call.Stages.Add("journal", time.Duration(res.Stages.Journal))
	if err != nil {
		var failed model.CommandError
		isCommand := errors.As(err, &failed)
		if unfinished(err) {
			t.inputs++
			return nil, err
		}
		started := t.inputs > 0 || res.Receipt != nil || isCommand && failed.Effect == model.EffectUnknown
		return nil, &delivery{err: err, started: started, device: t.deviceNS}
	}
	t.inputs++
	t.last = res.Receipt
	return res.Receipt, nil
}

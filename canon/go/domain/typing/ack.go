package typing

// Acknowledged typing: one HID key at a time into a controlled text field, the next key only once the field shows this one and
// the app has stopped changing it (Python's frostline_type_ack, whose header holds the measurements).
//
// A controlled text input of a script framework sets the formatted value back from its script. A hardware key that UIKit has
// accepted but not yet inserted when that write lands is applied inside it, and the new text overwrites it. The window is the
// app's script round trip, so it opens with CPU contention, not with the key rate: a fixed key gap cannot fit it. This paces
// on the app's acknowledgement instead:
//
//	decide -> send (a key or a backspace) -> await a change -> await stillness -> decide
//
// Every decision is made from the settled value alone: it shows text[:L] and X characters after that which are not the text.
// X > 0 after the characters already confirmed (a key sent again arrived twice): a backspace. X > 0 with confirmed characters
// disturbed (the app's write moved the caret): the caret is put back at the end through the observer, else the fill fails.
// Else L == len(text): done. Else the key text[L]; a key the app wrote over is still missing, so it is sent again. The still
// window is learned from the app itself. Success only on a positive observation of the field holding the text. A field seen
// holding the whole text after the last key that then cannot be read for ackUnreadable is done (LeftFocus): the app took the
// text (a code field that submits on its last character) before the still window ended.

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"time"
)

const (
	// ackStill is the first quiet window after an echo, before the app has shown how long it takes to reformat, and
	// ackStillCap bounds the learned one.
	ackStill    = 200 * time.Millisecond
	ackStillCap = 2500 * time.Millisecond
	// The first key waits ackEchoFirst (right after eight devices booted together, over 1.5 s); later keys wait three
	// measured echo times, within [ackEchoMin, ackEchoMax].
	ackEchoFirst = 5 * time.Second
	ackEchoMin   = time.Second
	ackEchoMax   = 2 * time.Second
	// A field still changing this long after an echo never settles.
	ackUnstable = ackStillCap + ackEchoMax
	// A field that cannot be read (focus lost) this long.
	ackUnreadable = time.Second
	ackMaxRepairs = 5 // decisions in a row that gain nothing (a backspace can be written over too)
	ackMaxCarets  = 2 // caret moves in one fill
	// Each new key starts from this share of the last still window, in quarters (never below a steady reformat).
	ackDecayQuarters = 3
	// A first key that shows nothing within ackEchoFirst is waited for up to ackFirstEchoCap, only while the field is
	// unchanged and the device is measurably starved: one of the last ackStarvedReads reads took ackStarvedRead or more, or
	// the app's main thread waited for a CPU.
	ackFirstEchoCap = 12 * time.Second
	ackStarvedRead  = 250 * time.Millisecond
	ackStarvedReads = 3
	ackReadSlackCap = 4 * time.Second // the budget adds two of the slowest reads seen per character, each at most this
	ackPoll         = 15 * time.Millisecond
	ackMaxSteps     = 4000
)

// ackBudget is how long a fill of n characters may take: every character an echo and a still window at their caps, plus two
// of the slowest reads seen: a reader slowed by a starved host is not the app failing.
func ackBudget(n int, read time.Duration) time.Duration {
	return 5*time.Second + ackEchoFirst + time.Duration(n)*(ackEchoMax+ackStillCap+2*min(max(read, 0), ackReadSlackCap))
}

// Shown is a field's text as the paced fill reads it: the typed text's first Typed characters after what it held, then Extra
// characters that are not the text. Every one of the Extra is newer than what it held, so a backspace may delete it.
type Shown struct{ Typed, Extra int }

// Split reads value against what the field held when typing started. ok is false when the value is none of: what it held
// followed by what was typed; what it held with the start of the text inserted at one place; a formatted form of either (a
// text of letters and digits); or a secure field's bullets. Then nothing may be deleted.
func Split(earlier, value, text string) (Shown, bool) {
	shown, ok := splitAppended(earlier, value, text)
	if earlier != "" && (!ok || shown.Extra != 0) && !IsSecure(value) {
		held := []rune(earlier)
		typed := []rune(text)
		for n := min(len(typed), runes(value)-len(held)); n > 0; n-- {
			if runes(value) != len(held)+n {
				continue
			}
			for p := range held {
				if value == string(held[:p])+string(typed[:n])+string(held[p:]) {
					return Shown{Typed: n}, true
				}
			}
		}
	}
	return shown, ok
}

func commonPrefix(a, b string) int {
	x, y := []rune(a), []rune(b)
	n := 0
	for n < len(x) && n < len(y) && x[n] == y[n] {
		n++
	}
	return n
}

func splitAppended(earlier, value, text string) (Shown, bool) {
	if IsSecure(value) {
		base := 0 // an empty secure field shows its placeholder as its value
		if IsSecure(earlier) {
			base = runes(earlier)
		}
		m := runes(value) - base
		if m < 0 {
			return Shown{}, false
		}
		return Shown{Typed: min(m, runes(text)), Extra: max(0, m-runes(text))}, true
	}
	if got, appended := strings.CutPrefix(value, earlier); appended {
		common := commonPrefix(got, text)
		if common == runes(got) || !isAlnum(text) {
			return Shown{Typed: common, Extra: runes(got) - common}, true
		}
	}
	if !isAlnum(text) || strings.IndexFunc(value, func(r rune) bool {
		return !isAlnumRune(r) && !strings.ContainsRune(formatChars, r)
	}) >= 0 {
		return Shown{}, false
	}
	got, appended := strings.CutPrefix(alnum(value), alnum(earlier))
	if !appended {
		return Shown{}, false
	}
	common := commonPrefix(got, alnum(text))
	return Shown{Typed: common, Extra: runes(got) - common}, true
}

// CompareKind names how the paced fill's final value was judged.
func CompareKind(earlier, value, text string) string {
	if IsSecure(value) {
		return ByLength
	}
	if value == earlier+text {
		return ByContent
	}
	held := []rune(earlier)
	for p := range len(held) + 1 {
		if value == string(held[:p])+text+string(held[p:]) {
			return ByInsertion
		}
	}
	return ByFormat
}

// Mismatch is the error line for a field that does not hold the text: expected and got, or, for a secret or a secure field,
// lengths and positions only. value is nil when the field could not be read.
func Mismatch(earlier string, value *string, text string, secret bool, shown int) string {
	if value == nil {
		return fmt.Sprintf("the field could not be read after typing %d characters", runes(text))
	}
	if secret || IsSecure(*value) || IsSecure(earlier) {
		var got int
		if IsSecure(*value) {
			got = runes(*value)
			if IsSecure(earlier) {
				got -= runes(earlier)
			}
		} else {
			got = runes(alnum(*value)) - runes(alnum(earlier))
		}
		return fmt.Sprintf("the field shows %d characters where %d were typed (it matched up to position %d)",
			max(got, 0), runes(text), shown)
	}
	return fmt.Sprintf("the field shows %s where %s was typed after %s (it matched up to position %d)",
		pyRepr(*value), pyRepr(text), pyRepr(earlier), shown)
}

// ErrUnconfirmed is a Key or a Backspace whose end the injector did not report: it may still land. The fill goes on only
// if the field shows it did; nothing is ever sent again for it.
var ErrUnconfirmed = errors.New("the injector did not report the input done")

// ReasonUnconfirmed is the Reason of a fill that stopped at such an input.
const ReasonUnconfirmed = "unconfirmed"

// AckPorts is what a paced fill drives: one input at a time, and the focused field's text.
type AckPorts interface {
	// Key sends one HID key, the text's index'th. A key the injector did not finish says nothing: the field's value does,
	// and the error is ErrUnconfirmed.
	Key(ctx context.Context, index int) error
	Backspace(ctx context.Context) error
	// CaretEnd moves the caret of a single-line left-to-right field to its end; false: not done.
	CaretEnd(ctx context.Context) bool
	// Read is the field's text; ok is false when it cannot be read.
	Read(ctx context.Context) (value string, ok bool)
	// Starved reports whether the app's main thread measurably waited for a CPU since the last call.
	Starved() bool
	Now() time.Time
	Sleep(ctx context.Context, d time.Duration)
}

// AckResult is what a paced fill came to. Reason is empty on success, else "changed", "lost", "extra", "caret",
// "unreadable", "unobserved", "unstable", "deadline", "steps" or "unconfirmed". Value is the field's last text, nil when it was never read.
type AckResult struct {
	Value        *string
	Reason       string
	FirstKeyWait time.Duration
	StillFor     time.Duration
	EchoSeen     time.Duration
	Typed        int // characters of the text the settled field shows
	Repairs      int
	FirstWaited  bool // the first key's echo was waited for past ackEchoFirst
	LeftFocus    bool // done: the field showed the whole text after the last key, then could not be read (the app took it)
	OK           bool
}

type phase uint8

const (
	phaseSend phase = iota
	phaseAwaitChange
	phaseAwaitStill
	phaseDone
	phaseFailed
)

type act uint8

const (
	actKey act = iota
	actBackspace
	actCaret
	actRead
	actStop
)

// ackState is the machine's state; decide and step are pure.
type ackState struct { //nolint:govet // read order
	n        int // characters to type
	phase    phase
	k, extra int
	value    *string
	shown    *Shown // how value splits (nil: not yet read, or not the text plus extra characters)
	hasBase  bool   // a key or a backspace has gone out
	last     act    // what went out last
	sentAt   time.Time
	changed  time.Time // last change of the value
	unreadAt time.Time // since when the field cannot be read (zero: it can)
	echoAt   time.Time // first change after the last send (zero: none)
	prevEcho time.Time
	still    time.Duration
	echoWait time.Duration
	echoSeen time.Duration // longest send -> first change of a key
	reformat time.Duration // longest first change -> later change
	seen     bool
	best     int // most net characters (k - extra) a decision has seen
	stuck    int // decisions in a row that did not gain
	carets   int
	repairs  int
	extended bool
	left     bool // done: the field showed the whole text after the last key, then could not be read
	firstFor time.Duration
	reason   string
	// unsure: what went out last has no known end; atK and atExtra are what the field showed when it was decided.
	unsure       bool
	atK, atExtra int
}

// ackRead is one read of the field: its value (nil: unreadable) and how it splits (nil: not the text plus extra characters).
type ackRead struct { //nolint:govet // read order
	at     time.Time
	value  *string
	shown  *Shown
	issued time.Time // when the read was asked for; the value is no older
	// starved: the device is measurably starved at this read.
	starved bool
}

func (s *ackState) learn(latency time.Duration) {
	s.reformat = max(s.reformat, latency)
	s.still = min(ackStillCap, max(s.still, s.reformat*3/2+50*time.Millisecond))
}

func (s *ackState) fail(reason string) act {
	s.phase, s.reason = phaseFailed, reason
	return actStop
}

// decide: the field has settled; what to send next, done, or failed.
func (s *ackState) decide(shown *Shown, at time.Time) act {
	if shown == nil {
		return s.fail("changed")
	}
	k, extra := shown.Typed, shown.Extra
	confirmed := s.k
	s.k, s.extra, s.changed = k, extra, at
	if extra == 0 && k >= s.n {
		s.phase = phaseDone
		return actStop
	}
	if s.unsure {
		// only a field that shows the input landed lets the fill go on: otherwise anything sent now could double it
		landed := s.last == actKey && k > s.atK || s.last == actBackspace && extra < s.atExtra
		if !landed {
			return s.fail(ReasonUnconfirmed)
		}
		s.unsure = false
	}
	if net := k - extra; net > s.best {
		s.best, s.stuck = net, 0
	} else if s.hasBase { // not the first decision: the last key or backspace gained nothing
		if s.stuck >= ackMaxRepairs {
			if extra != 0 {
				return s.fail("extra")
			}
			return s.fail("lost")
		}
		s.stuck++
		s.repairs++
	}
	s.phase = phaseSend
	if extra != 0 && k < confirmed && s.last != actCaret {
		// characters already confirmed are no longer where they were: a key went in mid-text
		if s.carets >= ackMaxCarets {
			return s.fail("caret")
		}
		s.carets++
		return actCaret
	}
	if extra != 0 {
		return actBackspace
	}
	return actKey
}

// sent: the key or the backspace went out.
func (s *ackState) sent(at time.Time, what act) act {
	previous := time.Time{} // a late write is timed from the last key's echo only
	if s.last == actKey {
		previous = s.echoAt
	}
	if what == actKey { // a slow moment does not pin every later key at the cap
		s.still = max(ackStill, s.still*ackDecayQuarters/4)
	}
	s.phase, s.sentAt, s.hasBase, s.last, s.prevEcho, s.echoAt = phaseAwaitChange, at, s.value != nil, what, previous, time.Time{}
	s.atK, s.atExtra = s.k, s.extra
	return actRead
}

// caretMoved: the caret is at the end again, or the field could not take it.
func (s *ackState) caretMoved(at time.Time, moved bool) act {
	if !moved {
		return s.fail("caret")
	}
	// the deletions a moved caret needs are not lost ground: count gains from here (ackMaxCarets bounds the moves)
	s.last, s.changed, s.best, s.stuck = actCaret, at, s.k-s.extra-1, 0
	return s.decide(&Shown{Typed: s.k, Extra: s.extra}, at)
}

// step: one read of the field gives the next state and what to do.
func (s *ackState) step(r *ackRead) act {
	if s.phase == phaseDone || s.phase == phaseFailed {
		return actStop
	}
	if s.phase == phaseSend {
		return actRead
	}
	if r.value == nil {
		since := s.unreadAt
		if since.IsZero() {
			since = r.at
		}
		if r.at.Sub(since) >= ackUnreadable {
			if s.phase == phaseAwaitStill && s.shown != nil && *s.shown == (Shown{Typed: s.n}) {
				// the field showed the whole text, then left: the app took it before the still window ended (MEASURED
				// cv-switch 12-16: a 4-digit code field that submits on its last digit closed its sheet 70-80 ms after the
				// echo, and the flow failed "unreadable" with the code on screen)
				s.phase, s.k, s.left = phaseDone, s.n, true
				return actStop
			}
			return s.fail("unreadable")
		}
		s.unreadAt = since
		return actRead
	}
	s.unreadAt, s.shown = time.Time{}, r.shown
	changed := s.value == nil || *r.value != *s.value
	if s.phase == phaseAwaitChange {
		if changed {
			s.value, s.changed, s.echoAt, s.seen, s.phase = r.value, r.at, r.at, true, phaseAwaitStill
			if s.extended && s.k == 0 && s.firstFor == 0 {
				s.firstFor = r.at.Sub(s.sentAt)
			}
			if s.last != actKey {
				return actRead // a backspace's echo: no echo time and no reformat time learned
			}
			if r.shown != nil && r.shown.Typed <= s.k && r.shown.Extra <= s.extra && !s.prevEcho.IsZero() {
				// the field changed without the key: the app writing the previous key's value late. A key waiting in UIKit's
				// queue then is lost inside that write; the app's round trip is at least this long.
				s.learn(r.issued.Sub(s.prevEcho))
				return actRead
			}
			s.echoSeen = max(s.echoSeen, r.at.Sub(s.sentAt))
			s.echoWait = min(ackEchoMax, max(ackEchoMin, 3*s.echoSeen))
			return actRead
		}
		if r.at.Sub(s.sentAt) >= s.echoWait {
			if !s.seen {
				waited := r.at.Sub(s.sentAt)
				if s.last == actKey && s.k == 0 && r.starved && waited < ackFirstEchoCap {
					s.extended = true // still unchanged on a starved device: keep waiting for this key, nothing is sent
					return actRead
				}
				if s.extended {
					s.firstFor = waited
				}
				// nothing this reader can see has changed since typing began: it may not see the field at all, and a key sent
				// again could arrive twice. Stop instead of guessing.
				return s.fail("unobserved")
			}
			return s.decide(r.shown, r.at)
		}
		return actRead
	}
	if changed { // awaiting stillness
		if !s.echoAt.IsZero() && r.issued.Sub(s.echoAt) >= ackUnstable {
			// A read asked for that long after the echo saw a new value. Only a change counts, and only from when its read was
			// asked for: a quiet field always gets its still window, and the reader's own latency is not the app changing.
			return s.fail("unstable")
		}
		s.value, s.changed = r.value, r.at
		if !s.echoAt.IsZero() && s.last == actKey {
			s.learn(r.issued.Sub(s.echoAt))
		}
		return actRead
	}
	if r.at.Sub(s.changed) >= s.still {
		return s.decide(r.shown, r.at)
	}
	return actRead
}

// RunAck types text into a field that held earlier, one acknowledged key at a time. It returns within its budget. An error
// is an input that could not be sent at all (the fill stops there).
func RunAck(ctx context.Context, ports AckPorts, earlier, text string) (AckResult, error) {
	began := ports.Now()
	var slowest time.Duration // the slowest read so far: the budget grows with it
	var recent []time.Duration
	state := &ackState{n: runes(text), value: &earlier, changed: began, sentAt: began, still: ackStill, echoWait: ackEchoFirst}
	deadline := func() time.Time {
		limit := ackBudget(runes(text), slowest)
		if state.extended {
			limit += ackFirstEchoCap - ackEchoFirst
		}
		return began.Add(limit)
	}
	next := state.decide(&Shown{}, began)
	result := func() AckResult {
		return AckResult{Value: state.value, Reason: state.reason, OK: state.phase == phaseDone, Typed: state.k,
			Repairs: state.repairs, StillFor: state.still, EchoSeen: state.echoSeen, FirstKeyWait: state.firstFor,
			FirstWaited: state.extended, LeftFocus: state.left}
	}
	for steps := 0; next != actStop; steps++ {
		if err := ctx.Err(); err != nil {
			return result(), fmt.Errorf("paced typing: %w", err)
		}
		if steps >= ackMaxSteps*max(1, runes(text)) {
			state.fail("steps")
			break
		}
		if !ports.Now().Before(deadline()) {
			state.fail("deadline")
			break
		}
		switch next {
		case actKey:
			err := ports.Key(ctx, state.k)
			if err != nil && !errors.Is(err, ErrUnconfirmed) {
				return result(), err
			}
			next = state.sent(ports.Now(), actKey)
			state.unsure = err != nil
		case actBackspace:
			err := ports.Backspace(ctx)
			if err != nil && !errors.Is(err, ErrUnconfirmed) {
				return result(), err
			}
			next = state.sent(ports.Now(), actBackspace)
			state.unsure = err != nil
		case actCaret:
			moved := ports.CaretEnd(ctx)
			next = state.caretMoved(ports.Now(), moved)
		case actRead, actStop:
			asked := ports.Now()
			value, ok := ports.Read(ctx)
			took := ports.Now().Sub(asked)
			slowest = max(slowest, took)
			recent = append(recent, took)
			recent = recent[max(0, len(recent)-ackStarvedReads):]
			starved := false
			if state.phase == phaseAwaitChange && !state.seen && state.k == 0 {
				for _, d := range recent {
					starved = starved || d >= ackStarvedRead
				}
				starved = starved || ports.Starved()
			}
			if !ports.Now().Before(deadline()) {
				// a read that returns past the budget decides nothing: a quiet, correct value seen that late was never seen to
				// stay still
				state.fail("deadline")
				return result(), nil
			}
			read := &ackRead{at: ports.Now(), issued: asked, starved: starved}
			if ok {
				read.value = &value
				if shown, split := Split(earlier, value, text); split {
					read.shown = &shown
				}
			}
			next = state.step(read)
			if next == actRead {
				ports.Sleep(ctx, ackPoll)
			}
		}
	}
	return result(), nil
}

// pyRepr quotes text as Python's %r does, for printable text.
func pyRepr(text string) string {
	quote := "'"
	if strings.ContainsRune(text, '\'') && !strings.ContainsRune(text, '"') {
		quote = `"`
	}
	escaped := strings.NewReplacer(`\`, `\\`, "\n", `\n`, "\r", `\r`, "\t", `\t`).Replace(text)
	if quote == "'" {
		escaped = strings.ReplaceAll(escaped, "'", `\'`)
	}
	return quote + escaped + quote
}

package inputverbs

// The typed-field check (lab 4 L4-0137): a HID key held past UIKit's press-and-hold delay opens the accent popover, and a
// busy app loses or doubles keys. The check reads the tree before and after, finds the field whose value changed and compares
// here: a secure field by its keyed hash or its bullet count, any other field exactly. On lost keys it deletes only what it
// is proved to have typed and types again, at most typeRetypes times. Where the keyboard wrote the text otherwise ("omw"
// written out, a full stop for two spaces, curly quotes) or words are gone, slower keys would come out the same: the text is
// put in whole by the observer instead, so that it stands as it was sent, as after a UI test's typeText. Only the verdict goes out.

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"slices"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"frostline/domain/gesture"
	"frostline/domain/typing"
)

const (
	typeRetypes = 2
	// An app field is judged once its value has been still checkStill, or at its deadline checkApp. A field whose keys another
	// process applies after the injector (a hosted process's, or a web view's DOM field) runs seconds behind under load: it
	// is still after checkAsyncStill, and its deadline grows with the text.
	checkApp        = 1500 * time.Millisecond
	checkStill      = time.Second
	checkAsyncStill = 3 * time.Second
	checkAsyncBase  = 3 * time.Second
	checkAsyncRune  = 250 * time.Millisecond
	checkAsyncMax   = 15 * time.Second
	checkEvery      = 250 * time.Millisecond
	checkNone       = 8 * time.Second        // the least a focused field that shows none of the text is waited for
	checkHosted     = 500 * time.Millisecond // a hosted web field's read runs a script in WebContent
	clearPause      = 400 * time.Millisecond
	backspaceUsage  = 42
	maxKeyGapMS     = 250
)

// retypeGapMS is the pause between keys for the first and the second retype (the first try keeps 40 ms): the same field that
// lost keys at 40 ms lost backspaces too, and at 120 ms none.
func retypeGapMS(retype int) int64 {
	return min(maxKeyGapMS, []int64{120, 250}[min(retype, 2)-1])
}

// newSalt is a fresh random key.
func newSalt() []byte {
	var salt [16]byte
	_, _ = rand.Read(salt[:])
	return salt[:]
}

func async(field typing.Field, value typing.Value) bool { return field.Hosted || value.Web }

func settleDeadline(field typing.Field, value typing.Value, chars int) time.Duration {
	if !async(field, value) {
		return checkApp
	}
	return min(checkAsyncMax, checkAsyncBase+time.Duration(chars)*checkAsyncRune)
}

// hashed reports a read that has field's keyed hash.
func hashed(values *typing.Values, field typing.Field) bool {
	value, _ := values.Get(field)
	return value.Hash != ""
}

// holdsByHash reports a read whose keyed hash of field is the text's.
func holdsByHash(values *typing.Values, field typing.Field, key, text string) bool {
	value, _ := values.Get(field)
	return value.Hash != "" && value.Hash == typing.ValueHash(key, text)
}

// noneArrived is the check of a focused field that shows none of the typed text after noneDeadline: the keys may still land.
const noneArrived = "mismatch: the focused field shows none of the typed text; nothing typed again. " +
	"Look at the field before typing again"

// noneDeadline is how long a focused field that shows none of the text is waited for: a starved app's first keys.
func noneDeadline(chars int) time.Duration { return max(checkNone, lateDeadline(chars)) }

// lateDeadline is how long a native field whose keys are still landing is waited for: as a web field's.
func lateDeadline(chars int) time.Duration {
	return min(checkAsyncMax, checkAsyncBase+time.Duration(chars)*checkAsyncRune)
}

// landing reports a plain field that grew from one read to the next and still holds what it held before typing followed by
// the start of the text: keys of this call are still arriving (MEASURED 12-08, 8 devices: 95 of 200 fields were still
// filling 1.5 s after the injector's end, and whole 3 s later).
func landing(before *typing.Values, field typing.Field, last, now typing.Value, text string) bool {
	earlier, seen := before.Get(field)
	if !seen || typing.IsSecure(now.Text) {
		return false
	}
	grew, ok := strings.CutPrefix(now.Text, earlier.Text)
	return ok && utf8.RuneCountInString(now.Text) > utf8.RuneCountInString(last.Text) && strings.HasPrefix(text, grew)
}

func maxTime(a, b time.Time) time.Time {
	if a.After(b) {
		return a
	}
	return b
}

func minTime(a, b time.Time) time.Time {
	if a.Before(b) {
		return a
	}
	return b
}

func round2(seconds float64) float64 { return float64(int64(seconds*100+0.5)) / 100 }

// emptied reports whether the field is back to what it held before typing, empty, or gone from the read.
func emptied(now, before *typing.Values, field typing.Field) bool {
	value, seen := now.Get(field)
	if !seen || value.Text == "" {
		return true
	}
	held, had := before.Get(field)
	return had && value.Text == held.Text
}

// unknownEnd is the check of an input the injector did not report done, where the field does not show the whole text: it
// may still land, so nothing is erased or sent again.
const unknownEnd = "unverified: outcome unknown (the injector did not say the keys finished); nothing was sent again. " +
	"Look at the field before typing again"

// caretBefore is the observer's account of the focused field's selection before typing, nil where it cannot say. Only a
// field that held text can have a selection.
func (t *typed) caretBefore(ctx context.Context, before *typing.Values) *caretAnswer {
	holdsText := slices.ContainsFunc(before.Fields(), func(f typing.Field) bool { return before.Text(f) != "" })
	if !holdsText || !t.caretVerb {
		return nil
	}
	answer, err := t.askCaret(ctx, "")
	if err != nil || answer.Status != "ok" {
		return nil
	}
	return &answer
}

// selects reports that there was a selection: the keys replaced it, so no count of the new characters is proved.
func (c *caretAnswer) selects() bool {
	if c == nil {
		return false
	}
	n, err := strconv.Atoi(string(c.Selected))
	return err == nil && n > 0
}

// rulesOutSelection reports that the field the text went into had no selection: the answer is that field's, by its length.
func (c *caretAnswer) rulesOutSelection(field typing.Field, value typing.Value, earlier string) bool {
	return c != nil && string(c.Selected) == "0" && !field.Hosted && !value.Web && c.Length != nil &&
		*c.Length == typing.UTF16Len(earlier)
}

// checkField judges what arrived after a HID plan, retyping lost keys. finished is false when the injector did not report
// the plan done: the field is then only read.
func (t *typed) checkField(ctx context.Context, body *fields, keys []gesture.TextKey, before *typing.Values,
	finished bool) error {
	if before == nil {
		if finished {
			body.set("check", "unverified: the tree could not be read before typing")
		} else {
			body.set("check", unknownEnd)
		}
		return nil
	}
	text, secret := t.call.text, t.call.secret
	length := utf8.RuneCountInString(text)
	key := t.checkKey // this check's own hash key, never written to a report
	if key == "" {
		key = hex.EncodeToString(newSalt())
	}
	retyped, pid, gap := 0, 0, int64(0)
	whole, put := false, false // the text goes in by the observer's insert, not by keys; it did
	var waited []float64
	paced := func() {
		if retyped != 0 { // the pace that worked, so a caller can see this field needs slow keys
			body.set("retype_gap_ms", gap)
		}
	}
	unwritten := func(how string) { // the check words a failure with the keys of a mismatch
		if how != "" {
			body.set("compare", how)
		} else {
			body.set("compare", nil)
		}
	}
	for {
		var after *typing.Values
		var verdict typing.Verdict
		began := t.now()
		limit, since := checkApp, began
		var last typing.Value
		haveLast, landed := false, false
		for { // the field updates on the app's (or the hosted process's) main thread: allow it a moment
			if pid != 0 {
				t.poll(ctx, checkHosted)
			} else {
				t.poll(ctx, checkEvery)
			}
			read, ok := t.values(ctx, key, pid)
			if err := ctx.Err(); err != nil {
				return fmt.Errorf("check the typed field: %w", err)
			}
			if !ok {
				if finished {
					body.set("check", "unverified: the tree could not be read after typing")
				} else {
					body.set("check", unknownEnd)
				}
				return nil
			}
			after, verdict = read, typing.Judge(before, read, text, key)
			if verdict.State == typing.Arrived {
				check := "ok"
				switch {
				case whole:
					check = putInWhole
				case retyped != 0:
					check = fmt.Sprintf("ok after %d retype%s", retyped, plural(retyped))
				}
				body.set("ok", true) // the whole text is in the field, whatever the injector said
				body.set("check", check)
				body.set("compare", verdict.How)
				paced()
				body.set("settle_s", append(waited, round2(t.now().Sub(began).Seconds())))
				return nil
			}
			if verdict.State != typing.NoField {
				if pid == 0 && verdict.Field.Hosted { // the field is a hosted process's: read it alone
					pid = verdict.Field.PID
				}
				value, _ := after.Get(verdict.Field)
				limit = settleDeadline(verdict.Field, value, length)
				if !haveLast || value.Text != last.Text {
					prev := last
					if !haveLast { // the first read: against what the field held before typing (#2960: a starved app showed half
						prev, _ = before.Get(verdict.Field) // the text at once, then nothing for longer than checkStill)
					}
					if landing(before, verdict.Field, prev, value, text) {
						landed = true
					}
					last, haveLast, since = value, true, t.now()
				} else {
					still := checkStill
					if async(verdict.Field, value) || landed { // a starved app pauses longer between keys still to land
						still = checkAsyncStill
					}
					if t.now().Sub(since) >= still {
						break // a field that stopped changing: judge it now
					}
				}
			}
			if landed { // keys still landing on a starved app: judged once the field is still, not at the native deadline
				limit = max(limit, lateDeadline(length))
			}
			if _, known := before.Focused(); known && verdict.State == typing.NoField {
				limit = max(limit, noneDeadline(length)) // the field the keys went to shows none yet: a starved app's first keys
			}
			if verdict.State == typing.NoField && before.HasAsync() { // the keys may have gone to a web or hosted field: its value lands late
				limit = max(limit, settleDeadline(typing.Field{}, typing.Value{Web: true}, length))
			}
			if t.now().Sub(began) >= limit {
				break
			}
		}
		waited = append(waited, round2(t.now().Sub(began).Seconds()))
		if !finished {
			body.set("check", unknownEnd)
			return nil
		}
		if typed, known := before.Focused(); known && (verdict.State == typing.NoField || verdict.Field == typed) {
			if held, _ := before.Get(typed); held.Cut() {
				// what stood behind the part that was read would count as this call's own, and be deleted
				body.set("check", "unverified: the text that the field held before typing could not be read whole; nothing erased")
				unwritten(verdict.How)
				return nil
			}
		}
		if verdict.State == typing.NoField {
			if typed, known := before.Focused(); known && typing.IsSecure(after.Text(typed)) && holdsByHash(after, typed, key, text) {
				// a password field focused again clears on the first key: the same text typed again leaves the same hash. It
				// holds the text; whether these keys put it there cannot be told
				body.set("check", "unverified: the focused password field holds the text, as it did before typing")
				return nil
			}
			if typed, known := before.Focused(); known && (!typing.IsSecure(after.Text(typed)) || hashed(after, typed)) {
				// the field the keys went to is known and shows none of them: never ok, and not typed again (they may still land).
				// A secure field may show as many bullets as before (iOS clears it on the first key): only its keyed hash, which
				// did not match the text (Judge), proves it does not hold it.
				body.set("ok", false)
				body.set("check", noneArrived)
				body.set("error", "verify")
				body.set("settle_s", waited)
				return nil
			}
			body.set("check", "unverified: no field in the tree changed (a web view or a field outside the tree)")
			return nil
		}
		field := verdict.Field
		earlier, hadEarlier := before.Get(field)
		value, _ := after.Get(field)
		own, proved := typing.OwnChars(earlier.Text, hadEarlier, value.Text) // never delete what this type did not put there
		// a selection takes characters away as the keys add theirs: the count above is not what this type put there
		proved = proved && !t.selected.selects()
		// a native input is proved the one typed into only as the view the observer saw focused before typing: its place in the
		// tree is not proof (review of #2386: a same-class input that scrolled off gave its place, and its emptiness, to the
		// typed field), nor is a focus mark alone (focus moves: an OTP's next box)
		proved = proved && (!field.Input || before.HasFocus(field))
		if proved && earlier.Text != "" && !typing.IsSecure(value.Text) && typing.Inserted(earlier.Text, value.Text, text) &&
			!t.selected.rulesOutSelection(field, value, earlier.Text) {
			// "Price: 10" typed "100" and the field reads "Price: 100": a replaced selection, or two lost keys
			body.set("check", "unverified: the field reads as the text over a selection, or as lost keys, and the selection "+
				"before typing is not known; nothing erased")
			unwritten(verdict.How)
			return nil
		}
		if value.Cut() && strings.HasPrefix(earlier.Text+text, value.Text) {
			body.set("check", "unverified: the field reads as typed, as far as its text can be read here")
			unwritten(verdict.How)
			return nil
		}
		plainDiffers := verdict.State == typing.Differs && !typing.IsSecure(value.Text)
		var gone []string
		if !secret && proved && plainDiffers {
			var became typing.Kept
			became, gone = typing.Became(earlier.Text, value.Text, text)
			lost := typing.KeyLoss(earlier.Text, value.Text, text)
			native := field.Input && !field.Hosted && !value.Web
			switch {
			case !lost && (became == typing.Restyled || became == typing.Rewritten && (put || !native)):
				// plain text the app changed (capitals, formatting; a page's smart dashes): not a lost key
				body.set("check", fmt.Sprintf("ok: the app changed the text (%d characters arrived)", verdict.Count))
				paced()
				return nil
			case native && (became == typing.Rewritten || !lost):
				whole = true
			}
		}
		if secret && verdict.State != typing.Arrived && !typing.IsSecure(value.Text) &&
			typing.FormattedMatch(earlier.Text, value.Text, text) {
			check := "ok: formatted"
			if retyped != 0 {
				check = fmt.Sprintf("ok: formatted after %d retype%s", retyped, plural(retyped))
			}
			body.set("check", check)
			body.set("compare", typing.ByFormat)
			paced()
			return nil
		}
		failed := func(check string) {
			body.set("ok", false)
			body.set("check", check)
			unwritten(verdict.How)
			body.set("error", "verify")
			body.set("settle_s", waited)
		}
		if !proved {
			if earlier.Text != "" && !typing.IsSecure(value.Text) && typing.Inserted(earlier.Text, value.Text, text) {
				body.set("check", "ok") // the keys replaced a selection
				body.set("compare", typing.ByInsertion)
				return nil
			}
			// the field changed and does not hold the text: never ok (12-08: a doubled start of the text read ok), and nothing
			// this type cannot prove it put there is deleted
			failed("mismatch: the typed text is not whole at one place beside the earlier text; nothing erased")
			return nil
		}
		if whole && put {
			failed("mismatch: " + withoutWords(gone) + ", though it was put in whole")
			return nil
		}
		if retyped >= typeRetypes && !whole {
			others := ""
			if verdict.State == typing.Differs {
				others = " (other characters)"
			}
			failed(fmt.Sprintf("mismatch: the field holds %d characters where %d were typed, after %d retypes%s",
				verdict.Count, length, retyped, others))
			return nil
		}
		if field.Input && !after.HasFocus(field) {
			// the app moved focus (an OTP's next box, a form's next field): a backspace or a key now goes elsewhere
			failed(fmt.Sprintf("mismatch: the field held %d of %d characters and no longer has focus; nothing erased or typed again",
				verdict.Count, length))
			return nil
		}
		retyped++
		gap = retypeGapMS(retyped)
		// backspaces the injector did not report done may still land: nothing more is sent after them
		unconfirmed := func() {
			failed(fmt.Sprintf("mismatch: the field held %d of %d characters; outcome unknown of the backspaces that were to "+
				"clear it, so nothing more was sent. Look at the field before typing again", verdict.Count, length))
		}
		if sure, err := t.backspaces(ctx, own, gap); err != nil {
			return err
		} else if !sure {
			unconfirmed()
			return nil
		}
		t.pause(ctx, clearPause)
		cleared, read := t.values(ctx, "", pid)
		// the backspaces are applied as late as the keys were: wait for the field to empty, for longer while it is still changing
		// (MEASURED 12-08: on a starved app the backspaces landed after the native deadline and an emptied field read as not
		// cleared)
		wait := func(chars int) {
			began := t.now()
			end, shown := began.Add(settleDeadline(field, value, chars)), cleared.Text(field)
			for ctx.Err() == nil && read && !emptied(cleared, before, field) && t.now().Before(end) {
				t.poll(ctx, checkEvery)
				cleared, read = t.values(ctx, "", pid)
				if now := cleared.Text(field); read && now != shown {
					shown = now
					end = maxTime(end, minTime(t.now().Add(checkAsyncStill), began.Add(lateDeadline(chars))))
				}
			}
		}
		wait(verdict.Count + 2)
		lostFocus := func() bool { // the app moved focus while the field was cleared: a backspace or a key now goes elsewhere
			if field.Input && read && !cleared.HasFocus(field) {
				failed(fmt.Sprintf("mismatch: the field held %d of %d characters and lost focus while it was cleared; nothing "+
					"erased or typed again after that", verdict.Count, length))
				return true
			}
			return false
		}
		if lostFocus() {
			return nil
		}
		if read && !emptied(cleared, before, field) && earlier.Text == "" {
			// keys still landing after the judgment leave more than was counted. The field held nothing before this call, so
			// all it holds now is this call's: delete it once more, and wait again
			left := utf8.RuneCountInString(cleared.Text(field))
			if sure, err := t.backspaces(ctx, left, gap); err != nil {
				return err
			} else if !sure {
				unconfirmed()
				return nil
			}
			cleared, read = t.values(ctx, "", pid)
			wait(left + 2)
		}
		if !read || !emptied(cleared, before, field) { // back to what it held (or its placeholder)
			failed(fmt.Sprintf("mismatch: the field held %d of %d characters and could not be cleared", verdict.Count, length))
			return nil
		}
		if lostFocus() {
			return nil
		}
		if whole {
			put = true
			answer, err := t.insertOnce(ctx)
			if err != nil {
				return err
			}
			if answer.Status != "ok" {
				failed("mismatch: the keyboard changed the text, and the field did not take it whole: " + answer.Status)
				return nil
			}
			body.set("via", "text")
			continue
		}
		again, err := t.typeKeys(ctx, keys, gap, secret, !secret && earlier.Text == "")
		if err != nil {
			return err
		}
		if !again.done() {
			body.set("ok", false)
			body.set("check", "retype: injector "+again.status)
			body.set("error", "verify")
			return nil
		}
	}
}

// putInWhole is the check of a text that the keyboard had changed when it came as keys.
const putInWhole = "ok: the keyboard changed the text, so it was put in whole"

// withoutWords says which of the typed words are not in the field; a few are named.
func withoutWords(gone []string) string {
	const most = 5
	switch {
	case len(gone) == 0:
		return "the field does not hold the text"
	case len(gone) > most:
		return fmt.Sprintf("the field lacks %d of the typed words, %q first", len(gone), gone[0])
	}
	return fmt.Sprintf("the field lacks %q", gone)
}

// backspaces deletes count characters, a count the caller has proved this call typed. sure is false when the injector did
// not report them done.
func (t *typed) backspaces(ctx context.Context, count int, gapMS int64) (sure bool, err error) {
	if count <= 0 {
		return true, nil
	}
	done, err := t.keys(ctx, gesture.Taps(slices.Repeat([]uint32{backspaceUsage}, count), 0, gapMS), false)
	return done.done(), err
}

// One key at a time under concurrent device load (lab 4 L4-0163).
const (
	echoWait   = 15 * time.Second
	echoPoll   = 20 * time.Millisecond
	echoOpaque = 15 * time.Second
)

// echoes reports whether the text goes one acknowledged character at a time: with more than one device up, a secret or a
// hosted field. A terminal's accessibility cells expose no appendable field, so others keep the whole plan.
func (t *typed) echoes(ctx context.Context, before *typing.Values) bool {
	if !t.call.secret && !before.HasHosted() {
		return false
	}
	up, err := t.typist.DevicesUp(ctx)
	return err == nil && up > 1
}

func hostedPID(field *typing.Field) int {
	if field != nil && field.Hosted {
		return field.PID
	}
	return 0
}

// echoFailed ends an echo that could not confirm a key: input that is uncertain is never sent again.
func echoFailed(body *fields, check string, confirmed int) {
	body.set("ok", false)
	body.set("error", "verify")
	body.set("check", "echo: "+check)
	body.set("confirmed_chars", confirmed)
}

// echo sends one outstanding character at a time. Secure values are compared only by length; no value, key or prefix is
// reported. A completion stays in the field: each later key goes once to the app's current selection or caret. When the
// whole text is already visible there are no more keys to send. An unchanged value never acknowledges a later key.
func (t *typed) echo(ctx context.Context, body *fields, keys []gesture.TextKey, before *typing.Values) error {
	text := []rune(t.call.text)
	var field *typing.Field
	formatted, expanded := false, false
	var previous *typing.Value
	began := t.now()
	for offset := 1; offset <= len(keys); offset++ {
		prefix := string(text[:offset])
		if previous != nil && !formatted && !expanded && !typing.IsSecure(previous.Text) && field != nil {
			typedSoFar := string(text[:offset-1])
			if previous.Text == typedSoFar || previous.Text == before.Text(*field)+typedSoFar {
				if !t.echoCaretAtEnd(ctx, *field, *previous) {
					echoFailed(body, "caret could not be restored; input not replayed", offset-1)
					return nil
				}
			}
		}
		sent, err := t.keys(ctx, gesture.PlanText(keys[offset-1:offset], keyGapMS), true)
		if err != nil {
			return err
		}
		if !sent.done() {
			echoFailed(body, "injector did not finish; input not replayed", offset-1)
			return nil
		}
		end := t.now().Add(echoWait)
		for {
			after, read := t.values(ctx, "", hostedPID(field))
			if err := ctx.Err(); err != nil {
				return fmt.Errorf("wait for the typed character: %w", err)
			}
			if !read {
				echoFailed(body, "field unavailable; input not replayed", offset-1)
				return nil
			}
			// Once a formatter, a completion or a secure echo identifies the field, keep to it.
			candidates := after
			if formatted || expanded || previous != nil && typing.IsSecure(previous.Text) {
				candidates = typing.NewValues()
				if field != nil {
					candidates = after.Only(*field)
				}
			}
			if expanded && field != nil && previous != nil && candidates.Text(*field) == previous.Text {
				candidates = typing.NewValues()
			}
			verdict := typing.Judge(before, candidates, prefix, "")
			ok, found := verdict.State == typing.Arrived, verdict.State != typing.NoField
			at := verdict.Field
			secureAt := found && typing.IsSecure(after.Text(at))
			if !ok && !expanded && !secureAt {
				// a formatting field ("(2" for "2") echoes the typed letters and digits
				in := field
				if typed, known := before.Focused(); in == nil && known { // only the field the keys went to
					in = &typed
				}
				if j, hit := typing.FormattedEcho(before, after, prefix, t.call.text, in); hit {
					at, ok, found, formatted = j, true, true, true
				}
			}
			if !ok && found && !formatted && (field == nil || *field == at) {
				base := before.Text(at)
				prior := base
				if previous != nil {
					prior = previous.Text
				}
				held, _ := after.Get(at)
				if typing.ExpandedEcho(prior, held.Text, base, prefix, expanded, func(string) (int, bool) {
					position, known := t.echoCaret(ctx, at, held, false)
					return position.offset, known
				}) {
					ok, expanded = true, true
				}
			}
			if ok {
				value := typing.Value{Text: after.Text(at)}
				if got, read := after.Get(at); read {
					value = got
				}
				field, previous = &at, &value
				break
			}
			if !t.now().Before(end) {
				if offset == 1 && !found {
					return t.unobserved(ctx, body, keys, before)
				}
				echoFailed(body, "character not confirmed; input not replayed", offset-1)
				var lengths []int
				for _, f := range after.Fields() {
					lengths = append(lengths, utf8.RuneCountInString(after.Text(f)))
				}
				slices.Sort(lengths)
				body.set("echo_lengths", lengths)
				return nil
			}
			t.poll(ctx, echoPoll)
		}
		if expanded && (previous.Text == t.call.text || previous.Text == before.Text(*field)+t.call.text) {
			break
		}
	}
	body.set("ok", true)
	body.set("check", "ok")
	body.set("pacing", "echo")
	body.set("confirmed_chars", len(keys))
	body.set("settle_s", []float64{float64(int64(t.now().Sub(began).Seconds()*1000+0.5)) / 1000})
	return nil
}

// unobserved: the first character was sent once but this input shows no echo. The rest is sent once; the prefix is never
// sent again.
func (t *typed) unobserved(ctx context.Context, body *fields, keys []gesture.TextKey, before *typing.Values) error {
	if len(keys) > 1 {
		sent, err := t.keys(ctx, gesture.PlanText(keys[1:], keyGapMS), true)
		if err != nil {
			return err
		}
		if !sent.done() {
			opaque(body, "injector did not finish; input not replayed")
			return nil
		}
	}
	end := t.now().Add(echoOpaque)
	for {
		after, read := t.values(ctx, "", 0)
		if err := ctx.Err(); err != nil {
			return fmt.Errorf("wait for the typed text: %w", err)
		}
		if !read {
			opaque(body, "field unavailable; input not replayed")
			return nil
		}
		verdict := typing.Judge(before, after, t.call.text, "")
		if verdict.State == typing.Arrived {
			body.set("ok", true)
			body.set("check", "ok")
			body.set("pacing", "bulk-after-unobserved-prefix")
			body.set("confirmed_chars", len(keys))
			return nil
		}
		if !t.now().Before(end) {
			if verdict.State != typing.NoField {
				opaque(body, "final echo mismatch; input not replayed")
				return nil
			}
			if _, known := before.Focused(); known { // a field that did not change at all took none of it, secure or not
				opaque(body, "the focused field shows none of the typed text; input not replayed")
				return nil
			}
			body.set("ok", true)
			body.set("check", "unverified: no observable field echo; remainder sent once without replay")
			body.set("pacing", "bulk-after-unobserved-prefix")
			body.set("confirmed_chars", 0)
			return nil
		}
		t.poll(ctx, checkEvery)
	}
}

func opaque(body *fields, check string) {
	body.set("ok", false)
	body.set("error", "verify")
	body.set("check", "opaque input: "+check)
	body.set("confirmed_chars", 0)
}

// caret is the observer's account of a field's insertion point, in UTF-16 units. It is comparable.
type caret struct {
	selected            string
	offset              int
	multiline, rtl, set bool
}

// askCaret asks the observer's caret verb: offsets and flags, never text.
func (t *typed) askCaret(ctx context.Context, argument string) (caretAnswer, error) {
	raw, err := t.typist.Ask(ctx, "caret", argument, textAsk, true)
	if err != nil {
		return caretAnswer{}, err
	}
	var out caretAnswer
	if err := json.Unmarshal(raw, &out); err != nil {
		return caretAnswer{}, unreadable(err)
	}
	return out, nil
}

type caretAnswer struct {
	Caret     *int            `json:"caret"`
	Length    *int            `json:"length"`
	Status    string          `json:"status"`
	Selected  json.RawMessage `json:"selected"`
	Multiline flag            `json:"multiline"`
	RTL       flag            `json:"rtl"`
	Moved     flag            `json:"moved"`
}

// echoCaret asks a native observer that says it has the text-free caret verb. known is false for a hosted or web field, an
// observer without the verb (it may answer an unknown verb with the field's text) and an answer for another length. wait
// takes the answer once it has stopped changing.
func (t *typed) echoCaret(ctx context.Context, field typing.Field, value typing.Value, wait bool) (caret, bool) {
	if field.Hosted || value.Web {
		return caret{}, false
	}
	tree, err := t.typist.Tree(ctx, "noax", 0, true)
	if err != nil || !slices.Contains(tree.Caps, "caret") {
		return caret{}, false
	}
	length := typing.UTF16Len(value.Text)
	read := func() caret {
		answer, err := t.askCaret(ctx, "")
		if err != nil || answer.Status != "ok" || answer.Length == nil || *answer.Length != length || answer.Caret == nil ||
			*answer.Caret < 0 || *answer.Caret > length {
			return caret{}
		}
		return caret{set: true, offset: *answer.Caret, selected: string(answer.Selected), multiline: bool(answer.Multiline), rtl: bool(answer.RTL)}
	}
	var out caret
	if wait {
		out = settled(ctx, t, 200*time.Millisecond, time.Second, read)
	} else {
		out = read()
	}
	return out, out.set
}

// echoCaretAtEnd repairs a collapsed caret that drifted into confirmed text before another append.
func (t *typed) echoCaretAtEnd(ctx context.Context, field typing.Field, value typing.Value) bool {
	held, known := t.echoCaret(ctx, field, value, true)
	if !known {
		return true
	}
	if held.selected != "0" || held.multiline || held.rtl || held.offset == typing.UTF16Len(value.Text) {
		return true
	}
	answer, err := t.askCaret(ctx, "end")
	return err == nil && answer.Status == "ok" && bool(answer.Moved)
}

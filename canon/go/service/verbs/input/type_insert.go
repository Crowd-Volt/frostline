package inputverbs

// The observer's own insert is not an injector plan, but it is an input all the same: it goes through the journal, so it is
// sent at most once and a repeated request inserts nothing.

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"unicode/utf8"

	"frostline/domain/model"
	"frostline/domain/typing"
	"frostline/ports"
	tapservice "frostline/service/tap"
)

// insertDevice is the observer's `type` command as one journaled injection. Observe is the device's own.
type insertDevice struct { //nolint:govet // one value per attempt
	ports.Device
	typist ports.Typist
	now    func() model.MonotonicNS
	text   string
	answer focus
}

// refusedInsert reports the answers that guarantee nothing was inserted.
func refusedInsert(status string) bool {
	return status == "no-first-responder" || status == "responder-not-key-input"
}

// Inject sends the text once. A lost answer is an unknown delivery: it is never sent again.
func (d *insertDevice) Inject(ctx context.Context, plan *model.InputPlan, id model.RequestID, _ model.Budget) (
	model.ActionReceipt, error) {
	raw, err := d.typist.Ask(ctx, "type", d.text, textInsert, true)
	if err != nil {
		return nil, fmt.Errorf("insert the text: %w", err)
	}
	if d.answer, err = decodeFocus(raw); err != nil {
		return nil, err
	}
	if refusedInsert(d.answer.Status) {
		return nil, model.Fail(model.CodeUsage, model.StageInject, model.EffectNone, "no text input has focus")
	}
	return model.DeliveredReceipt{Receipt: model.Receipt{Session: plan.Session, AppEpoch: plan.AppEpoch, RequestID: id, At: d.now()}}, nil
}

// insertOnce asks the observer to insert the text, under the journal's next id of this call.
func (t *typed) insertOnce(ctx context.Context) (focus, error) {
	if t.o.device.ExpireRefs != nil {
		t.o.device.ExpireRefs(ctx)
	}
	device := &insertDevice{Device: t.o.device.Call.Device, typist: t.typist, now: t.v.runner.Now, text: t.call.text}
	// The journal keeps no hash the text could be guessed from.
	_, err := t.journal(ctx, device, tapservice.Digest([]byte("text\n"+t.call.text), newSalt()))
	if refusedInsert(device.answer.Status) {
		return device.answer, nil
	}
	var read *ports.ReadError
	if errors.As(err, &read) {
		return focus{}, read
	}
	return device.answer, err
}

// checkInsert judges the observer's insert: by what the field held before it and right after it, which the answer says, and by
// what it holds once the app has had its say. A field that has no room for the text, or takes only digits, takes none or part
// of it without a word: that is never ok.
func (t *typed) checkInsert(ctx context.Context, body *fields, took *focus) error {
	text := t.call.text
	earlier, known := decodeText(took.earlier)
	first, said := decodeText(took.after)
	if !known || !said { // a web view: its text is read from the page
		return t.checkWebInsert(ctx, body)
	}
	holds := func(value string) bool {
		if typing.IsSecure(value) { // the observer says how many UTF-16 units it holds
			return utf8.RuneCountInString(value)-utf8.RuneCountInString(earlier) == typing.UTF16Len(text)
		}
		return value != earlier && typing.Inserted(earlier, value, text)
	}
	how := typing.ByContent
	if typing.IsSecure(first) {
		how = typing.ByLength
	}
	arrived := func() error {
		body.set("check", "ok")
		body.set("compare", how)
		return nil
	}
	var held focus
	read := func() readValue {
		found, err := t.query(ctx)
		if err != nil {
			return readValue{}
		}
		held = found
		value, ok := decodeText(found.after)
		return readValue{value: value, ok: ok && found.focused()}
	}
	now := read()
	if now.ok && holds(now.value) {
		return arrived()
	}
	now = settled(ctx, t, checkStill/2, checkApp, read)
	if err := ctx.Err(); err != nil {
		return fmt.Errorf("check the inserted text: %w", err)
	}
	if now.ok && holds(now.value) {
		return arrived()
	}
	switch {
	case holds(first) && (!now.ok || strings.ContainsAny(text, "\r\n\t")):
		// a line break sent it, a code field went on to the next box, a search took it: the field had it whole
		body.set("check", "ok: the field took the whole text, and the app has moved on since")
		return nil
	case holds(first) && now.value == "":
		// the app took it, or it throws out what it does not want (a digits field of a React Native app)
		body.set("check", "unverified: the field took the whole text, and the app has emptied it since")
		return nil
	case !now.ok:
		body.set("check", "unverified: the field no longer has focus; it did not show the whole text while it had")
		return nil
	case typing.IsSecure(now.value) && utf8.RuneCountInString(now.value) == typing.UTF16Len(text):
		// iOS clears a password that is entered again: then all of it is there. A field with no more room can show as many
		body.set("check", "unverified: the password field shows as many characters as were typed, and held others before")
		return nil
	case now.value == earlier && typing.Inserted(earlier, now.value, text):
		// over a selection of the same text, or none of it into a full field
		body.set("check", "unverified: the field holds the text, as it did before typing")
		return nil
	case typing.IsSecure(now.value) || typing.IsSecure(earlier):
		return insertShort(body, fmt.Sprintf("mismatch: the field holds %d characters more than before, and %d were typed",
			utf8.RuneCountInString(now.value)-utf8.RuneCountInString(earlier), utf8.RuneCountInString(text)))
	}
	if body.get("field") != nil {
		body.set("field", held.value())
	}
	became, gone := typing.Became(earlier, now.value, text)
	if became == typing.Missing {
		return insertShort(body, "mismatch: "+withoutWords(gone))
	}
	body.set("check", "ok: the app changed the text")
	return nil
}

func insertShort(body *fields, check string) error {
	body.set("ok", false)
	body.set("check", check)
	body.set("error", "verify")
	return nil
}

// checkWebInsert looks for the text in the web fields of the tree: the page takes it after the observer's answer.
func (t *typed) checkWebInsert(ctx context.Context, body *fields) error {
	text, began := t.call.text, t.now()
	for {
		values, read := t.values(ctx, "", 0)
		if err := ctx.Err(); err != nil {
			return fmt.Errorf("check the inserted text: %w", err)
		}
		if !read {
			values = typing.NewValues()
		}
		for _, field := range values.Fields() {
			if value, _ := values.Get(field); (value.Web || field.Hosted) && strings.Contains(value.Text, text) {
				body.set("check", "ok")
				body.set("compare", typing.ByContent)
				return nil
			}
		}
		if t.now().Sub(began) >= checkAsyncStill {
			body.set("check", "unverified: no field in the tree shows the text (a web view or a field outside the tree)")
			return nil
		}
		t.poll(ctx, checkEvery)
	}
}

// decodeText is a text the observer's answer gives, a secure field's as bullets; ok is false when it gives none.
func decodeText(raw json.RawMessage) (string, bool) {
	var text *string
	if raw == nil || json.Unmarshal(raw, &text) != nil || text == nil {
		return "", false
	}
	return masked(*text), true
}

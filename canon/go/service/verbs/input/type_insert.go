package inputverbs

// The observer's own insert is not an injector plan, but it is an input all the same: it goes through the journal, so it is
// sent at most once and a repeated request inserts nothing.

import (
	"context"
	"errors"
	"fmt"

	"frostline/domain/model"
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

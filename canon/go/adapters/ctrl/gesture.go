package ctrl

import (
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"time"

	"frostline/domain/model"
)

// planMargin is what a "plan" call may take beyond the injector wait it asks for: the server's own budget and the wire.
const planMargin = 30 * time.Second

// GestureDevice is a TapDevice that injects one plan of many steps (a swipe, keys) through the same request log.
type GestureDevice struct { //nolint:govet // one value per call
	*TapDevice
	// Steps is the encoded plan; the InputPlan injected must carry its digest.
	Steps []byte
	// Await is how long the device may take to play the plan. Zero publishes it and returns a queued receipt: a frame-step
	// take holds the device clock and runs it at its next step.
	Await time.Duration
	// Salt, when set, keys the digest the plan carries.
	Salt []byte
}

type planParams struct {
	RID        string              `json:"rid"`
	Epoch      model.ReceiverEpoch `json:"epoch"`
	Steps      []byte              `json:"steps"`
	Generation model.Generation    `json:"generation"`
	AwaitMS    int64               `json:"await_ms"`
}

// maxAwait is the longest injector wait the server admits.
const maxAwait = time.Hour

// StepsDigest is the InputPlan.Gesture of encoded steps. A salt keys it, for steps whose plain digest would let a reader
// of the journal guess what they typed.
func StepsDigest(steps []byte, salt ...byte) string {
	if len(salt) != 0 {
		mac := hmac.New(sha256.New, salt)
		_, _ = mac.Write(steps)
		return hex.EncodeToString(mac.Sum(nil))
	}
	sum := sha256.Sum256(steps)
	return hex.EncodeToString(sum[:])
}

// Inject issues exactly one "plan" call. Ambiguous failures are reported as transport errors, as a tap's are.
func (d *GestureDevice) Inject(ctx context.Context, plan *model.InputPlan, id model.RequestID, _ model.Budget) (model.ActionReceipt, error) {
	if plan.Session != d.Scope.Session || plan.AppEpoch != d.Scope.AppEpoch {
		return nil, model.Fail(model.CodeStaleSession, model.StageInject, model.EffectNone, "input scope changed")
	}
	if plan.Route != model.RouteControl || plan.Gesture != StepsDigest(d.Steps, d.Salt...) {
		return nil, model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, "the plan needs an active control receiver and its own steps")
	}
	await := min(max(d.Await, 0), maxAwait)
	params, err := json.Marshal(planParams{RID: d.requestKey(id), Epoch: d.Receiver.Epoch, Generation: d.Receiver.Generation,
		Steps: d.Steps, AwaitMS: await.Milliseconds()})
	if err != nil {
		return nil, fmt.Errorf("encode plan: %w", err)
	}
	raw, err := d.Client.callWithin(ctx, await+planMargin, "plan", params)
	if err != nil {
		return nil, classifyTapError(err)
	}
	var result tapResult
	want := "done"
	if await == 0 {
		want = "queued"
	}
	if err := json.Unmarshal(raw, &result); err != nil || result.Injector != want || result.Plan <= 0 {
		return nil, ErrProtocol
	}
	receipt := model.Receipt{Session: plan.Session, AppEpoch: plan.AppEpoch, RequestID: id, At: d.Clock.Now(), InjectorPlan: result.Plan,
		StretchedMS: max(result.StretchedMS, 0)}
	if await == 0 {
		return model.QueuedReceipt{Receipt: receipt}, nil
	}
	return model.DeliveredReceipt{Receipt: receipt}, nil
}

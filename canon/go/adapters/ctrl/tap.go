package ctrl

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"frostline/domain/model"
	"frostline/ports"
)

// TapDevice binds a resident receiver to one trusted session, caller and observation port. One value per tap call.
type TapDevice struct { //nolint:govet // one value per call: field order follows the call, not pointer alignment
	Clock    ports.Clock
	Observer interface {
		Observe(context.Context, ports.EvidenceRequest, model.Budget) (model.Observation, error)
	}
	Owner    model.Owner
	Client   Client
	Receiver model.ReceiverIdentity
	Scope    ports.Scope
}

type tapParams struct {
	RID        string                `json:"rid"`
	Epoch      model.ReceiverEpoch   `json:"epoch"`
	Generation model.Generation      `json:"generation"`
	Hold       model.AppMilliseconds `json:"hold_ms"`
	X          float64               `json:"x"`
	Y          float64               `json:"y"`
}

type tapResult struct {
	Injector string       `json:"injector"`
	Plan     model.PlanID `json:"plan"`
	// StretchedMS: the gesture waited for an app that read it late.
	StretchedMS int64 `json:"stretched_ms"`
}

type logParams struct {
	RID string `json:"rid"`
}

type tombstoneParams struct {
	RID        string              `json:"rid"`
	Epoch      model.ReceiverEpoch `json:"epoch"`
	Generation model.Generation    `json:"generation"`
}

type logResult struct {
	State      string              `json:"state"`
	Epoch      model.ReceiverEpoch `json:"epoch"`
	Generation model.Generation    `json:"generation"`
}

// requestKey scopes the receiver's flat request namespace to the admitted caller.
func (d *TapDevice) requestKey(id model.RequestID) string {
	sum := sha256.Sum256([]byte(string(d.Owner) + "\x00" + string(id)))
	return hex.EncodeToString(sum[:])
}

// Inject issues exactly one control call. Ambiguous failures are reported as transport errors.
func (d *TapDevice) Inject(ctx context.Context, plan *model.InputPlan, id model.RequestID, _ model.Budget) (model.ActionReceipt, error) {
	if plan.Session != d.Scope.Session || plan.AppEpoch != d.Scope.AppEpoch {
		return nil, model.Fail(model.CodeStaleSession, model.StageInject, model.EffectNone, "tap scope changed")
	}
	if plan.Route != model.RouteControl {
		return nil, model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone, "tap requires an active control receiver")
	}
	params, err := json.Marshal(tapParams{RID: d.requestKey(id), Epoch: d.Receiver.Epoch,
		Generation: d.Receiver.Generation, X: plan.Point.X, Y: plan.Point.Y, Hold: plan.Hold})
	if err != nil {
		return nil, fmt.Errorf("encode tap: %w", err)
	}
	raw, err := d.Client.Call(ctx, "tap", params)
	if err != nil {
		return nil, classifyTapError(err)
	}
	var result tapResult
	if err := json.Unmarshal(raw, &result); err != nil || result.Injector != "done" || result.Plan <= 0 {
		return nil, ErrProtocol
	}
	return model.DeliveredReceipt{Receipt: model.Receipt{Session: plan.Session, AppEpoch: plan.AppEpoch,
		RequestID: id, At: d.Clock.Now(), InjectorPlan: result.Plan}}, nil
}

func classifyTapError(err error) error {
	if errors.Is(err, ErrStale) {
		return model.Fail(model.CodeStaleSession, model.StageInject, model.EffectNone, "tap receiver changed before injection")
	}
	var remote *RemoteError
	if errors.As(err, &remote) {
		var data struct {
			Sent     bool `json:"sent"`
			NotTaken bool `json:"not_taken"`
		}
		if json.Unmarshal(remote.Data, &data) != nil || data.Sent {
			return fmt.Errorf("the control call may have sent input: %w", err)
		}
		if remote.Code == "outcome-unknown" && data.NotTaken { // why nothing took it, by the device's word alone: still no proof
			return model.Fail(model.CodeOutcomeUnknown, model.StageInject, model.EffectUnknown, remote.Message)
		}
		switch remote.Code {
		case "stale-epoch", "stale-session", "unavailable", "no-session":
			return model.Fail(model.CodeStaleSession, model.StageInject, model.EffectNone, remote.Message)
		case "tombstoned":
			return model.Fail(model.CodeServiceRestarting, model.StageInject, model.EffectNone, remote.Message)
		case "busy":
			return model.Fail(model.CodeBusy, model.StageInject, model.EffectNone, remote.Message)
		case "timeout":
			return model.Fail(model.CodeDeadline, model.StageInject, model.EffectNone, remote.Message)
		case "usage":
			return model.Fail(model.CodeUsage, model.StageInject, model.EffectNone, remote.Message)
		}
	}
	return fmt.Errorf("control tap result: %w", err)
}

// Observe reads settle evidence from the bound observation port.
func (d *TapDevice) Observe(ctx context.Context, evidence ports.EvidenceRequest, budget model.Budget) (model.Observation, error) {
	if evidence.Session != d.Scope.Session || evidence.AppEpoch != d.Scope.AppEpoch {
		return nil, model.Fail(model.CodeStaleSession, model.StageSettle, model.EffectNone, "tap evidence scope changed")
	}
	if d.Observer == nil {
		return nil, model.Fail(model.CodeEvidenceUnavailable, model.StageSettle, model.EffectNone, "tap evidence unavailable")
	}
	observation, err := d.Observer.Observe(ctx, evidence, budget)
	if err != nil {
		return nil, fmt.Errorf("tap evidence: %w", err)
	}
	return observation, nil
}

// AwaitPresent waits on the resident for the display's activity count to pass after, at most wait (whole milliseconds, 1 to
// 1000): the settle samples at the frame that came. presented is false when none came.
func (d *TapDevice) AwaitPresent(ctx context.Context, after uint64, wait time.Duration) (bool, error) {
	ms := uint16(min(max(wait.Milliseconds(), 1), 1000)) //nolint:gosec // 1..1000
	count, err := d.Client.PresentWait(ctx, d.Client.bound(), after, ms)
	if err != nil {
		return false, fmt.Errorf("wait for a presented frame: %w", err)
	}
	return count != nil, nil
}

// Seen returns trusted request-log state and discards guest receipt evidence.
func (d *TapDevice) Seen(ctx context.Context, scope ports.Scope, receiver model.ReceiverIdentity, id model.RequestID) (ports.RequestStatus, error) {
	if d.Scope != scope {
		return 0, ports.ErrStaleGeneration
	}
	raw, _ := json.Marshal(logParams{RID: d.requestKey(id)})
	result, err := d.readLog(ctx, "seen", raw, receiver)
	if err != nil {
		return 0, err
	}
	switch result.State {
	case "seen":
		return ports.RequestSeen, nil
	case "not_seen":
		return ports.RequestNotSeen, nil
	case "tombstoned":
		return ports.RequestTombstoned, nil
	}
	return 0, ErrProtocol
}

// Tombstone returns true only after the server confirms a fence within the original receiver identity.
func (d *TapDevice) Tombstone(ctx context.Context, scope ports.Scope, receiver model.ReceiverIdentity, id model.RequestID) (bool, error) {
	if d.Scope != scope {
		return false, ports.ErrStaleGeneration
	}
	raw, _ := json.Marshal(tombstoneParams{RID: d.requestKey(id), Epoch: receiver.Epoch, Generation: receiver.Generation})
	result, err := d.readLog(ctx, "tombstone", raw, receiver)
	if err != nil {
		return false, err
	}
	return result.State == "tombstoned", nil
}

func (d *TapDevice) readLog(ctx context.Context, method string, params json.RawMessage, receiver model.ReceiverIdentity) (logResult, error) {
	raw, err := d.Client.Call(ctx, method, params)
	if err != nil {
		return logResult{}, fmt.Errorf("control %s: %w", method, err)
	}
	var result logResult
	if json.Unmarshal(raw, &result) != nil {
		return logResult{}, ErrProtocol
	}
	if result.Epoch != receiver.Epoch {
		return logResult{}, ErrStale
	}
	if result.Generation != receiver.Generation {
		return logResult{}, ports.ErrStaleGeneration
	}
	return result, nil
}

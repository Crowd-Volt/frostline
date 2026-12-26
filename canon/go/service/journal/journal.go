// Package journal durably records a mutation before sending it once, and commits its receipt and settlement together.
package journal

import (
	"context"
	"errors"
	"fmt"
	"time"

	"frostline/domain/budget"
	"frostline/domain/model"
	"frostline/domain/request"
	"frostline/domain/settle"
	"frostline/ports"
)

// Journal records intents and receipts in an OperationStore.
type Journal struct {
	store    ports.OperationStore
	clock    ports.Clock
	settleBy time.Duration
}

// DefaultBookkeeping bounds the writes after a send, which run detached from the caller's context.
const DefaultBookkeeping = 5 * time.Second

// New returns a journal over store, using clock for deadline checks.
func New(store ports.OperationStore, clock ports.Clock) *Journal {
	return &Journal{store: store, clock: clock, settleBy: DefaultBookkeeping}
}

// bookkeeping returns a context that outlives a cancelled caller but not the bookkeeping deadline.
func (j *Journal) bookkeeping(ctx context.Context) (context.Context, context.CancelFunc) {
	return context.WithTimeout(context.WithoutCancel(ctx), j.settleBy)
}

// Mutation is one admitted operation and the effects the journal runs around its durable records.
type Mutation struct {
	// Recheck revalidates authority and generation; it is required. It runs after the intent is durable and immediately
	// before Inject, and again before a stored receipt is returned to a repeated request. A model.CommandError return
	// rejects the mutation with no effect; any other error is treated the same way with a stale-session refusal.
	Recheck func(ctx context.Context) error
	// Inject performs the external effect once (see ports.Device.Inject for the error contract).
	Inject func(ctx context.Context) (model.ActionReceipt, error)
	// Settle runs for a validated delivered receipt before the final write. Its phase is persisted with the receipt.
	Settle func(ctx context.Context, receipt model.DeliveredReceipt) (settle.Phase, error)
	Op     request.Operation
	Budget model.Budget
}

// Unknown is the reply for a mutation whose delivery cannot be established.
func Unknown() model.CommandError {
	return model.Fail(model.CodeOutcomeUnknown, model.StageInject, model.EffectUnknown,
		"delivery could not be established")
}

// answer is what the caller of a request is told when the store fails it: nobody knows whether it was delivered. A record that is
// damaged is named, with what the caller can do; every new call has an id of its own, so running the command again works.
func answer(err error) model.CommandError {
	var damaged *ports.DamagedRecord
	if !errors.As(err, &damaged) {
		return Unknown()
	}
	return model.Fail(model.CodeOutcomeUnknown, model.StagePlan, model.EffectUnknown, fmt.Sprintf(
		"the record of request %s (device %s, launch %d) is damaged: whether it was sent before is unknown, and nothing was sent now; "+
			"look at the screen, then run the command again",
		damaged.Key.RequestID, damaged.Key.Session.DeviceID, damaged.Key.Session.Generation))
}

// Stale is the refusal for a generation that changed before injection.
func Stale() model.CommandError {
	return model.Fail(model.CodeStaleSession, model.StagePlan, model.EffectNone, "session is stale")
}

func deadline() model.CommandError {
	return model.Fail(model.CodeDeadline, model.StagePlan, model.EffectNone,
		"request deadline reached before injection")
}

// Run executes m and returns its receipt or the command failure.
func (j *Journal) Run(ctx context.Context, m *Mutation) (model.ActionReceipt, error) {
	state, err := j.RunSettled(ctx, m)
	if err != nil {
		return nil, err
	}
	switch state := state.(type) {
	case request.DeliveredState:
		return state.Receipt, nil
	case request.QueuedState:
		return state.Receipt, nil
	case request.RejectedState:
		return nil, state.Error
	case request.AdmittedState, request.IntentRecordedState, request.InjectedState, request.OutcomeUnknownState:
	}
	return nil, Unknown()
}

// RunSettled executes m and returns its persisted terminal record. A settlement error can accompany a
// delivered record when the call is interrupted after delivery.
func (j *Journal) RunSettled(ctx context.Context, m *Mutation) (request.State, error) {
	if m.Recheck == nil || m.Inject == nil {
		return nil, &model.InvalidValue{Field: "mutation recheck and inject"}
	}
	intent, _, err := request.Transition(request.AdmittedState{Op: m.Op}, request.Persist{})
	if err != nil {
		return nil, fmt.Errorf("plan intent: %w", err)
	}
	recorded, err := j.store.CompareAndSwapOperation(ctx, nil, intent)
	switch {
	case errors.Is(err, ports.ErrJournalFull):
		return nil, model.Fail(model.CodeBusy, model.StagePlan, model.EffectNone, "relaunch the device: its input log is full; nothing was sent")
	case errors.Is(err, ports.ErrStaleGeneration):
		return nil, Stale()
	case err != nil:
		return nil, answer(err)
	case !recorded:
		return j.replay(ctx, m)
	}
	if budget.Exhausted(m.Budget, j.clock.Now()) {
		return j.finish(ctx, intent, request.InjectionRejected{Error: deadline()})
	}
	if refusal := recheck(ctx, m); refusal != nil {
		return j.finish(ctx, intent, request.InjectionRejected{Error: *refusal})
	}
	if ctx.Err() != nil || budget.Exhausted(m.Budget, j.clock.Now()) {
		return j.finish(ctx, intent, request.InjectionRejected{Error: deadline()})
	}
	receipt, err := m.Inject(ctx)
	var refused model.CommandError
	switch {
	case err == nil:
		delivered, isDelivered := receipt.(model.DeliveredReceipt)
		event := request.ReceiptArrived{Receipt: receipt}
		if m.Settle != nil && isDelivered {
			if _, _, validationErr := request.Transition(intent, event); validationErr == nil {
				event.Settlement, err = m.Settle(ctx, delivered)
			}
		}
		state, commitErr := j.finish(ctx, intent, event)
		if commitErr != nil {
			return nil, commitErr
		}
		return state, err
	case errors.As(err, &refused) && refused.Effect == model.EffectNone && refused.Validate() == nil:
		return j.finish(ctx, intent, request.InjectionRejected{Error: refused})
	default:
		state, commitErr := j.finish(ctx, intent, request.LostReceipt{})
		// the device may have said why nothing took the input: the record stays unknown, and the caller hears the reason
		if errors.As(err, &refused) && refused.Code == model.CodeOutcomeUnknown && refused.Validate() == nil && state != nil {
			return state, refused
		}
		return state, commitErr
	}
}

// recheck runs the caller's recheck and normalizes its refusal to a no-effect CommandError.
func recheck(ctx context.Context, m *Mutation) *model.CommandError {
	err := m.Recheck(ctx)
	if err == nil {
		return nil
	}
	var refused model.CommandError
	if errors.As(err, &refused) && refused.Effect == model.EffectNone && refused.Validate() == nil {
		return &refused
	}
	stale := Stale()
	return &stale
}

// replay answers a request id that already has a record. It never injects.
func (j *Journal) replay(ctx context.Context, m *Mutation) (request.State, error) {
	prior, found, err := j.store.Operation(ctx, ports.KeyOf(&m.Op))
	if errors.Is(err, ports.ErrReceiptEvicted) {
		return nil, model.Fail(model.CodeOutcomeUnknown, model.StagePlan, model.EffectUnknown,
			"the receipt for this request id expired; it will not be sent again")
	}
	if err != nil {
		return nil, answer(err)
	}
	if !found {
		return nil, Unknown()
	}
	if request.OperationOf(prior).Plan != m.Op.Plan {
		return nil, model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone,
			"request id already belongs to another operation")
	}
	switch prior := prior.(type) {
	case request.QueuedState:
		if recheck(ctx, m) == nil {
			return prior, nil
		}
	case request.DeliveredState:
		if recheck(ctx, m) == nil {
			return prior, nil
		}
	case request.RejectedState:
		return prior, nil
	case request.AdmittedState, request.IntentRecordedState, request.InjectedState, request.OutcomeUnknownState:
	}
	return nil, Unknown()
}

// finish commits the outcome. An invalid or foreign receipt cannot establish delivery.
func (j *Journal) finish(ctx context.Context, intent request.State, event request.Event) (request.State, error) {
	after, _, err := request.Transition(intent, event)
	if err != nil {
		after, _, err = request.Transition(intent, request.LostReceipt{})
	}
	if err != nil {
		return nil, Unknown()
	}
	detached, cancel := j.bookkeeping(ctx)
	defer cancel()
	if ok, casErr := j.store.CompareAndSwapOperation(detached, intent, after); casErr != nil || !ok {
		return nil, Unknown()
	}
	if after.Phase() == request.OutcomeUnknown {
		return after, Unknown()
	}
	return after, nil
}

// Lookup returns the record of a request, or found == false. It backs `frostline receipt ID`.
func (j *Journal) Lookup(ctx context.Context, key ports.OperationKey) (request.State, bool, error) {
	if err := key.Validate(); err != nil {
		return nil, false, err
	}
	state, found, err := j.store.Operation(ctx, key)
	if err != nil {
		return nil, false, fmt.Errorf("receipt lookup: %w", err)
	}
	return state, found, nil
}

// LookupID returns a receipt owned by the authenticated caller, including after the session ends.
func (j *Journal) LookupID(ctx context.Context, owner model.Owner, id model.RequestID, device model.DeviceID) (
	request.State, bool, error) {
	if owner == "" || len(id) == 0 || len(id) > request.MaxRequestID {
		return nil, false, &model.InvalidValue{Field: "receipt lookup identity"}
	}
	state, found, err := j.store.FindOperation(ctx, owner, id, device)
	if damaged := (*ports.DamagedRecord)(nil); errors.As(err, &damaged) {
		return nil, false, answer(err)
	}
	if err != nil {
		return nil, false, fmt.Errorf("receipt lookup: %w", err)
	}
	return state, found, nil
}

// Reconciled counts what Reconcile settled.
type Reconciled struct {
	// Unsent intents rejected with no effect.
	Unsent int
	// Unknown injections that may have been delivered.
	Unknown int
	// Stale counts intents whose receiver generation changed.
	Stale int
}

// Restarted is the rejection recorded for an intent the service never sent before it restarted.
func Restarted() model.CommandError {
	return model.Fail(model.CodeServiceRestarting, model.StagePlan, model.EffectNone,
		"service restarted before injection")
}

// Reconcile settles every pending record after a restart. Run it before the service accepts calls.
func (j *Journal) Reconcile(ctx context.Context, open func(context.Context, model.Owner, ports.Scope) (ports.RequestLog, error)) (Reconciled, error) {
	pending, err := j.store.PendingOperations(ctx)
	if err != nil {
		return Reconciled{}, fmt.Errorf("reconcile: %w", err)
	}
	var done Reconciled
	for _, state := range pending {
		op := request.OperationOf(state)
		var event request.Event
		switch state.(type) {
		case request.IntentRecordedState, request.InjectedState:
			event = recoverIntent(ctx, &op, open)
		case request.AdmittedState, request.QueuedState, request.DeliveredState, request.RejectedState,
			request.OutcomeUnknownState:
			continue
		}
		after, _, err := request.Transition(state, event)
		if err != nil {
			after, _, err = request.Transition(state, request.LostReceipt{})
			if err != nil {
				return done, fmt.Errorf("reconcile %v: %w", ports.KeyOf(&op), err)
			}
		}
		ok, err := j.store.CompareAndSwapOperation(ctx, state, after)
		if err != nil {
			return done, fmt.Errorf("reconcile %v: %w", ports.KeyOf(&op), err)
		}
		if !ok {
			continue
		}
		switch after := after.(type) {
		case request.RejectedState:
			if after.Error.Code == model.CodeStaleSession {
				done.Stale++
			} else {
				done.Unsent++
			}
		case request.DeliveredState, request.QueuedState:
		case request.OutcomeUnknownState:
			done.Unknown++
		case request.AdmittedState, request.IntentRecordedState, request.InjectedState:
		}
	}
	return done, nil
}

// recoverIntent resolves acceptance, fencing a late send before reporting a known unsent request.
func recoverIntent(ctx context.Context, op *request.Operation,
	open func(context.Context, model.Owner, ports.Scope) (ports.RequestLog, error)) request.Event {
	if open == nil || op.Receiver.Validate() != nil {
		return request.LostReceipt{}
	}
	scope := ports.Scope{Session: op.Plan.Session, AppEpoch: op.Plan.AppEpoch}
	log, err := open(ctx, op.Owner, scope)
	if err != nil || log == nil {
		return request.LostReceipt{}
	}
	status, err := log.Seen(ctx, scope, op.Receiver, op.RequestID)
	if errors.Is(err, ports.ErrStaleGeneration) {
		return request.InjectionRejected{Error: Stale()}
	}
	if err != nil {
		return request.LostReceipt{}
	}
	switch status {
	case ports.RequestTombstoned:
		return request.InjectionRejected{Error: Restarted()}
	case ports.RequestNotSeen:
		blocked, err := log.Tombstone(ctx, scope, op.Receiver, op.RequestID)
		if err == nil && blocked {
			return request.InjectionRejected{Error: Restarted()}
		}
	case ports.RequestSeen:
	}
	return request.LostReceipt{}
}

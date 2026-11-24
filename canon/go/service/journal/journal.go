// Package journal runs one admitted mutation through its durable intent record, so that a lost reply, a crash or a
// retried request id can never inject twice.
//
// The sequence for a new request id is:
//
//  1. IntentRecorded is committed. A request id that already has a record never reaches the injector: the journal
//     answers from the record (receipt, rejection or OutcomeUnknown).
//  2. Injected is committed before the injector is called.
//  3. The caller's recheck runs against the current generation, right before the external effect.
//  4. The injector is called once. Its receipt, refusal or loss is committed as the result.
//
// The generation is fenced three times. The store refuses the intent and the Injected record unless the device's
// live snapshot is the operation's generation and epoch (checked in the write's own transaction), the recheck runs
// right before the send, and the receiver refuses a plan for another generation (ports.Device.Inject). So a reset
// that publishes generation N+1 cannot be overtaken by a send for N.
//
// Everything after the send is bookkeeping the caller cannot cancel: it runs on a detached context with its own
// deadline, so a disconnect after the receipt arrives still records it.
//
// After a restart, Reconcile settles every record a crash left pending: an intent that never reached step 2 is
// rejected with no effect, and an Injected record becomes OutcomeUnknown.
package journal

import (
	"context"
	"errors"
	"fmt"
	"time"

	"frostline/domain/budget"
	"frostline/domain/machine"
	"frostline/domain/model"
	"frostline/domain/request"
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
	// Recheck revalidates authority and generation; it is required. It runs after Injected is durable and immediately
	// before Inject, and again before a stored receipt is returned to a repeated request. A model.CommandError return
	// rejects the mutation with no effect; any other error is treated the same way with a stale-session refusal.
	Recheck func(ctx context.Context) error
	// Inject performs the external effect once (see ports.Device.Inject for the error contract).
	Inject func(ctx context.Context) (model.ActionReceipt, error)
	Op     request.Operation
	Budget model.Budget
}

// Unknown is the reply for a mutation whose delivery cannot be established.
func Unknown() model.CommandError {
	return model.Fail(model.CodeOutcomeUnknown, model.StageInject, model.EffectUnknown,
		"delivery could not be established")
}

// Stale is the refusal for a generation that changed before injection.
func Stale() model.CommandError {
	return model.Fail(model.CodeStaleSession, model.StagePlan, model.EffectNone, "session is stale")
}

func deadline() model.CommandError {
	return model.Fail(model.CodeDeadline, model.StagePlan, model.EffectNone,
		"request deadline reached before injection")
}

// Run executes m and returns its receipt or a model.CommandError. It returns *model.InvalidValue for an invalid
// operation. Every other failure, including a store failure after injection, is a CommandError.
func (j *Journal) Run(ctx context.Context, m *Mutation) (model.ActionReceipt, error) {
	if m.Recheck == nil || m.Inject == nil {
		return nil, &model.InvalidValue{Field: "mutation recheck and inject"}
	}
	if err := m.Op.Validate(); err != nil {
		return nil, err
	}
	intent, _, err := request.Transition(request.AdmittedState{Op: m.Op}, request.Persist{})
	if err != nil {
		return nil, err
	}
	recorded, err := j.store.CompareAndSwapOperation(ctx, nil, intent)
	switch {
	case errors.Is(err, ports.ErrJournalFull):
		return nil, model.Fail(model.CodeBusy, model.StagePlan, model.EffectNone, "receipt journal is full")
	case errors.Is(err, ports.ErrStaleGeneration):
		return nil, Stale()
	case err != nil:
		return nil, Unknown()
	case !recorded:
		return j.replay(ctx, m)
	}

	if budget.Exhausted(m.Budget, j.clock.Now()) {
		rejected, _, rejectErr := request.Transition(intent, request.InjectionRejected{Error: deadline()})
		if rejectErr != nil {
			return nil, rejectErr
		}
		// Nothing was sent, so the refusal stands even if a concurrent writer moved the record first.
		if _, casErr := j.store.CompareAndSwapOperation(ctx, intent, rejected); casErr != nil {
			return nil, Unknown()
		}
		return nil, deadline()
	}

	injected, _, err := request.Transition(intent, request.BeginInjection{})
	if err != nil {
		return nil, err
	}
	active, isInjected := injected.(request.InjectedState)
	if !isInjected {
		return nil, Unknown()
	}
	// Injected is durable before the effect: after a crash it can only resolve to OutcomeUnknown, never a resend.
	ok, casErr := j.store.CompareAndSwapOperation(ctx, intent, active)
	if errors.Is(casErr, ports.ErrStaleGeneration) {
		return j.refuse(ctx, intent, Stale())
	}
	if casErr != nil || !ok {
		return nil, Unknown()
	}
	if refusal := recheck(ctx, m); refusal != nil {
		return j.finish(ctx, &active, request.InjectionRejected{Error: *refusal})
	}
	if budget.Exhausted(m.Budget, j.clock.Now()) {
		return j.finish(ctx, &active, request.InjectionRejected{Error: deadline()})
	}
	receipt, err := m.Inject(ctx)
	var refused model.CommandError
	switch {
	case err == nil && model.ValidateReceipt(receipt) == nil:
		return j.finish(ctx, &active, request.ReceiptArrived{Receipt: receipt})
	case errors.As(err, &refused) && refused.Effect == model.EffectNone && refused.Validate() == nil:
		return j.finish(ctx, &active, request.InjectionRejected{Error: refused})
	default:
		return j.finish(ctx, &active, request.LostReceipt{})
	}
}

// refuse records a no-effect refusal of an unsent intent and returns it.
func (j *Journal) refuse(ctx context.Context, intent request.State, refusal model.CommandError) (model.ActionReceipt,
	error) {
	rejected, _, err := request.Transition(intent, request.InjectionRejected{Error: refusal})
	if err != nil {
		return nil, err
	}
	detached, cancel := j.bookkeeping(ctx)
	defer cancel()
	if _, err := j.store.CompareAndSwapOperation(detached, intent, rejected); err != nil {
		return nil, Unknown()
	}
	return nil, refusal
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
func (j *Journal) replay(ctx context.Context, m *Mutation) (model.ActionReceipt, error) {
	prior, found, err := j.store.Operation(ctx, ports.KeyOf(&m.Op))
	if errors.Is(err, ports.ErrReceiptEvicted) {
		return nil, model.Fail(model.CodeOutcomeUnknown, model.StagePlan, model.EffectUnknown,
			"the receipt for this request id expired; it will not be sent again")
	}
	if err != nil || !found {
		return nil, Unknown()
	}
	if request.OperationOf(prior) != m.Op {
		return nil, model.Fail(model.CodeUsage, model.StagePlan, model.EffectNone,
			"request id already belongs to another operation")
	}
	switch prior := prior.(type) {
	case request.QueuedState:
		if recheck(ctx, m) == nil {
			return prior.Receipt, nil
		}
	case request.DeliveredState:
		if recheck(ctx, m) == nil {
			return prior.Receipt, nil
		}
	case request.RejectedState:
		return nil, prior.Error
	case request.AdmittedState, request.IntentRecordedState, request.InjectedState, request.OutcomeUnknownState:
	}
	return nil, Unknown()
}

// finish commits the injector's result. A receipt for another generation, epoch or request id is a lost receipt.
func (j *Journal) finish(ctx context.Context, active *request.InjectedState, event request.Event) (
	model.ActionReceipt, error) {
	after, _, err := request.Transition(*active, event)
	var illegal *machine.IllegalTransition
	if errors.As(err, &illegal) {
		after, _, err = request.Transition(*active, request.LostReceipt{})
	}
	if err != nil {
		return nil, Unknown()
	}
	detached, cancel := j.bookkeeping(ctx)
	defer cancel()
	if ok, casErr := j.store.CompareAndSwapOperation(detached, *active, after); casErr != nil || !ok {
		return nil, Unknown()
	}
	switch after := after.(type) {
	case request.QueuedState:
		return after.Receipt, nil
	case request.DeliveredState:
		return after.Receipt, nil
	case request.RejectedState:
		return nil, after.Error
	case request.AdmittedState, request.IntentRecordedState, request.InjectedState, request.OutcomeUnknownState:
	}
	return nil, Unknown()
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

// Reconciled counts what Reconcile settled.
type Reconciled struct {
	// Unsent intents rejected with no effect.
	Unsent int
	// Unknown injections that may have been delivered.
	Unknown int
}

// Restarted is the rejection recorded for an intent the service never sent before it restarted.
func Restarted() model.CommandError {
	return model.Fail(model.CodeServiceRestarting, model.StagePlan, model.EffectNone,
		"service restarted before injection")
}

// Reconcile settles every pending record after a restart. Run it before the service accepts calls.
func (j *Journal) Reconcile(ctx context.Context) (Reconciled, error) {
	pending, err := j.store.PendingOperations(ctx)
	if err != nil {
		return Reconciled{}, fmt.Errorf("reconcile: %w", err)
	}
	var done Reconciled
	for _, state := range pending {
		op := request.OperationOf(state)
		var event request.Event
		switch state.(type) {
		case request.IntentRecordedState:
			event = request.InjectionRejected{Error: Restarted()}
		case request.InjectedState:
			event = request.LostReceipt{}
		case request.AdmittedState, request.QueuedState, request.DeliveredState, request.RejectedState,
			request.OutcomeUnknownState:
			continue
		}
		after, _, err := request.Transition(state, event)
		if err != nil {
			return done, fmt.Errorf("reconcile %v: %w", ports.KeyOf(&op), err)
		}
		ok, err := j.store.CompareAndSwapOperation(ctx, state, after)
		if err != nil {
			return done, fmt.Errorf("reconcile %v: %w", ports.KeyOf(&op), err)
		}
		if !ok {
			continue
		}
		if after.Phase() == request.Rejected {
			done.Unsent++
		} else {
			done.Unknown++
		}
	}
	return done, nil
}

// Package request owns the delivery of one mutation through a durable intent and generation-scoped receipts.
//
// The service commits the intent before injection and the result after injection. The receiver's request log
// resolves a pending intent after restart. No terminal outcome leads back to injection.
package request

import (
	"fmt"

	"frostline/domain/machine"
	"frostline/domain/model"
	"frostline/domain/settle"
)

// MaxRequestID is the longest request id, in bytes.
const MaxRequestID = 128

// Phase is the request state tag.
type Phase uint8

// The request phases.
const (
	Admitted Phase = iota + 1
	IntentRecorded
	Injected
	Queued
	Delivered
	Rejected
	OutcomeUnknown
)

func (p Phase) String() string {
	switch p {
	case Admitted:
		return "admitted"
	case IntentRecorded:
		return "intent_recorded"
	case Injected:
		return "injected"
	case Queued:
		return "queued"
	case Delivered:
		return "delivered"
	case Rejected:
		return "rejected"
	case OutcomeUnknown:
		return "outcome_unknown"
	}
	return fmt.Sprintf("request.Phase(%d)", uint8(p))
}

// Phases lists every phase.
func Phases() []Phase {
	return []Phase{Admitted, IntentRecorded, Injected, Queued, Delivered, Rejected, OutcomeUnknown}
}

// ParsePhase is the inverse of Phase.String.
func ParsePhase(s string) (Phase, bool) {
	for _, p := range Phases() {
		if p.String() == s {
			return p, true
		}
	}
	return 0, false
}

// Pending reports whether a record in this phase may still have an injection in flight or not yet attempted.
func (p Phase) Pending() bool { return p == IntentRecorded || p == Injected }

// Operation is one admitted mutation: the caller, its request id and the plan it will inject.
type Operation struct {
	Owner     model.Owner
	RequestID model.RequestID
	Receiver  model.ReceiverIdentity
	Plan      model.InputPlan
}

// Validate requires an owner, a request id of 1 to MaxRequestID bytes and a valid plan.
func (o *Operation) Validate() error {
	if o.Owner == "" || len(o.RequestID) == 0 || len(o.RequestID) > MaxRequestID {
		return &model.InvalidValue{Field: "request identity"}
	}
	if o.Receiver != (model.ReceiverIdentity{}) {
		if err := o.Receiver.Validate(); err != nil {
			return err
		}
	}
	return o.Plan.Validate()
}

// State is a request delivery state. OperationOf and ValidateState cover every member.
//
//sumtype:decl
type State interface {
	isState()
	// Phase is the state's tag.
	Phase() Phase
}

type (
	// AdmittedState is a planned operation with no durable record yet.
	AdmittedState struct{ Op Operation }
	// IntentRecordedState is durable and may already have reached the receiver.
	IntentRecordedState struct{ Op Operation }
	// InjectedState represents a possible delivery in older journal records.
	InjectedState struct{ Op Operation }
	// QueuedState holds a queued receipt.
	QueuedState struct {
		Receipt model.QueuedReceipt
		Op      Operation
	}
	// DeliveredState holds a delivered receipt.
	DeliveredState struct {
		Receipt    model.DeliveredReceipt
		Op         Operation
		Settlement settle.Phase
	}
	// RejectedState means the injector refused with no effect.
	RejectedState struct {
		Error model.CommandError
		Op    Operation
	}
	// OutcomeUnknownState means delivery cannot be established.
	OutcomeUnknownState struct{ Op Operation }
)

func (AdmittedState) isState()       {}
func (IntentRecordedState) isState() {}
func (InjectedState) isState()       {}
func (QueuedState) isState()         {}
func (DeliveredState) isState()      {}
func (RejectedState) isState()       {}
func (OutcomeUnknownState) isState() {}

// Phase returns Admitted.
func (AdmittedState) Phase() Phase { return Admitted }

// Phase returns IntentRecorded.
func (IntentRecordedState) Phase() Phase { return IntentRecorded }

// Phase returns Injected.
func (InjectedState) Phase() Phase { return Injected }

// Phase returns Queued.
func (QueuedState) Phase() Phase { return Queued }

// Phase returns Delivered.
func (DeliveredState) Phase() Phase { return Delivered }

// Phase returns Rejected.
func (RejectedState) Phase() Phase { return Rejected }

// Phase returns OutcomeUnknown.
func (OutcomeUnknownState) Phase() Phase { return OutcomeUnknown }

// OperationOf returns the operation a state belongs to. A nil state has the zero operation.
func OperationOf(s State) Operation {
	switch s := s.(type) {
	case AdmittedState:
		return s.Op
	case IntentRecordedState:
		return s.Op
	case InjectedState:
		return s.Op
	case QueuedState:
		return s.Op
	case DeliveredState:
		return s.Op
	case RejectedState:
		return s.Op
	case OutcomeUnknownState:
		return s.Op
	}
	return Operation{}
}

// ValidateState checks that s is one of the state values (not nil, a pointer or a foreign type), that its operation is
// valid, that a receipt belongs to the operation's generation, epoch and request id, and that a rejection had no
// effect. Every entry point calls it before using a state.
func ValidateState(s State) error {
	var receipt *model.Receipt
	switch s := s.(type) {
	case QueuedState:
		receipt = &s.Receipt.Receipt
	case DeliveredState:
		receipt = &s.Receipt.Receipt
		if err := validateSettlement(s.Settlement); err != nil {
			return err
		}
	case RejectedState:
		if err := rejection(s.Error); err != nil {
			return err
		}
	case AdmittedState, IntentRecordedState, InjectedState, OutcomeUnknownState:
	default:
		return &model.InvalidValue{Field: "request state"}
	}
	op := OperationOf(s)
	if err := op.Validate(); err != nil {
		return err
	}
	if receipt != nil {
		if err := receipt.Validate(); err != nil {
			return err
		}
		if !belongs(*receipt, &op) {
			return &model.InvalidValue{Field: "receipt belongs to another operation"}
		}
	}
	return nil
}

func validateSettlement(phase settle.Phase) error {
	switch phase {
	case 0, settle.Settled, settle.MovingAtDeadline, settle.EvidenceUnavailable, settle.Invalidated:
		return nil
	case settle.Sampling, settle.NotDelivered:
	}
	return &model.InvalidValue{Field: "delivered settlement"}
}

// belongs reports whether a receipt answers the operation: same generation, app epoch and request id.
func belongs(r model.Receipt, op *Operation) bool {
	return r.Session == op.Plan.Session && r.AppEpoch == op.Plan.AppEpoch && r.RequestID == op.RequestID
}

func rejection(e model.CommandError) error {
	if err := e.Validate(); err != nil {
		return err
	}
	if e.Effect != model.EffectNone {
		return &model.InvalidValue{Field: "injection rejection requires no effect"}
	}
	return nil
}

// EventKind is the event tag.
type EventKind uint8

// The event kinds.
const (
	KindPersist EventKind = iota + 1
	KindBeginInjection
	KindQueuedReceipt
	KindDeliveredReceipt
	KindInjectionRejected
	KindLostReceipt
)

func (k EventKind) String() string {
	switch k {
	case KindPersist:
		return "Persist"
	case KindBeginInjection:
		return "BeginInjection"
	case KindQueuedReceipt:
		return "QueuedReceipt"
	case KindDeliveredReceipt:
		return "DeliveredReceipt"
	case KindInjectionRejected:
		return "InjectionRejected"
	case KindLostReceipt:
		return "LostReceipt"
	}
	return fmt.Sprintf("request.EventKind(%d)", uint8(k))
}

// Event is a request delivery event. Check it with ValidateEvent.
//
//sumtype:decl
type Event interface{ isEvent() }

type (
	// Persist requests the durable intent record.
	Persist struct{}
	// BeginInjection starts the one injection after the intent is durable.
	BeginInjection struct{}
	// ReceiptArrived carries the injector's receipt.
	ReceiptArrived struct {
		Receipt    model.ActionReceipt
		Settlement settle.Phase
	}
	// InjectionRejected is a refusal that had no effect on the device.
	InjectionRejected struct{ Error model.CommandError }
	// LostReceipt means delivery cannot be determined from the available receipts.
	LostReceipt struct{}
)

func (Persist) isEvent()           {}
func (BeginInjection) isEvent()    {}
func (ReceiptArrived) isEvent()    {}
func (InjectionRejected) isEvent() {}
func (LostReceipt) isEvent()       {}

// KindOf returns the event's tag. A receipt event is tagged by its receipt; nil is 0.
func KindOf(e Event) EventKind {
	switch e := e.(type) {
	case Persist:
		return KindPersist
	case BeginInjection:
		return KindBeginInjection
	case InjectionRejected:
		return KindInjectionRejected
	case LostReceipt:
		return KindLostReceipt
	case ReceiptArrived:
		switch e.Receipt.(type) {
		case model.QueuedReceipt:
			return KindQueuedReceipt
		case model.DeliveredReceipt:
			return KindDeliveredReceipt
		}
	}
	return 0
}

// ValidateEvent checks that e is one of the event values, with a valid receipt or a no-effect rejection.
func ValidateEvent(e Event) error {
	switch e := e.(type) {
	case Persist, BeginInjection, LostReceipt:
		return nil
	case ReceiptArrived:
		if err := model.ValidateReceipt(e.Receipt); err != nil {
			return err
		}
		if _, queued := e.Receipt.(model.QueuedReceipt); queued && e.Settlement != 0 {
			return &model.InvalidValue{Field: "queued settlement"}
		}
		return validateSettlement(e.Settlement)
	case InjectionRejected:
		return rejection(e.Error)
	}
	return &model.InvalidValue{Field: "request event"}
}

// Table returns the request delivery transition table. The table is immutable.
func Table() machine.Table[Phase, EventKind] { return table }

var table = machine.New(
	machine.R(Admitted, KindPersist, IntentRecorded),
	machine.R(Admitted, KindInjectionRejected, Rejected),
	machine.R(IntentRecorded, KindBeginInjection, Injected),
	machine.R(IntentRecorded, KindInjectionRejected, Rejected),
	machine.R(IntentRecorded, KindQueuedReceipt, Queued),
	machine.R(IntentRecorded, KindDeliveredReceipt, Delivered),
	machine.R(IntentRecorded, KindLostReceipt, OutcomeUnknown),
	machine.R(Injected, KindQueuedReceipt, Queued),
	machine.R(Injected, KindDeliveredReceipt, Delivered),
	machine.R(Injected, KindInjectionRejected, Rejected),
	machine.R(Injected, KindLostReceipt, OutcomeUnknown),
	machine.R(Queued, KindDeliveredReceipt, Delivered),
	machine.R(Queued, KindLostReceipt, OutcomeUnknown),
)

// Effect is what the service must do after a transition.
//
//sumtype:decl
type Effect interface{ isEffect() }

type (
	// RecordIntent persists the intent.
	RecordIntent struct{ State IntentRecordedState }
	// Inject describes the historical Injected transition.
	Inject struct{ State InjectedState }
	// RecordResult persists a Queued, Delivered, Rejected or OutcomeUnknown result.
	RecordResult struct{ State State }
)

func (RecordIntent) isEffect() {}
func (Inject) isEffect()       {}
func (RecordResult) isEffect() {}

// Transition applies event to state.
func Transition(state State, event Event) (State, []Effect, error) {
	if err := ValidateState(state); err != nil {
		return nil, nil, err
	}
	if err := ValidateEvent(event); err != nil {
		return nil, nil, err
	}
	phase, kind := state.Phase(), KindOf(event)
	target, err := table.Next(phase, kind)
	if err != nil {
		return nil, nil, err
	}
	op := OperationOf(state)
	illegal := machine.Illegal(phase, kind)
	var result State
	switch event := event.(type) {
	case Persist:
		intent := IntentRecordedState{Op: op}
		return intent, []Effect{RecordIntent{State: intent}}, nil
	case BeginInjection:
		injected := InjectedState{Op: op}
		return injected, []Effect{Inject{State: injected}}, nil
	case ReceiptArrived:
		r, _ := model.ReceiptOf(event.Receipt)
		if !belongs(r, &op) {
			return nil, nil, illegal
		}
		if queued, ok := state.(QueuedState); ok && r.At < queued.Receipt.At {
			return nil, nil, illegal
		}
		switch receipt := event.Receipt.(type) {
		case model.QueuedReceipt:
			result = QueuedState{Op: op, Receipt: receipt}
		case model.DeliveredReceipt:
			result = DeliveredState{Op: op, Receipt: receipt, Settlement: event.Settlement}
		}
	case InjectionRejected:
		result = RejectedState{Op: op, Error: event.Error}
	case LostReceipt:
		result = OutcomeUnknownState{Op: op}
	}
	if result == nil || result.Phase() != target {
		return nil, nil, illegal
	}
	return result, []Effect{RecordResult{State: result}}, nil
}

// CanReplace is the operation compare-and-swap policy every store enforces, after checking that its stored record
// equals expected. A new record must be an intent. A replacement must keep the operation and be a state Transition
// can produce from expected: a table row, a receipt for the same request, generation and epoch, a no-effect
// rejection, and a delivery no earlier than the queued receipt it follows.
func CanReplace(expected, replacement State) bool {
	if replacement == nil || ValidateState(replacement) != nil {
		return false
	}
	if expected == nil {
		return replacement.Phase() == IntentRecorded
	}
	if ValidateState(expected) != nil || OperationOf(expected) != OperationOf(replacement) ||
		!table.Allows(expected.Phase(), replacement.Phase()) {
		return false
	}
	queued, wasQueued := expected.(QueuedState)
	delivered, isDelivered := replacement.(DeliveredState)
	return !wasQueued || !isDelivered || delivered.Receipt.At >= queued.Receipt.At
}

// Settled reports whether a record in this phase can never change again, so it may be evicted or pruned.
func (p Phase) Settled() bool { return p == Delivered || p == Rejected || p == OutcomeUnknown }

// Fenced reports whether a store must check the live generation before writing replacement: a new intent, and the
// Injected record that precedes every send.
func Fenced(expected, replacement State) bool {
	return expected == nil || (replacement != nil && replacement.Phase() == Injected)
}

// Live reports whether the device's live snapshot admits the operation: the same generation and app epoch, in phase
// Ready. A nil snapshot admits nothing.
func Live(snapshot *model.Snapshot, op *Operation) bool {
	return snapshot != nil && snapshot.Session == op.Plan.Session && snapshot.AppEpoch == op.Plan.AppEpoch &&
		snapshot.Phase == model.PhaseReady
}

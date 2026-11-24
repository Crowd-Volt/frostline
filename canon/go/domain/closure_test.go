package domain_test

import (
	"errors"
	"testing"

	"frostline/domain/domaintest"
	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/domain/readiness"
	"frostline/domain/request"
	"frostline/domain/settle"
	"frostline/domain/tap"
)

// Review finding 9: an entry point refuses nil, typed-nil pointers, pointers to variants and foreign types that embed
// a variant, before any method runs on them.

// foreignReceipt satisfies model.ActionReceipt by embedding a variant from outside the package.
type foreignReceipt struct{ model.DeliveredReceipt }

// foreignSlot satisfies model.Slot the same way.
type foreignSlot struct{ model.Snapshot }

type foreignState struct{ request.DeliveredState }

func invalid(t *testing.T, name string, err error) {
	t.Helper()
	var bad *model.InvalidValue
	if !errors.As(err, &bad) {
		t.Errorf("%s: want InvalidValue, got %v", name, err)
	}
}

func noPanic(t *testing.T, name string, fn func() error) {
	t.Helper()
	defer func() {
		if p := recover(); p != nil {
			t.Errorf("%s panicked: %v", name, p)
		}
	}()
	invalid(t, name, fn())
}

func TestUnionsRefuseForeignAndNilMembers(t *testing.T) {
	op := request.Operation{Owner: "owner", RequestID: "request", Plan: domaintest.Plan()}
	injected := request.InjectedState{Op: op}
	delivered := domaintest.Receipt()
	var nilDelivered *model.DeliveredReceipt
	var nilSnapshot *model.Snapshot
	var nilState *request.DeliveredState
	var nilSampling *settle.SamplingState
	receipts := map[string]model.ActionReceipt{
		"nil": nil, "typed nil": nilDelivered, "pointer": &delivered, "foreign": foreignReceipt{delivered},
	}
	for name, r := range receipts {
		noPanic(t, "receipt "+name, func() error { return model.ValidateReceipt(r) })
		noPanic(t, "ReceiptArrived "+name, func() error {
			_, _, err := request.Transition(injected, request.ReceiptArrived{Receipt: r})
			return err
		})
		noPanic(t, "settle receipt "+name, func() error {
			s := domaintest.State()
			s.Receipt = r
			_, _, err := settle.Advance(s, settle.Sample{At: 150})
			return err
		})
	}
	snap := domaintest.Snapshot()
	slots := map[string]model.Slot{"nil": nil, "typed nil": nilSnapshot, "pointer": &snap, "foreign": foreignSlot{snap}}
	for name, s := range slots {
		noPanic(t, "lifecycle slot "+name, func() error {
			_, _, err := lifecycle.Transition(s, lifecycle.Stop{Session: snap.Session, AppEpoch: 2})
			return err
		})
		noPanic(t, "tap slot "+name, func() error {
			_, err := tap.Plan(domaintest.Args(), s, domaintest.Geometry(), model.ModeControl)
			return err
		})
	}
	deliveredState := request.DeliveredState{Op: op, Receipt: delivered}
	states := map[string]request.State{"nil": nil, "typed nil": nilState, "pointer": &deliveredState,
		"foreign": foreignState{deliveredState}}
	for name, s := range states {
		noPanic(t, "request state "+name, func() error { return request.ValidateState(s) })
		noPanic(t, "request transition "+name, func() error {
			_, _, err := request.Transition(s, request.LostReceipt{})
			return err
		})
		if request.CanReplace(injected, s) || request.CanReplace(s, deliveredState) {
			t.Errorf("CanReplace accepted %s", name)
		}
	}
	noPanic(t, "settle typed nil", func() error {
		_, _, err := settle.Advance(nilSampling, settle.Sample{At: 150})
		return err
	})
	noPanic(t, "settle nil event", func() error {
		_, _, err := settle.Advance(domaintest.State(), nil)
		return err
	})
	noPanic(t, "settle nil evidence", func() error {
		o := domaintest.Observed(150)
		o.Evidence = []model.Evidence{nil}
		return model.ValidateObservation(*o)
	})
	noPanic(t, "lifecycle nil event", func() error {
		_, _, err := lifecycle.Transition(snap, nil)
		return err
	})
	noPanic(t, "request nil event", func() error {
		_, _, err := request.Transition(injected, nil)
		return err
	})
	waiting := readiness.WaitingState{Identity: readiness.Identity{Session: snap.Session, AppEpoch: 2}}
	noPanic(t, "readiness nil event", func() error {
		_, _, err := readiness.Transition(waiting, nil)
		return err
	})
	noPanic(t, "readiness nil state", func() error {
		_, _, err := readiness.Transition(nil, readiness.Deadline{Identity: waiting.Identity})
		return err
	})
}

func TestReceiptsBelongToTheirOperation(t *testing.T) {
	op := request.Operation{Owner: "owner", RequestID: "request", Plan: domaintest.Plan()}
	foreign := domaintest.Receipt()
	foreign.RequestID = "other"
	invalid(t, "foreign delivered", request.ValidateState(request.DeliveredState{Op: op, Receipt: foreign}))
	invalid(t, "effectful rejection", request.ValidateState(request.RejectedState{Op: op,
		Error: model.Fail(model.CodeDeviceFailure, model.StageInject, model.EffectUnknown, "x")}))
}

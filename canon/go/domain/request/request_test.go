package request_test

import (
	"errors"
	"reflect"
	"testing"

	"frostline/domain/domaintest"
	"frostline/domain/machine"
	"frostline/domain/model"
	"frostline/domain/request"
)

// Ports test_request_matrix and test_request_loss_never_reopens_injection.

func op() request.Operation {
	return request.Operation{Owner: "owner", RequestID: "request", Plan: domaintest.Plan()}
}

func denied() model.CommandError {
	return model.Fail(model.CodeDeviceFailure, model.StageInject, model.EffectNone, "device refused")
}

func events() []request.Event {
	return []request.Event{
		request.Persist{}, request.BeginInjection{}, request.ReceiptArrived{Receipt: domaintest.Queued()},
		request.ReceiptArrived{Receipt: domaintest.Receipt()}, request.InjectionRejected{Error: denied()},
		request.LostReceipt{},
	}
}

func states() map[request.Phase]request.State {
	o := op()
	return map[request.Phase]request.State{
		request.Admitted:       request.AdmittedState{Op: o},
		request.IntentRecorded: request.IntentRecordedState{Op: o},
		request.Injected:       request.InjectedState{Op: o},
		request.Queued:         request.QueuedState{Op: o, Receipt: domaintest.Queued()},
		request.Delivered:      request.DeliveredState{Op: o, Receipt: domaintest.Receipt()},
		request.Rejected:       request.RejectedState{Op: o, Error: denied()},
		request.OutcomeUnknown: request.OutcomeUnknownState{Op: o},
	}
}

func TestRequestMatrix(t *testing.T) {
	if err := request.Table().Err(); err != nil {
		t.Fatal(err)
	}
	rows := map[[2]string]request.Phase{}
	for _, r := range request.Table().Rows() {
		rows[[2]string{r.From.String(), r.On.String()}] = r.To
	}
	all := states()
	if len(all) != len(request.Phases()) {
		t.Fatal("a phase has no fixture")
	}
	for phase, state := range all {
		for _, event := range events() {
			kind := request.KindOf(event)
			target, allowed := rows[[2]string{phase.String(), kind.String()}]
			after, effects, err := request.Transition(state, event)
			if !allowed {
				var illegal *machine.IllegalTransition
				if !errors.As(err, &illegal) {
					t.Errorf("%s on %s: want IllegalTransition, got %v", kind, phase, err)
				}
				continue
			}
			if err != nil || !reflect.DeepEqual(after, all[target]) {
				t.Fatalf("%s on %s: got %#v, %v", kind, phase, after, err)
			}
			var want []request.Effect
			switch after := after.(type) {
			case request.IntentRecordedState:
				want = []request.Effect{request.RecordIntent{State: after}}
			case request.InjectedState:
				want = []request.Effect{request.Inject{State: after}}
			case request.QueuedState, request.DeliveredState, request.RejectedState, request.OutcomeUnknownState:
				want = []request.Effect{request.RecordResult{State: after}}
			case request.AdmittedState:
				t.Fatal("cannot transition to admitted")
			}
			if !reflect.DeepEqual(effects, want) {
				t.Errorf("%s on %s: effects %#v", kind, phase, effects)
			}
		}
	}
}

// TestRequestLossNeverReopensInjection is half of the lost-reply property at the machine level: across random
// receipts (current, other generation, other epoch), refusals and losses, at most one Inject effect is ever emitted,
// a delivered receipt always belongs to the operation, and no event leaves a terminal or unknown outcome.
func TestRequestLossNeverReopensInjection(t *testing.T) {
	rng := domaintest.Rand(836)
	for range 128 {
		var state request.State = request.AdmittedState{Op: op()}
		injections := 0
		now := domaintest.Receipt().At
		for range 32 {
			now += model.MonotonicNS(rng.Int64N(5) + 1)
			valid := domaintest.Receipt()
			valid.At = now
			bad := valid
			bad.Session.Generation = 4
			epoch := valid
			epoch.AppEpoch = 3
			choices := append(events(), request.ReceiptArrived{Receipt: valid}, request.ReceiptArrived{Receipt: bad},
				request.ReceiptArrived{Receipt: epoch})
			after, effects, err := request.Transition(state, choices[rng.IntN(len(choices))])
			var illegal *machine.IllegalTransition
			if errors.As(err, &illegal) {
				continue
			}
			if err != nil {
				t.Fatal(err)
			}
			state = after
			if request.OperationOf(state) != op() {
				t.Fatal("operation changed")
			}
			if delivered, ok := state.(request.DeliveredState); ok {
				if delivered.Receipt.Session != domaintest.Session() || delivered.Receipt.AppEpoch != 2 {
					t.Fatalf("foreign receipt delivered: %+v", delivered.Receipt)
				}
			}
			for _, e := range effects {
				if _, inject := e.(request.Inject); inject {
					injections++
				}
			}
			if injections > 1 {
				t.Fatal("a second injection was emitted")
			}
			switch state.Phase() {
			case request.OutcomeUnknown, request.Delivered, request.Rejected:
				for _, replay := range events() {
					if _, _, err := request.Transition(state, replay); !errors.As(err, &illegal) {
						t.Fatalf("%s accepted %T", state.Phase(), replay)
					}
				}
			case request.Admitted, request.IntentRecorded, request.Injected, request.Queued:
			}
		}
	}
}

func TestReceiptsMustMatchTheOperation(t *testing.T) {
	injected := request.InjectedState{Op: op()}
	for name, mutate := range map[string]func(*model.Receipt){
		"generation": func(r *model.Receipt) { r.Session.Generation++ },
		"device":     func(r *model.Receipt) { r.Session.DeviceID = "d2" },
		"epoch":      func(r *model.Receipt) { r.AppEpoch++ },
		"request":    func(r *model.Receipt) { r.RequestID = "other" },
	} {
		receipt := domaintest.Receipt()
		mutate(&receipt.Receipt)
		var illegal *machine.IllegalTransition
		if _, _, err := request.Transition(injected, request.ReceiptArrived{Receipt: receipt}); !errors.As(err, &illegal) {
			t.Errorf("%s mismatch accepted: %v", name, err)
		}
	}
	queued := request.QueuedState{Op: op(), Receipt: domaintest.Queued()}
	early := domaintest.Receipt()
	early.At--
	var illegal *machine.IllegalTransition
	if _, _, err := request.Transition(queued, request.ReceiptArrived{Receipt: early}); !errors.As(err, &illegal) {
		t.Errorf("delivery before the queued receipt accepted: %v", err)
	}
	effect := model.Fail(model.CodeDeviceFailure, model.StageInject, model.EffectQueued, "partial")
	var invalid *model.InvalidValue
	if _, _, err := request.Transition(injected, request.InjectionRejected{Error: effect}); !errors.As(err, &invalid) {
		t.Errorf("a rejection with an effect was accepted: %v", err)
	}
}

func TestCanReplaceFollowsTheTable(t *testing.T) {
	all := states()
	if request.CanReplace(nil, all[request.Injected]) || !request.CanReplace(nil, all[request.IntentRecorded]) {
		t.Error("a new record must be an intent")
	}
	for from, a := range all {
		for to, b := range all {
			if got, want := request.CanReplace(a, b), request.Table().Allows(from, to); got != want {
				t.Errorf("%s -> %s: %v, want %v", from, to, got, want)
			}
		}
	}
	other := op()
	other.RequestID = "other"
	if request.CanReplace(all[request.IntentRecorded], request.InjectedState{Op: other}) {
		t.Error("an operation swap was accepted")
	}
}

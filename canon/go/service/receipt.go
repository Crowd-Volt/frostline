package service

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/request"
	"frostline/ports"
	"frostline/service/journal"
)

type receiptResult struct {
	ID         model.RequestID  `json:"id"`
	Device     model.DeviceID   `json:"device,omitempty"`
	Status     string           `json:"status"`
	Settlement string           `json:"settlement,omitempty"`
	Rejection  string           `json:"rejection,omitempty"`
	Generation model.Generation `json:"generation,omitempty"`
	Plan       model.PlanID     `json:"plan,omitempty"`
}

// ReceiptHandler serves the authenticated caller's journal lookup after argument decoding.
func ReceiptHandler(j *journal.Journal) Handler {
	return func(ctx context.Context, call *Call) Outcome {
		if call.Commit != nil && call.Commit() != nil {
			return Outcome{Code: exitFor(wire.CodeDenied), Err: &wire.Error{
				Code: wire.CodeDenied, Message: "receipt lookup authority changed", Effect: wire.EffectNone,
			}}
		}
		argv := call.Args.Argv()
		if len(argv) != 1 {
			return Outcome{Code: 2, Err: usage("receipt takes one request ID")}
		}
		id := model.RequestID(argv[0])
		owner := model.Owner(call.Principal.Account)
		state, found, err := j.LookupID(ctx, owner, id, model.DeviceID(call.Device))
		var invalid *model.InvalidValue
		switch {
		case errors.As(err, &invalid):
			return Outcome{Code: 2, Err: usage("invalid receipt ID")}
		case errors.Is(err, ports.ErrReceiptAmbiguous):
			return Outcome{Code: 2, Err: usage("receipt ID is ambiguous. Specify --device")}
		case errors.Is(err, ports.ErrReceiptEvicted):
			return encodeReceipt(call, &receiptResult{ID: id, Status: "evicted"})
		case err != nil:
			return Outcome{Code: exitFor(wire.CodeDeviceFailure), Err: &wire.Error{
				Code: wire.CodeDeviceFailure, Message: "receipt journal is unavailable", Effect: wire.EffectNone,
			}}
		case !found:
			return encodeReceipt(call, &receiptResult{ID: id, Status: "not_found"})
		}
		op := request.OperationOf(state)
		result := receiptResult{
			ID: id, Device: op.Plan.Session.DeviceID, Generation: op.Plan.Session.Generation,
			Status: state.Phase().String(),
		}
		switch state := state.(type) {
		case request.QueuedState:
			result.Plan = state.Receipt.InjectorPlan
		case request.DeliveredState:
			result.Plan = state.Receipt.InjectorPlan
			if state.Settlement != 0 {
				result.Settlement = state.Settlement.String()
			}
		case request.RejectedState:
			result.Rejection = state.Error.Code.String()
		case request.IntentRecordedState, request.InjectedState:
			result.Status = "pending"
		case request.AdmittedState, request.OutcomeUnknownState:
		}
		return encodeReceipt(call, &result)
	}
}

func encodeReceipt(call *Call, result *receiptResult) Outcome {
	raw, err := json.Marshal(result)
	if err != nil {
		return Outcome{Code: exitFor(wire.CodeDeviceFailure), Err: &wire.Error{
			Code: wire.CodeDeviceFailure, Message: "could not encode receipt", Effect: wire.EffectNone,
		}}
	}
	if call.Reply == wire.ReplyText {
		if call.Output == wire.OutputJSON {
			_, _ = fmt.Fprintln(call.Stdout, string(raw))
		} else {
			_, _ = fmt.Fprintf(call.Stdout, "%s %s\n", result.ID, result.Status)
		}
	}
	return Outcome{Result: raw}
}

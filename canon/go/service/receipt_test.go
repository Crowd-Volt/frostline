package service

import (
	"encoding/json"
	"testing"

	"frostline/api/local"
	"frostline/domain/domaintest"
	"frostline/domain/model"
	"frostline/domain/request"
	"frostline/domain/settle"
	"frostline/ports/fake"
	"frostline/service/journal"
)

func TestReceiptHandlerScopesLookupToAuthenticatedCaller(t *testing.T) {
	ctx := t.Context()
	store := fake.NewStore(0)
	snap := domaintest.Snapshot()
	if ok, err := store.CompareAndSwap(ctx, nil, &snap); !ok || err != nil {
		t.Fatalf("seed snapshot: %v, %v", ok, err)
	}
	id := model.RequestID("request")
	op := request.Operation{Owner: "owner", RequestID: id, Plan: domaintest.Plan()}
	intent := request.IntentRecordedState{Op: op}
	delivered := request.DeliveredState{Op: op, Receipt: domaintest.Receipt(), Settlement: settle.Settled}
	for _, swap := range [][2]request.State{{nil, intent}, {intent, delivered}} {
		if ok, err := store.CompareAndSwapOperation(ctx, swap[0], swap[1]); !ok || err != nil {
			t.Fatalf("seed operation: %v, %v", ok, err)
		}
	}

	handler := ReceiptHandler(journal.New(store, fake.NewClock(100)))
	args := schemaArgs{argv: []string{string(id)}}
	for _, tc := range []struct {
		account string
		want    receiptResult
	}{
		{"owner", receiptResult{ID: id, Device: snap.Session.DeviceID, Generation: snap.Session.Generation,
			Plan: delivered.Receipt.InjectorPlan, Status: "delivered", Settlement: "settled"}},
		{"other-owner", receiptResult{ID: id, Status: "not_found"}},
	} {
		got := handler(ctx, &Call{Args: args, Principal: local.Principal{Account: tc.account}})
		var result receiptResult
		if err := json.Unmarshal(got.Result, &result); err != nil || got.Err != nil || result != tc.want {
			t.Errorf("%s: got %+v, %v, want %+v", tc.account, result, err, tc.want)
		}
	}
}

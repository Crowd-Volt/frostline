package fake

import (
	"context"
	"errors"
	"reflect"
	"testing"

	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/domain/request"
	"frostline/ports"
)

// StoreOptions are the bounds a contract store is opened with.
type StoreOptions struct {
	// Capacity is the live records per device generation; 0 means the store's default.
	Capacity int
	// Tombstones is the evicted ids per device generation; 0 means the store's default.
	Tombstones int
}

// StateStoreContract checks that a StateStore enforces the shared compare-and-swap policy, the generation fence,
// capacity with tombstoned eviction, pending and prune semantics, and cancellation. open returns an empty store. The
// in-memory Store and the SQLite adapter both run it, so they cannot drift apart.
func StateStoreContract(t *testing.T, open func(t *testing.T, opts StoreOptions) ports.StateStore) {
	t.Helper()
	t.Run("snapshot CAS", func(t *testing.T) { snapshotCAS(t, open(t, StoreOptions{})) })
	t.Run("operation CAS", func(t *testing.T) { operationCAS(t, open(t, StoreOptions{})) })
	t.Run("operation CAS refuses what Transition refuses", func(t *testing.T) {
		foreignReceipts(t, open(t, StoreOptions{}))
	})
	t.Run("generation fence", func(t *testing.T) { generationFence(t, open(t, StoreOptions{})) })
	t.Run("prune keeps the live generation", func(t *testing.T) { pruneKeepsLive(t, open(t, StoreOptions{})) })
	t.Run("reset fences and prunes", func(t *testing.T) { resetFencesAndPrunes(t, open(t, StoreOptions{})) })
	t.Run("eviction leaves a tombstone", func(t *testing.T) {
		eviction(t, open(t, StoreOptions{Capacity: 2, Tombstones: 1}))
	})
	t.Run("full of pending records", func(t *testing.T) { fullOfPending(t, open(t, StoreOptions{Capacity: 1})) })
	t.Run("cancelled context", func(t *testing.T) { cancelled(t, open(t, StoreOptions{})) })
}

func contractSnapshot() model.Snapshot {
	return model.Snapshot{Revision: 1, Session: model.SessionKey{DeviceID: "d1", Generation: 3}, Owner: "owner",
		Phase: model.PhaseReady, AppEpoch: 2, TimeScale: 8}
}

func contractOperation(id model.RequestID, session model.SessionKey) request.Operation {
	return request.Operation{Owner: "owner", RequestID: id, Plan: model.InputPlan{
		Session: session, AppEpoch: 2, Point: model.Point{X: 302, Y: 200, Space: model.SpaceDisplay}, Hold: 80,
		Route: model.RouteControl, Wait: model.WaitSettle, Expectation: model.Expect(model.ExpectVisible),
	}}
}

func contractReceipt(op *request.Operation, at model.MonotonicNS) model.Receipt {
	return model.Receipt{Session: op.Plan.Session, AppEpoch: op.Plan.AppEpoch, RequestID: op.RequestID, At: at,
		InjectorPlan: 9}
}

func swap(t *testing.T, store ports.StateStore, expected *model.Snapshot, replacement model.Snapshot) bool {
	t.Helper()
	ok, err := store.CompareAndSwap(t.Context(), expected, &replacement)
	if err != nil {
		t.Fatal(err)
	}
	return ok
}

func swapOp(t *testing.T, store ports.StateStore, expected, replacement request.State) bool {
	t.Helper()
	ok, err := store.CompareAndSwapOperation(t.Context(), expected, replacement)
	if err != nil {
		t.Fatal(err)
	}
	return ok
}

func step(t *testing.T, state request.State, event request.Event) request.State {
	t.Helper()
	after, _, err := request.Transition(state, event)
	if err != nil {
		t.Fatal(err)
	}
	return after
}

// live publishes the contract snapshot (generation 3, epoch 2, Ready) and returns it.
func live(t *testing.T, store ports.StateStore) model.Snapshot {
	t.Helper()
	snap := contractSnapshot()
	if !swap(t, store, nil, snap) {
		t.Fatal("seed snapshot refused")
	}
	return snap
}

// deliver records op through to Delivered and returns each stored state.
func deliver(t *testing.T, store ports.StateStore, op *request.Operation) request.State {
	t.Helper()
	intent := step(t, request.AdmittedState{Op: *op}, request.Persist{})
	injected := step(t, intent, request.BeginInjection{})
	done := step(t, injected, request.ReceiptArrived{
		Receipt: model.DeliveredReceipt{Receipt: contractReceipt(op, 100)}})
	for _, pair := range [][2]request.State{{nil, intent}, {intent, injected}, {injected, done}} {
		if !swapOp(t, store, pair[0], pair[1]) {
			t.Fatalf("record %s", pair[1].Phase())
		}
	}
	return done
}

func lookup(t *testing.T, store ports.StateStore, op *request.Operation) (request.State, bool, error) {
	t.Helper()
	return store.Operation(t.Context(), ports.KeyOf(op))
}

// snapshotCAS ports the snapshot half of PortTest.test_snapshot_and_operation_cas.
func snapshotCAS(t *testing.T, store ports.StateStore) {
	ctx := t.Context()
	snap := contractSnapshot()
	if !swap(t, store, nil, snap) || swap(t, store, &snap, snap) {
		t.Fatal("first record or same revision")
	}
	for _, key := range []model.SessionKey{{DeviceID: "d2", Generation: 3}, {DeviceID: "d1", Generation: 2},
		{DeviceID: "d1", Generation: 4}} {
		bad := snap
		bad.Revision, bad.Session = 2, key
		if swap(t, store, &snap, bad) {
			t.Fatalf("swap to %+v accepted", key)
		}
	}
	ended := snap
	ended.Revision, ended.Phase = 2, model.PhaseEnded
	if !swap(t, store, &snap, ended) {
		t.Fatal("end refused")
	}
	revived := snap
	revived.Revision = 3
	if swap(t, store, &ended, revived) {
		t.Fatal("ended generation revived")
	}
	vacant, err := lifecycle.VacantAfter(&ended)
	if err != nil {
		t.Fatal(err)
	}
	claimed, _, err := lifecycle.Transition(vacant, lifecycle.Claim{Owner: "next", TimeScale: 1})
	if err != nil || !swap(t, store, &ended, claimed) {
		t.Fatalf("claim after end refused: %v", err)
	}
	if loaded, ok, err := store.Load(ctx, "d1"); err != nil || !ok || loaded != claimed {
		t.Fatalf("load %+v %v %v", loaded, ok, err)
	}
	if _, ok, err := store.Load(ctx, "d9"); err != nil || ok {
		t.Fatalf("missing device loaded: %v %v", ok, err)
	}
}

// operationCAS ports the operation half of PortTest.test_snapshot_and_operation_cas.
func operationCAS(t *testing.T, store ports.StateStore) {
	snap := live(t, store)
	op := contractOperation("request", snap.Session)
	intent := step(t, request.AdmittedState{Op: op}, request.Persist{})
	if !swapOp(t, store, nil, intent) || swapOp(t, store, nil, intent) {
		t.Fatal("intent CAS")
	}
	if swapOp(t, store, nil, request.InjectedState{Op: contractOperation("skip", snap.Session)}) {
		t.Fatal("a new record that is not an intent was accepted")
	}
	injected := step(t, intent, request.BeginInjection{})
	if !swapOp(t, store, intent, injected) {
		t.Fatal("injected refused")
	}
	result := step(t, injected, request.ReceiptArrived{Receipt: model.DeliveredReceipt{Receipt: contractReceipt(&op, 100)}})
	if !swapOp(t, store, injected, result) {
		t.Fatal("result refused")
	}
	if got, found, err := lookup(t, store, &op); err != nil || !found || !reflect.DeepEqual(got, result) {
		t.Fatalf("operation %#v %v %v", got, found, err)
	}
	if swapOp(t, store, result, injected) {
		t.Fatal("a delivered record went back to injected")
	}
	other := contractOperation("other", snap.Session)
	if _, found, err := lookup(t, store, &other); err != nil || found {
		t.Fatalf("unknown request found: %v %v", found, err)
	}
	rejected := contractOperation("rejected", snap.Session)
	refusal := model.Fail(model.CodeStaleSession, model.StagePlan, model.EffectNone, "session is stale")
	rIntent := step(t, request.AdmittedState{Op: rejected}, request.Persist{})
	rDone := step(t, rIntent, request.InjectionRejected{Error: refusal})
	if !swapOp(t, store, nil, rIntent) || !swapOp(t, store, rIntent, rDone) {
		t.Fatal("rejection refused")
	}
	if got, _, err := lookup(t, store, &rejected); err != nil || !reflect.DeepEqual(got, rDone) {
		t.Fatalf("rejection round trip %#v %v", got, err)
	}
}

// foreignReceipts is review finding 5: CAS must refuse every record Transition would refuse.
func foreignReceipts(t *testing.T, store ports.StateStore) {
	snap := live(t, store)
	op := contractOperation("request", snap.Session)
	intent := step(t, request.AdmittedState{Op: op}, request.Persist{})
	injected := step(t, intent, request.BeginInjection{})
	if !swapOp(t, store, nil, intent) || !swapOp(t, store, intent, injected) {
		t.Fatal("setup")
	}
	foreign := contractReceipt(&op, 100)
	foreign.RequestID = "someone-else"
	epoch := contractReceipt(&op, 100)
	epoch.AppEpoch++
	for name, bad := range map[string]request.State{
		"foreign request": request.DeliveredState{Op: op, Receipt: model.DeliveredReceipt{Receipt: foreign}},
		"other epoch":     request.DeliveredState{Op: op, Receipt: model.DeliveredReceipt{Receipt: epoch}},
		"rejection with an effect": request.RejectedState{Op: op,
			Error: model.Fail(model.CodeDeviceFailure, model.StageInject, model.EffectQueued, "partial")},
	} {
		if ok, err := store.CompareAndSwapOperation(t.Context(), injected, bad); ok || err != nil {
			t.Errorf("%s: stored=%v err=%v", name, ok, err)
		}
	}
	queued := step(t, injected, request.ReceiptArrived{Receipt: model.QueuedReceipt{Receipt: contractReceipt(&op, 100)}})
	if !swapOp(t, store, injected, queued) {
		t.Fatal("queued refused")
	}
	early := request.DeliveredState{Op: op, Receipt: model.DeliveredReceipt{Receipt: contractReceipt(&op, 99)}}
	if swapOp(t, store, queued, early) {
		t.Error("a delivery before its queued receipt was stored")
	}
	if got, _, err := lookup(t, store, &op); err != nil || !reflect.DeepEqual(got, queued) {
		t.Fatalf("record changed: %#v %v", got, err)
	}
}

// generationFence is review finding 2: no intent and no Injected record for a generation that is not live and Ready.
func generationFence(t *testing.T, store ports.StateStore) {
	ctx := t.Context()
	nowhere := contractOperation("nowhere", model.SessionKey{DeviceID: "d1", Generation: 3})
	if _, err := store.CompareAndSwapOperation(ctx, nil,
		request.IntentRecordedState{Op: nowhere}); !errors.Is(err, ports.ErrStaleGeneration) {
		t.Fatalf("intent with no snapshot: %v", err)
	}
	snap := live(t, store)
	op := contractOperation("request", snap.Session)
	for name, mutate := range map[string]func(*request.Operation){
		"older generation": func(o *request.Operation) { o.Plan.Session.Generation-- },
		"newer generation": func(o *request.Operation) { o.Plan.Session.Generation++ },
		"other epoch":      func(o *request.Operation) { o.Plan.AppEpoch++ },
	} {
		bad := op
		mutate(&bad)
		if _, err := store.CompareAndSwapOperation(ctx, nil,
			request.IntentRecordedState{Op: bad}); !errors.Is(err, ports.ErrStaleGeneration) {
			t.Errorf("%s: %v", name, err)
		}
	}
	intent := request.IntentRecordedState{Op: op}
	if !swapOp(t, store, nil, intent) {
		t.Fatal("live intent refused")
	}
	// A reset publishes the next generation between the intent and the Injected record.
	reset, _, err := lifecycle.Transition(snap, lifecycle.Reset{Session: snap.Session, AppEpoch: snap.AppEpoch})
	if err != nil || !swap(t, store, &snap, reset) {
		t.Fatalf("reset refused: %v", err)
	}
	if _, err := store.CompareAndSwapOperation(ctx, intent,
		request.InjectedState{Op: op}); !errors.Is(err, ports.ErrStaleGeneration) {
		t.Fatalf("Injected after a reset: %v", err)
	}
	// Refusing the unsent intent is still allowed: it is not a send.
	rejected := request.RejectedState{Op: op, Error: model.Fail(model.CodeStaleSession, model.StagePlan,
		model.EffectNone, "session is stale")}
	if !swapOp(t, store, intent, rejected) {
		t.Fatal("refusing an unsent intent after a reset failed")
	}
}

// pruneKeepsLive is the reviewer's reproduction of finding 1: pruning while generation N is live must keep N's
// receipts, so a retry finds its receipt instead of a free slot.
func pruneKeepsLive(t *testing.T, store ports.StateStore) {
	ctx := t.Context()
	snap := live(t, store)
	op := contractOperation("request", snap.Session)
	done := deliver(t, store, &op)
	if n, err := store.PruneOperations(ctx, snap.Session.DeviceID); err != nil || n != 0 {
		t.Fatalf("pruned %d records of the live generation: %v", n, err)
	}
	if _, err := store.PruneOperations(ctx, "d9"); err != nil {
		t.Fatalf("prune of an unknown device: %v", err)
	}
	if got, found, err := lookup(t, store, &op); err != nil || !found || !reflect.DeepEqual(got, done) {
		t.Fatalf("live receipt lost: %#v %v %v", got, found, err)
	}
	if swapOp(t, store, nil, request.IntentRecordedState{Op: op}) {
		t.Fatal("a retry of a delivered request was admitted again")
	}
}

// resetFencesAndPrunes: after a reset to N+1, N's settled records and tombstones go, N's pending records stay for
// reconciliation, and N can never record a new intent.
func resetFencesAndPrunes(t *testing.T, store ports.StateStore) {
	ctx := t.Context()
	snap := live(t, store)
	settled := contractOperation("settled", snap.Session)
	deliver(t, store, &settled)
	pending := contractOperation("pending", snap.Session)
	pIntent := step(t, request.AdmittedState{Op: pending}, request.Persist{})
	pInjected := step(t, pIntent, request.BeginInjection{})
	if !swapOp(t, store, nil, pIntent) || !swapOp(t, store, pIntent, pInjected) {
		t.Fatal("setup")
	}
	reset, _, resetErr := lifecycle.Transition(snap, lifecycle.Reset{Session: snap.Session, AppEpoch: snap.AppEpoch})
	if resetErr != nil || !swap(t, store, &snap, reset) {
		t.Fatalf("reset: %v", resetErr)
	}
	if n, err := store.PruneOperations(ctx, snap.Session.DeviceID); err != nil || n != 1 {
		t.Fatalf("pruned %d: %v", n, err)
	}
	if _, found, err := lookup(t, store, &settled); err != nil || found {
		t.Fatalf("settled record of the fenced generation survived: %v %v", found, err)
	}
	if _, found, err := lookup(t, store, &pending); err != nil || !found {
		t.Fatalf("pending record pruned: %v %v", found, err)
	}
	list, listErr := store.PendingOperations(ctx)
	if listErr != nil || len(list) != 1 {
		t.Fatalf("pending %#v %v", list, listErr)
	}
	if _, err := store.CompareAndSwapOperation(ctx, nil,
		request.IntentRecordedState{Op: settled}); !errors.Is(err, ports.ErrStaleGeneration) {
		t.Fatalf("a pruned request of the fenced generation was admitted: %v", err)
	}
}

// eviction is review finding 7: a full generation evicts its oldest settled record into a tombstone, which can never
// be admitted again, and refuses with ErrJournalFull only when nothing is settled or the tombstones are full.
func eviction(t *testing.T, store ports.StateStore) {
	ctx := t.Context()
	snap := live(t, store)
	first := contractOperation("first", snap.Session)
	second := contractOperation("second", snap.Session)
	deliver(t, store, &first)
	deliver(t, store, &second)
	third := contractOperation("third", snap.Session)
	thirdIntent := request.IntentRecordedState{Op: third}
	if !swapOp(t, store, nil, thirdIntent) {
		t.Fatal("a full generation with settled records refused a new intent")
	}
	if _, _, err := lookup(t, store, &first); !errors.Is(err, ports.ErrReceiptEvicted) {
		t.Fatalf("oldest settled record not tombstoned: %v", err)
	}
	if ok, err := store.CompareAndSwapOperation(ctx, nil, request.IntentRecordedState{Op: first}); ok || err != nil {
		t.Fatalf("an evicted request id was admitted again: %v %v", ok, err)
	}
	if got, found, err := lookup(t, store, &second); err != nil || !found || got == nil || got.Phase() != request.Delivered {
		t.Fatalf("second record: %v %v", found, err)
	}
	// One tombstone is the bound: the next eviction would exceed it.
	fourth := contractOperation("fourth", snap.Session)
	if _, err := store.CompareAndSwapOperation(ctx, nil,
		request.IntentRecordedState{Op: fourth}); !errors.Is(err, ports.ErrJournalFull) {
		t.Fatalf("past the tombstone bound: %v", err)
	}
	if !swapOp(t, store, thirdIntent, step(t, thirdIntent, request.BeginInjection{})) {
		t.Fatal("a full journal blocked progress on an existing record")
	}
}

// fullOfPending: with nothing settled to evict, a full generation refuses new intents rather than forgetting one.
func fullOfPending(t *testing.T, store ports.StateStore) {
	snap := live(t, store)
	first := contractOperation("first", snap.Session)
	if !swapOp(t, store, nil, request.IntentRecordedState{Op: first}) {
		t.Fatal("first intent refused")
	}
	second := contractOperation("second", snap.Session)
	if _, err := store.CompareAndSwapOperation(t.Context(), nil,
		request.IntentRecordedState{Op: second}); !errors.Is(err, ports.ErrJournalFull) {
		t.Fatalf("want ErrJournalFull, got %v", err)
	}
}

func cancelled(t *testing.T, store ports.StateStore) {
	snap := live(t, store)
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	op := contractOperation("request", snap.Session)
	if ok, err := store.CompareAndSwapOperation(ctx, nil, request.IntentRecordedState{Op: op}); ok || err == nil {
		t.Fatalf("a cancelled write succeeded: %v %v", ok, err)
	}
	if _, found, err := lookup(t, store, &op); err != nil || found {
		t.Fatalf("a cancelled write left a record: %v %v", found, err)
	}
}

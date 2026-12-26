package journal_test

import (
	"context"
	"errors"
	"fmt"
	"reflect"
	"strings"
	"sync"
	"testing"

	"frostline/domain/domaintest"
	"frostline/domain/model"
	"frostline/domain/request"
	"frostline/domain/settle"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service/journal"
	servicetap "frostline/service/tap"
)

// Ports DispatchTest from #1383's test_core_v2_dispatch.py (head 4adf0ac6) through the reference dispatcher in
// dispatch_test.go, plus reconciliation and the lost-reply property.

func key() ports.OperationKey {
	return ports.OperationKey{Owner: "owner", Session: domaintest.Session(), RequestID: "request"}
}

func command() *tapRequest {
	args := domaintest.Args()
	args.Wait = model.WaitImmediate
	return &tapRequest{RequestID: "request", Target: domaintest.Session(), Args: args, Budget: domaintest.Budget()}
}

func newContext(t *testing.T, store ports.StateStore, device ports.Device, clock ports.Clock,
	mode model.DeviceMode) *tapContext {
	t.Helper()
	seed(t, store)
	return &tapContext{
		Owner: "owner", DeviceID: domaintest.Session().DeviceID, Geometry: domaintest.Geometry(), Mode: mode,
		Windows: domaintest.Windows(), Device: device, Store: store, Clock: clock, Journal: journal.New(store, clock),
		Mutation: &sync.Mutex{}, Render: ports.RenderOnDemand,
	}
}

// seed publishes the live snapshot (generation 3, epoch 2, Ready) unless the store already has one.
func seed(t *testing.T, store ports.StateStore) {
	t.Helper()
	if _, ok, err := store.Load(t.Context(), domaintest.Session().DeviceID); err != nil || ok {
		return
	}
	snap := domaintest.Snapshot()
	if ok, err := store.CompareAndSwap(t.Context(), nil, &snap); err != nil || !ok {
		t.Fatalf("seed snapshot: %v", err)
	}
}

func operation(t *testing.T, store ports.StateStore) request.State {
	t.Helper()
	state, found, err := store.Operation(t.Context(), key())
	if err != nil || !found || state == nil {
		t.Fatalf("operation %v %v", found, err)
	}
	return state
}

func commandError(t *testing.T, err error) model.CommandError {
	t.Helper()
	var refused model.CommandError
	if !errors.As(err, &refused) {
		t.Fatalf("want CommandError, got %v", err)
	}
	return refused
}

var errLostReply = errors.New("reply lost after the device received the action")

// lostReplyDevice records the operation state at injection, delivers, then loses the reply.
type lostReplyDevice struct {
	*fake.Device
	store       ports.StateStore
	atInjection request.State
}

func (d *lostReplyDevice) Inject(ctx context.Context, plan *model.InputPlan, id model.RequestID,
	b model.Budget) (model.ActionReceipt, error) {
	d.atInjection, _, _ = d.store.Operation(ctx, key())
	if _, err := d.Device.Inject(ctx, plan, id, b); err != nil {
		return nil, err
	}
	return nil, errLostReply
}

func TestLostDeviceReplyDoesNotReplayAnInjectedTap(t *testing.T) {
	clock := fake.NewClock(100)
	store := fake.NewStore(0)
	device := &lostReplyDevice{Device: fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: domaintest.Receipt()}}),
		store: store}
	c := newContext(t, store, device, clock, model.ModeControl)
	_, err := execute(t.Context(), c, command())
	first := commandError(t, err)
	if first.Code != model.CodeOutcomeUnknown || first.Effect != model.EffectUnknown {
		t.Fatalf("first reply %v", first)
	}
	if _, ok := device.atInjection.(request.IntentRecordedState); !ok {
		t.Fatalf("injection ran before the intent was durable: %#v", device.atInjection)
	}
	if _, ok := operation(t, store).(request.OutcomeUnknownState); !ok {
		t.Fatalf("record %#v", operation(t, store))
	}
	_, err = execute(t.Context(), c, command())
	if again := commandError(t, err); again != first {
		t.Fatalf("retry %v, first %v", again, first)
	}
	if n := len(device.Injections()); n != 1 || device.Duplicates() != 0 {
		t.Fatalf("%d injections, %d duplicates", n, device.Duplicates())
	}
}

type failedReceiptStore struct{ *fake.Store }

func (s failedReceiptStore) CompareAndSwapOperation(ctx context.Context, expected, replacement request.State) (bool,
	error) {
	if _, delivered := replacement.(request.DeliveredState); delivered {
		return false, ports.ErrJournalUnavailable
	}
	return s.Store.CompareAndSwapOperation(ctx, expected, replacement)
}

// notTakenDevice is a device that says why nothing took the input: its word is no proof, so the record stays unknown.
type notTakenDevice struct{ *fake.Device }

func notTaken() model.CommandError {
	return model.Fail(model.CodeOutcomeUnknown, model.StageInject, model.EffectUnknown, "nothing took the input: why")
}

func (d *notTakenDevice) Inject(ctx context.Context, plan *model.InputPlan, id model.RequestID, budget model.Budget) (model.ActionReceipt, error) {
	if _, err := d.Device.Inject(ctx, plan, id, budget); err != nil {
		return nil, err
	}
	return nil, notTaken()
}

func TestTheDevicesReasonReachesTheCallerAndTheRecordStaysUnknown(t *testing.T) {
	clock := fake.NewClock(100)
	store := fake.NewStore(0)
	device := &notTakenDevice{fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: domaintest.Receipt()}})}
	c := newContext(t, store, device, clock, model.ModeControl)
	_, err := execute(t.Context(), c, command())
	if first := commandError(t, err); first != notTaken() {
		t.Fatalf("first reply %v", first)
	}
	if _, ok := operation(t, store).(request.OutcomeUnknownState); !ok {
		t.Fatalf("record %#v", operation(t, store))
	}
	_, err = execute(t.Context(), c, command())
	if again := commandError(t, err); again != journal.Unknown() {
		t.Fatalf("retry %v", again)
	}
	if n := len(device.Injections()); n != 1 {
		t.Fatalf("%d injections", n)
	}
}

func TestDurableReceiptWriteFailureDoesNotReplay(t *testing.T) {
	clock := fake.NewClock(100)
	store := failedReceiptStore{fake.NewStore(0)}
	device := fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: domaintest.Receipt()}})
	c := newContext(t, store, device, clock, model.ModeControl)
	_, err := execute(t.Context(), c, command())
	first := commandError(t, err)
	if first.Code != model.CodeOutcomeUnknown {
		t.Fatalf("reply %v", first)
	}
	if _, ok := operation(t, store).(request.IntentRecordedState); !ok {
		t.Fatalf("record %#v", operation(t, store))
	}
	_, err = execute(t.Context(), c, command())
	if again := commandError(t, err); again != first || len(device.Injections()) != 1 {
		t.Fatalf("retry %v, %d injections", again, len(device.Injections()))
	}
}

// damagedStore holds one record that does not decode, as the SQLite store answers for it.
type damagedStore struct{ *fake.Store }

func (s damagedStore) damaged() error {
	return fmt.Errorf("%w: %w", ports.ErrJournalUnavailable, &ports.DamagedRecord{Key: key(), Err: errors.New("payload: not json")})
}

func (s damagedStore) CompareAndSwapOperation(ctx context.Context, expected, replacement request.State) (bool, error) {
	if op := request.OperationOf(replacement); ports.KeyOf(&op) == key() {
		return false, s.damaged()
	}
	return s.Store.CompareAndSwapOperation(ctx, expected, replacement)
}

func (s damagedStore) FindOperation(context.Context, model.Owner, model.RequestID, model.DeviceID) (request.State, bool, error) {
	return nil, false, s.damaged()
}

// repeatedStore has the record already, and it is damaged by the time it is read for the answer.
type repeatedStore struct{ damagedStore }

func (repeatedStore) CompareAndSwapOperation(context.Context, request.State, request.State) (bool, error) {
	return false, nil
}

func (s repeatedStore) Operation(context.Context, ports.OperationKey) (request.State, bool, error) {
	return nil, false, s.damaged()
}

// The caller whose record is damaged is told which record it is and what to do. Nothing is sent, and other requests go on.
func TestADamagedRecordIsNamedToItsCaller(t *testing.T) {
	clock := fake.NewClock(100)
	store := damagedStore{fake.NewStore(0)}
	receipt := domaintest.Receipt()
	receipt.RequestID = "other"
	device := fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: receipt}})
	c := newContext(t, store, device, clock, model.ModeControl)
	want := model.Fail(model.CodeOutcomeUnknown, model.StagePlan, model.EffectUnknown,
		"the record of request request (device d1, launch 3) is damaged: whether it was sent before is unknown, and nothing was sent now; "+
			"look at the screen, then run the command again")
	_, err := execute(t.Context(), c, command())
	if got := commandError(t, err); got != want {
		t.Errorf("sending: %v", got)
	}
	_, _, err = c.Journal.LookupID(t.Context(), "owner", "request", "d1")
	if got := commandError(t, err); got != want {
		t.Errorf("looking it up: %v", got)
	}
	_, err = execute(t.Context(), newContext(t, repeatedStore{store}, device, clock, model.ModeControl), command())
	if got := commandError(t, err); got != want {
		t.Errorf("a repeat: %v", got)
	}
	if n := len(device.Injections()); n != 0 {
		t.Fatalf("%d injections", n)
	}
	other := command()
	other.RequestID = "other"
	if _, err := execute(t.Context(), c, other); err != nil {
		t.Fatalf("another request: %v", err)
	}
}

func TestDeliveredReceiptCanBeLookedUpWithoutNewInjection(t *testing.T) {
	clock := fake.NewClock(100)
	device := fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: domaintest.Receipt()}})
	c := newContext(t, fake.NewStore(0), device, clock, model.ModeControl)
	for range 2 {
		reply, err := execute(t.Context(), c, command())
		if err != nil || !reflect.DeepEqual(reply, servicetap.Result{Receipt: domaintest.Receipt()}) {
			t.Fatalf("reply %#v %v", reply, err)
		}
	}
	if n := len(device.Injections()); n != 1 {
		t.Fatalf("%d injections", n)
	}
	state, found, err := c.Journal.Lookup(t.Context(), key())
	if err != nil || !found || state == nil || state.Phase() != request.Delivered {
		t.Fatalf("lookup %#v %v %v", state, found, err)
	}
}

// lateClock wakes one nanosecond late for the final probe at 136.
type lateClock struct{ *fake.Clock }

func (c lateClock) WaitUntil(ctx context.Context, at model.MonotonicNS) error {
	if at == 136 {
		at++
	}
	return c.Clock.WaitUntil(ctx, at)
}

// stillDevice answers every probe with an unchanged presentation drawn now.
type stillDevice struct {
	*fake.Device
	clock        ports.Clock
	observations int
}

func (d *stillDevice) Observe(_ context.Context, _ ports.EvidenceRequest, _ model.Budget) (model.Observation, error) {
	now := d.clock.Now()
	d.observations++
	if now > 137 {
		return nil, errors.New("probe after the late wakeup")
	}
	return model.Presented{
		Sample:      model.SampleIdentity{Session: domaintest.Session(), AppEpoch: 2, Sequence: model.Sequence(d.observations), At: now},
		PresentedAt: now,
		Evidence:    []model.Evidence{domaintest.Still()},
	}, nil
}

func TestFinalProbeIsClassifiedAfterLateWakeup(t *testing.T) {
	clock := lateClock{fake.NewClock(100)}
	device := &stillDevice{Device: fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: domaintest.Receipt()}}),
		clock: clock}
	c := newContext(t, fake.NewStore(0), device, clock, model.ModeControl)
	cmd := command()
	cmd.Args, cmd.Budget = domaintest.Args(), model.Budget{Deadline: 136}
	reply, err := execute(t.Context(), c, cmd)
	if err != nil {
		t.Fatal(err)
	}
	if reply.Settlement != settle.Settled {
		t.Fatalf("settlement %#v", reply.Settlement)
	}
	if clock.Now() != 137 || device.observations != 4 {
		t.Fatalf("now %d, %d observations", clock.Now(), device.observations)
	}
}

// TestQueuedFrameStepNeverObservesOrReinjects is the dispatcher half of "a quiet frame never authorizes a resend".
func TestQueuedFrameStepNeverObservesOrReinjects(t *testing.T) {
	clock := fake.NewClock(100)
	queued := domaintest.Queued()
	device := fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: queued}})
	c := newContext(t, fake.NewStore(0), device, clock, model.ModeFrameStep)
	cmd := command()
	cmd.Args = domaintest.Args()
	for range 3 {
		reply, err := execute(t.Context(), c, cmd)
		if err != nil || !reflect.DeepEqual(reply, servicetap.Result{Receipt: queued}) {
			t.Fatalf("reply %#v %v", reply, err)
		}
	}
	if len(device.Observations()) != 0 || len(device.Injections()) != 1 {
		t.Fatalf("%d observations, %d injections", len(device.Observations()), len(device.Injections()))
	}
}

// generationSwapStore ends the session the moment the intent becomes durable.
type generationSwapStore struct{ *fake.Store }

func (s generationSwapStore) CompareAndSwapOperation(ctx context.Context, expected, replacement request.State) (bool,
	error) {
	recorded, err := s.Store.CompareAndSwapOperation(ctx, expected, replacement)
	if _, intent := replacement.(request.IntentRecordedState); recorded && intent {
		snap := domaintest.Snapshot()
		ended := snap
		ended.Revision, ended.Phase = 2, model.PhaseEnded
		if ok, swapErr := s.CompareAndSwap(ctx, &snap, &ended); !ok || swapErr != nil {
			return false, errors.New("could not end the session")
		}
	}
	return recorded, err
}

func TestSessionIsRevalidatedAfterDurableAdmission(t *testing.T) {
	clock := fake.NewClock(100)
	store := generationSwapStore{fake.NewStore(0)}
	device := fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: domaintest.Receipt()}})
	c := newContext(t, store, device, clock, model.ModeControl)
	_, err := execute(t.Context(), c, command())
	if refused := commandError(t, err); refused.Code != model.CodeStaleSession || refused.Effect != model.EffectNone {
		t.Fatalf("reply %v", refused)
	}
	if len(device.Injections()) != 0 {
		t.Fatal("injected into an ended session")
	}
	if _, ok := operation(t, store).(request.RejectedState); !ok {
		t.Fatalf("record %#v", operation(t, store))
	}
}

// TestInjectedIntentSurvivesStoreRestartWithoutReplaying ports the journal half of the Python test. The SQLite half
// (an Injected record survives close and reopen) is in adapters/sqlite.
func TestInjectedIntentSurvivesStoreRestartWithoutReplaying(t *testing.T) {
	clock := fake.NewClock(100)
	store := fake.NewStore(0)
	seed(t, store)
	plan := domaintest.Plan()
	plan.Wait = model.WaitImmediate
	op := request.Operation{Owner: "owner", RequestID: "request", Plan: plan}
	intent := request.IntentRecordedState{Op: op}
	injected := request.InjectedState{Op: op}
	for _, pair := range [][2]request.State{{nil, intent}, {intent, injected}} {
		if ok, err := store.CompareAndSwapOperation(t.Context(), pair[0], pair[1]); !ok || err != nil {
			t.Fatal("setup")
		}
	}
	device := fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: domaintest.Receipt()}})
	c := newContext(t, store, device, clock, model.ModeControl) // a fresh journal, as after a restart
	_, err := execute(t.Context(), c, command())
	if refused := commandError(t, err); refused.Code != model.CodeOutcomeUnknown {
		t.Fatalf("reply %v", refused)
	}
	if !reflect.DeepEqual(operation(t, store), request.State(injected)) || len(device.Injections()) != 0 {
		t.Fatalf("record %#v, %d injections", operation(t, store), len(device.Injections()))
	}
}

// TestJournalCapacityKeepsExistingDeduplicationReceipts ports the Python capacity test under the review's capacity
// rule: a full generation evicts its oldest settled receipt into a tombstone, so the session keeps making progress,
// and a retry of the evicted request id is answered without a second injection.
func TestJournalCapacityKeepsExistingDeduplicationReceipts(t *testing.T) {
	clock := fake.NewClock(100)
	other := command()
	other.RequestID = "other"
	otherReceipt := domaintest.Receipt()
	otherReceipt.RequestID = "other"
	device := fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: domaintest.Receipt()}, {Receipt: otherReceipt}})
	c := newContext(t, fake.NewStore(1), device, clock, model.ModeControl)
	if reply, err := execute(t.Context(), c, command()); err != nil || reply.Receipt != model.ActionReceipt(domaintest.Receipt()) {
		t.Fatalf("first %#v %v", reply, err)
	}
	if reply, err := execute(t.Context(), c, other); err != nil || reply.Receipt != model.ActionReceipt(otherReceipt) {
		t.Fatalf("a full journal blocked a live generation: %#v %v", reply, err)
	}
	_, err := execute(t.Context(), c, command())
	if refused := commandError(t, err); refused.Code != model.CodeOutcomeUnknown {
		t.Fatalf("evicted retry %v", refused)
	}
	if reply, err := execute(t.Context(), c, other); err != nil || reply.Receipt != model.ActionReceipt(otherReceipt) {
		t.Fatalf("lookup %#v %v", reply, err)
	}
	if n, dup := len(device.Injections()), device.Duplicates(); n != 2 || dup != 0 {
		t.Fatalf("%d injections, %d duplicates", n, dup)
	}
}

// TestFullJournalOfPendingRecordsIsBusy: with nothing settled to evict, a new request is refused with Busy.
func TestFullJournalOfPendingRecordsIsBusy(t *testing.T) {
	clock := fake.NewClock(100)
	store := fake.NewStore(1)
	seed(t, store)
	pending := request.Operation{Owner: "owner", RequestID: "pending", Plan: domaintest.Plan()}
	if ok, err := store.CompareAndSwapOperation(t.Context(), nil, request.IntentRecordedState{Op: pending}); !ok || err != nil {
		t.Fatal(err)
	}
	device := fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: domaintest.Receipt()}})
	c := newContext(t, store, device, clock, model.ModeControl)
	_, err := execute(t.Context(), c, command())
	if refused := commandError(t, err); refused.Code != model.CodeBusy || len(device.Injections()) != 0 ||
		!strings.Contains(refused.Error(), "relaunch the device: its input log is full; nothing was sent") {
		t.Fatalf("full of pending: %v", refused)
	}
}

func TestReusedRequestIDForAnotherTapIsRefused(t *testing.T) {
	clock := fake.NewClock(100)
	device := fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: domaintest.Receipt()}})
	c := newContext(t, fake.NewStore(0), device, clock, model.ModeControl)
	if _, err := execute(t.Context(), c, command()); err != nil {
		t.Fatal(err)
	}
	moved := command()
	moved.Args.Point.X++
	_, err := execute(t.Context(), c, moved)
	if refused := commandError(t, err); refused.Code != model.CodeUsage {
		t.Fatalf("reused id %v", refused)
	}
}

func TestReconcileSettlesPendingRecordsAfterRestart(t *testing.T) {
	ctx := t.Context()
	store := fake.NewStore(0)
	seed(t, store)
	receiver := model.ReceiverIdentity{Epoch: "0123456789abcdef0123456789abcdef", Generation: 3}
	unsent := request.Operation{Owner: "owner", RequestID: "unsent", Plan: domaintest.Plan(), Receiver: receiver}
	sent := request.Operation{Owner: "owner", RequestID: "sent", Plan: domaintest.Plan(), Receiver: receiver}
	recovered := request.Operation{Owner: "owner", RequestID: "recovered", Plan: domaintest.Plan(), Receiver: receiver}
	replaced := request.Operation{Owner: "owner", RequestID: "replaced", Plan: domaintest.Plan(),
		Receiver: model.ReceiverIdentity{Epoch: "ffffffffffffffffffffffffffffffff", Generation: 3}}
	done := request.Operation{Owner: "owner", RequestID: "done", Plan: domaintest.Plan()}
	receipt := domaintest.Receipt()
	receipt.RequestID = "done"
	recoveredReceipt := receipt
	recoveredReceipt.RequestID = recovered.RequestID
	setup := [][2]request.State{
		{nil, request.IntentRecordedState{Op: unsent}},
		{nil, request.IntentRecordedState{Op: sent}},
		{request.IntentRecordedState{Op: sent}, request.InjectedState{Op: sent}},
		{nil, request.IntentRecordedState{Op: recovered}},
		{nil, request.IntentRecordedState{Op: replaced}},
		{nil, request.IntentRecordedState{Op: done}},
		{request.IntentRecordedState{Op: done}, request.InjectedState{Op: done}},
		{request.InjectedState{Op: done}, request.DeliveredState{Op: done, Receipt: receipt}},
	}
	for _, pair := range setup {
		if ok, err := store.CompareAndSwapOperation(ctx, pair[0], pair[1]); !ok || err != nil {
			t.Fatalf("setup %#v", pair[1])
		}
	}
	j := journal.New(store, fake.NewClock(500))
	device := fake.NewDevice(fake.NewClock(100), nil, []fake.ReceiptStep{
		{Receipt: recoveredReceipt}, {Err: errLostReply},
	})
	device.SetReceiver(receiver)
	if _, err := device.Inject(ctx, &recovered.Plan, recovered.RequestID, domaintest.Budget()); err != nil {
		t.Fatal(err)
	}
	if _, err := device.Inject(ctx, &sent.Plan, sent.RequestID, domaintest.Budget()); err == nil {
		t.Fatal("expected a lost device receipt")
	}
	open := func(context.Context, model.Owner, ports.Scope) (ports.RequestLog, error) { return device, nil }
	got, err := j.Reconcile(ctx, open)
	if err != nil || got != (journal.Reconciled{Unsent: 1, Unknown: 3}) {
		t.Fatalf("reconciled %+v %v", got, err)
	}
	want := map[model.RequestID]request.State{
		"unsent":    request.RejectedState{Op: unsent, Error: journal.Restarted()},
		"sent":      request.OutcomeUnknownState{Op: sent},
		"recovered": request.OutcomeUnknownState{Op: recovered},
		"replaced":  request.OutcomeUnknownState{Op: replaced},
		"done":      request.DeliveredState{Op: done, Receipt: receipt},
	}
	for id, state := range want {
		k := key()
		k.RequestID = id
		if got, _, _ := j.Lookup(ctx, k); !reflect.DeepEqual(got, state) {
			t.Errorf("%s: %#v", id, got)
		}
	}
	if _, err := device.Inject(ctx, &unsent.Plan, unsent.RequestID, domaintest.Budget()); commandError(t, err).Code != model.CodeServiceRestarting {
		t.Fatalf("late injection after tombstone: %v", err)
	}
	if n := len(device.Injections()); n != 2 {
		t.Fatalf("recovery injected a tap: %d deliveries", n)
	}
	if again, err := j.Reconcile(ctx, open); err != nil || again != (journal.Reconciled{}) {
		t.Fatalf("second reconcile %+v %v", again, err)
	}
}

// faultyDevice injects through a fake device and then, by script, delivers, loses the reply, refuses with an unknown
// effect, or crashes the service (the journal context is cancelled and the store forgets nothing).
type faultyDevice struct {
	*fake.Device
	fault int
}

const (
	faultNone = iota
	faultLostReply
	faultUnknownEffect
	faultForeignReceipt
)

func (d *faultyDevice) Inject(ctx context.Context, plan *model.InputPlan, id model.RequestID,
	b model.Budget) (model.ActionReceipt, error) {
	receipt, err := d.Device.Inject(ctx, plan, id, b)
	if err != nil {
		return nil, err
	}
	switch d.fault {
	case faultLostReply:
		return nil, errLostReply
	case faultUnknownEffect:
		return nil, model.Fail(model.CodeDeviceFailure, model.StageInject, model.EffectUnknown, "socket reset")
	case faultForeignReceipt:
		r, _ := model.ReceiptOf(receipt)
		r.Session.Generation++
		return model.DeliveredReceipt{Receipt: r}, nil
	}
	return receipt, nil
}

// TestLostReplyGivesExactlyOneInjectionAndOutcomeUnknown is the lost-reply property: whatever goes wrong after the
// gesture leaves (a lost reply, an unknown-effect refusal, a receipt for another generation, a failed receipt write,
// a restart and reconcile), and however often the caller retries the same request id, the device sees exactly one
// injection and the request ends OutcomeUnknown. Never a resend.
func TestLostReplyGivesExactlyOneInjectionAndOutcomeUnknown(t *testing.T) {
	rng := domaintest.Rand(1383)
	for trial := range 256 {
		clock := fake.NewClock(100)
		inner := fake.NewStore(0)
		var store ports.StateStore = inner
		fault := []int{faultLostReply, faultUnknownEffect, faultForeignReceipt, faultNone}[rng.IntN(4)]
		if fault == faultNone {
			store = failedReceiptStore{inner} // the receipt itself is lost on the way to disk
		}
		device := &faultyDevice{Device: fake.NewDevice(clock, nil,
			[]fake.ReceiptStep{{Receipt: domaintest.Receipt()}}), fault: fault}
		c := newContext(t, store, device, clock, model.ModeControl)
		retries := 1 + rng.IntN(5)
		for attempt := range retries {
			if attempt > 0 && rng.IntN(3) == 0 {
				// The service restarts: a fresh journal reconciles before taking calls.
				c.Journal = journal.New(store, clock)
				if _, err := c.Journal.Reconcile(t.Context(), nil); err != nil {
					t.Fatal(err)
				}
			}
			_, err := execute(t.Context(), c, command())
			if refused := commandError(t, err); refused.Code != model.CodeOutcomeUnknown {
				t.Fatalf("trial %d fault %d attempt %d: %v", trial, fault, attempt, refused)
			}
		}
		if n := len(device.Injections()); n != 1 || device.Duplicates() != 0 {
			t.Fatalf("trial %d fault %d: %d injections, %d duplicates", trial, fault, n, device.Duplicates())
		}
		state := operation(t, inner)
		_, unknown := state.(request.OutcomeUnknownState)
		_, pending := state.(request.IntentRecordedState)
		if !unknown && (fault != faultNone || !pending) {
			t.Fatalf("trial %d fault %d: record %#v", trial, fault, state)
		}
		if pending {
			// The receipt write failed, so the intent remains pending until a restart reconciles it.
			if _, err := journal.New(inner, clock).Reconcile(t.Context(), nil); err != nil {
				t.Fatal(err)
			}
			if _, ok := operation(t, inner).(request.OutcomeUnknownState); !ok {
				t.Fatalf("trial %d: reconcile left %#v", trial, operation(t, inner))
			}
		}
	}
}

func TestBusyWhileAnotherMutationRuns(t *testing.T) {
	clock := fake.NewClock(100)
	device := fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: domaintest.Receipt()}})
	c := newContext(t, fake.NewStore(0), device, clock, model.ModeControl)
	c.Mutation.Lock()
	_, err := execute(t.Context(), c, command())
	c.Mutation.Unlock()
	if refused := commandError(t, err); refused.Code != model.CodeBusy || len(device.Injections()) != 0 {
		t.Fatalf("busy %v", refused)
	}
}

func TestDeadlineBeforeInjectionRecordsARejection(t *testing.T) {
	clock := fake.NewClock(100)
	device := fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: domaintest.Receipt()}})
	store := fake.NewStore(0)
	j := journal.New(store, clock)
	op := request.Operation{Owner: "owner", RequestID: "request", Plan: domaintest.Plan()}
	seed(t, store)
	_, err := j.Run(t.Context(), &journal.Mutation{Op: op, Budget: model.Budget{Deadline: 100},
		Recheck: func(context.Context) error { return nil },
		Inject: func(ctx context.Context) (model.ActionReceipt, error) {
			plan := op.Plan
			return device.Inject(ctx, &plan, op.RequestID, model.Budget{Deadline: 100})
		}})
	if refused := commandError(t, err); refused.Code != model.CodeDeadline || refused.Effect != model.EffectNone {
		t.Fatalf("deadline %v", refused)
	}
	if _, ok := operation(t, store).(request.RejectedState); !ok || len(device.Injections()) != 0 {
		t.Fatalf("record %#v", operation(t, store))
	}
}

type writeCountingStore struct {
	*fake.Store
	phases []request.Phase
}

func (s *writeCountingStore) CompareAndSwapOperation(ctx context.Context, expected, replacement request.State) (bool, error) {
	ok, err := s.Store.CompareAndSwapOperation(ctx, expected, replacement)
	if ok {
		s.phases = append(s.phases, replacement.Phase())
	}
	return ok, err
}

func TestTapPersistsIntentThenReceiptAndSettlement(t *testing.T) {
	clock := lateClock{fake.NewClock(100)}
	device := &stillDevice{Device: fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: domaintest.Receipt()}}),
		clock: clock}
	store := &writeCountingStore{Store: fake.NewStore(0)}
	c := newContext(t, store, device, clock, model.ModeControl)
	cmd := command()
	cmd.Args, cmd.Budget = domaintest.Args(), model.Budget{Deadline: 136}
	reply, err := execute(t.Context(), c, cmd)
	if err != nil || reply.Settlement != settle.Settled {
		t.Fatalf("settle = %v, %v", reply.Settlement, err)
	}
	if !reflect.DeepEqual(store.phases, []request.Phase{request.IntentRecorded, request.Delivered}) {
		t.Fatalf("committed phases: %v", store.phases)
	}
	retry, err := execute(t.Context(), c, cmd)
	if err != nil || retry.Settlement != reply.Settlement || len(device.Injections()) != 1 || device.observations != 4 {
		t.Fatalf("retry = %#v, %v; injections=%d observations=%d", retry, err, len(device.Injections()), device.observations)
	}
	state, found, err := c.Journal.LookupID(t.Context(), c.Owner, cmd.RequestID, "")
	delivered, ok := state.(request.DeliveredState)
	if err != nil || !found || !ok || delivered.Settlement != settle.Settled {
		t.Fatalf("receipt = %#v, %v, %v", state, found, err)
	}
	if _, found, err := c.Journal.LookupID(t.Context(), "different-owner", cmd.RequestID, ""); err != nil || found {
		t.Fatalf("other caller lookup = %v, %v", found, err)
	}
}

package service

import (
	"context"
	"errors"
	"sync/atomic"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/device"
	"frostline/domain/domaintest"
	"frostline/domain/model"
	"frostline/domain/request"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service/journal"
	servicetap "frostline/service/tap"
)

// The crash-recovery tests (ENGINE-DESIGN, "one event loop per device"): a tap runs on its device's actor through the real tap
// workflow and journal, and dies in the middle of its injection: the plan reached the device, its reply did not. Whatever dies
// (the device's loop, or the whole core), the request is sent once and its record ends OutcomeUnknown, and the same request id
// sent again is answered from the journal, never sent again.

// hangingDevice sends the plan, then never replies: it waits for the call to end.
type hangingDevice struct {
	*fake.Device
	sent chan struct{}
}

func (d *hangingDevice) Inject(ctx context.Context, plan *model.InputPlan, id model.RequestID, b model.Budget) (model.ActionReceipt, error) {
	if _, err := d.Device.Inject(ctx, plan, id, b); err != nil {
		return nil, err
	}
	close(d.sent)
	<-ctx.Done()
	return nil, ctx.Err() //nolint:wrapcheck // the call's own end
}

// stoppable is a store the core stops writing to when it "dies": what it wrote before is all the next core finds.
type stoppable struct {
	*fake.Store
	dead atomic.Bool
}

var errDead = errors.New("the core is dead")

func (s *stoppable) CompareAndSwapOperation(ctx context.Context, expected, replacement request.State) (bool, error) {
	if s.dead.Load() {
		return false, errDead
	}
	return s.Store.CompareAndSwapOperation(ctx, expected, replacement) //nolint:wrapcheck // the fake's own
}

type tapRig struct {
	store  ports.StateStore
	inner  *fake.Store
	clock  *fake.Clock
	device ports.Device
	sent   *fake.Device
}

func newTapRig(t *testing.T) *tapRig {
	t.Helper()
	clock, inner := fake.NewClock(100), fake.NewStore(0)
	snap := domaintest.Snapshot()
	if ok, err := inner.CompareAndSwap(t.Context(), nil, &snap); err != nil || !ok {
		t.Fatalf("seed: %v", err)
	}
	sent := fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: domaintest.Receipt()}})
	return &tapRig{store: inner, inner: inner, clock: clock, device: sent, sent: sent}
}

// tap runs one tap with request id "r1" through the journal over the rig's store.
func (r *tapRig) tap(ctx context.Context, j *journal.Journal) error {
	snap := domaintest.Snapshot()
	args := domaintest.Args()
	args.Wait = model.WaitImmediate
	_, err := servicetap.New(j, r.clock).Run(ctx, &servicetap.Call{Device: r.device, Owner: snap.Owner, RequestID: "r1", Snapshot: snap,
		Args: args, Budget: domaintest.Budget(), Geometry: domaintest.Geometry(), Windows: domaintest.Windows(), Mode: model.ModeControl,
		Render: ports.RenderOnDemand, Recheck: func(context.Context) error { return nil }})
	return err //nolint:wrapcheck // the workflow's own answer
}

func (r *tapRig) record(t *testing.T) request.State {
	t.Helper()
	state, found, err := r.inner.Operation(t.Context(), ports.OperationKey{Owner: domaintest.Snapshot().Owner, Session: domaintest.Session(),
		RequestID: "r1"})
	if err != nil || !found {
		t.Fatalf("no record: %v", err)
	}
	return state
}

func outcomeUnknown(t *testing.T, err error) {
	t.Helper()
	var refused model.CommandError
	if !errors.As(err, &refused) || refused.Code != model.CodeOutcomeUnknown {
		t.Fatalf("want OutcomeUnknown, got %v", err)
	}
}

func TestAMutationItsLoopCrashedUnderIsSentOnceAndEndsOutcomeUnknown(t *testing.T) {
	t.Parallel()
	d, _ := testDevices(t)
	rig := newTapRig(t)
	hang := &hangingDevice{Device: rig.sent, sent: make(chan struct{})}
	rig.device = hang
	j := journal.New(rig.store, rig.clock)
	ctx, cancel := context.WithCancelCause(t.Context())
	defer cancel(nil)
	place, err := d.admit(ctx, "d1", device.Call{ID: "tap", Sender: device.Sender{UID: 1000}, Class: Exclusive, Screen: true}, cancel)
	if err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	go func() { done <- rig.tap(ctx, j) }()
	<-hang.sent
	a := d.acquire("d1")
	a.inbox <- crash{}
	d.release(a)
	outcomeUnknown(t, <-done)
	if !errors.Is(context.Cause(ctx), errDeviceRestarted) {
		t.Fatalf("the call was not ended by the rebuild: %v", context.Cause(ctx))
	}
	if out := (&Server{}).settle(ctx, Reply{Started: true}, true); out.Err == nil || out.Err.Code != wire.CodeOutcomeUnknown {
		t.Fatalf("the caller heard %v", out.Err)
	}
	// The rebuilt device still holds the cancelled call's place: a new input does not run beside it until it has ended.
	short, stop := context.WithTimeout(t.Context(), 50*time.Millisecond)
	defer stop()
	if _, e := d.admit(short, "d1", device.Call{ID: "beside", Sender: device.Sender{UID: 1001}, Class: Exclusive, Screen: true}, noCancel); e == nil ||
		e.Code != wire.CodeDeadline {
		t.Fatalf("an input ran beside the call the loop crashed under: %v", e)
	}
	place.finish()
	if _, ok := rig.record(t).(request.OutcomeUnknownState); !ok {
		t.Fatalf("record %#v", rig.record(t))
	}
	rig.device = rig.sent // the caller sends the same request again, on the rebuilt device
	again := mustAdmit(t, d, "d1", device.Call{ID: "tap-again", Sender: device.Sender{UID: 1000}, Class: Exclusive, Screen: true})
	outcomeUnknown(t, rig.tap(t.Context(), j))
	again.finish()
	if n := len(rig.sent.Injections()); n != 1 || rig.sent.Duplicates() != 0 {
		t.Fatalf("%d injections, %d duplicates", n, rig.sent.Duplicates())
	}
}

// The core dies (kill -9) while a tap is injected: nothing more reaches the store. The next core reconciles the journal before it
// takes calls and starts with fresh device actors; the record ends OutcomeUnknown and the same request id is never sent again.
func TestTheNextCoreSettlesAMutationTheDeadCoreSentAndNeverSendsItAgain(t *testing.T) {
	t.Parallel()
	d, _ := testDevices(t)
	rig := newTapRig(t)
	hang := &hangingDevice{Device: rig.sent, sent: make(chan struct{})}
	rig.device = hang
	dying := &stoppable{Store: rig.inner}
	rig.store = dying
	ctx, cancel := context.WithCancelCause(t.Context())
	place, err := d.admit(ctx, "d1", device.Call{ID: "tap", Sender: device.Sender{UID: 1000}, Class: Exclusive, Screen: true}, cancel)
	if err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	go func() { done <- rig.tap(ctx, journal.New(rig.store, rig.clock)) }()
	<-hang.sent
	dying.dead.Store(true) // kill -9: nothing the old core does from here reaches the store
	cancel(errRestarting)
	if err := <-done; err == nil {
		t.Fatal("the dead core's tap answered success")
	}
	place.finish()
	if _, ok := rig.record(t).(request.InjectedState); !ok {
		if _, ok := rig.record(t).(request.IntentRecordedState); !ok {
			t.Fatalf("the dead core's record %#v", rig.record(t))
		}
	}
	// The next core: a fresh journal reconciles before it takes calls, and fresh device actors.
	rig.store, rig.device = rig.inner, rig.sent
	next := journal.New(rig.inner, rig.clock)
	if _, err := next.Reconcile(t.Context(), nil); err != nil {
		t.Fatal(err)
	}
	if _, ok := rig.record(t).(request.OutcomeUnknownState); !ok {
		t.Fatalf("reconcile left %#v", rig.record(t))
	}
	fresh, _ := testDevices(t)
	again := mustAdmit(t, fresh, "d1", device.Call{ID: "tap-again", Sender: device.Sender{UID: 1000}, Class: Exclusive, Screen: true})
	outcomeUnknown(t, rig.tap(t.Context(), next))
	again.finish()
	if n := len(rig.sent.Injections()); n != 1 || rig.sent.Duplicates() != 0 {
		t.Fatalf("%d injections, %d duplicates", n, rig.sent.Duplicates())
	}
}

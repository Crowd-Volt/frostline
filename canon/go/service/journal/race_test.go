package journal_test

import (
	"context"
	"errors"
	"sync"
	"sync/atomic"
	"testing"

	"frostline/domain/domaintest"
	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/domain/request"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service/journal"
)

// resetSession publishes generation N+1 (the reset fence) over the store's live snapshot.
func resetSession(t *testing.T, store ports.StateStore) model.Snapshot {
	t.Helper()
	ctx := context.WithoutCancel(t.Context())
	snap, ok, err := store.Load(ctx, domaintest.Session().DeviceID)
	if err != nil || !ok {
		t.Fatalf("load: %v", err)
	}
	reset, _, err := lifecycle.Transition(snap, lifecycle.Reset{Session: snap.Session, AppEpoch: snap.AppEpoch})
	if err != nil {
		t.Fatal(err)
	}
	if ok, err := store.CompareAndSwap(ctx, &snap, &reset); !ok || err != nil {
		t.Fatalf("reset: %v", err)
	}
	return reset
}

// TestReviewReproPruneBeforePublishCannotFreeALiveReceipt is the reviewer's reproduction of finding 1. A reset caller
// prunes before it publishes generation N+1. The store reads the live generation itself, so N's receipt survives and
// the retry is answered from it: one injection.
func TestReviewReproPruneBeforePublishCannotFreeALiveReceipt(t *testing.T) {
	clock := fake.NewClock(100)
	store := fake.NewStore(0)
	device := fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: domaintest.Receipt()}, {Receipt: domaintest.Receipt()}})
	c := newContext(t, store, device, clock, model.ModeControl)
	if _, err := execute(t.Context(), c, command()); err != nil {
		t.Fatal(err)
	}
	if n, err := store.PruneOperations(t.Context(), domaintest.Session().DeviceID); err != nil || n != 0 {
		t.Fatalf("pruned %d live records: %v", n, err)
	}
	if reply, err := execute(t.Context(), c, command()); err != nil || reply.Receipt != model.ActionReceipt(domaintest.Receipt()) {
		t.Fatalf("retry %#v %v", reply, err)
	}
	// After the publish, the old generation's records go, and its retry is refused by the fence, not re-injected.
	resetSession(t, store)
	if n, err := store.PruneOperations(t.Context(), domaintest.Session().DeviceID); err != nil || n != 1 {
		t.Fatalf("pruned %d: %v", n, err)
	}
	_, err := execute(t.Context(), c, command())
	if refused := commandError(t, err); refused.Code != model.CodeStaleSession {
		t.Fatalf("retry into a fenced generation: %v", refused)
	}
	if n := len(device.Injections()); n != 1 || device.Duplicates() != 0 {
		t.Fatalf("%d injections, %d duplicates", n, device.Duplicates())
	}
}

// hookStore runs hook after a successful swap to the given phase.
type hookStore struct {
	*fake.Store
	hook  func()
	after request.Phase
	once  sync.Once
}

func (s *hookStore) CompareAndSwapOperation(ctx context.Context, expected, replacement request.State) (bool, error) {
	ok, err := s.Store.CompareAndSwapOperation(ctx, expected, replacement)
	if ok && replacement.Phase() == s.after {
		s.once.Do(s.hook)
	}
	return ok, err
}

// TestResetBetweenIntentAndInjectedIsFencedByTheStore: the reset lands after the intent; the Injected write is refused
// in the store's own transaction, so nothing is sent.
func TestResetBetweenIntentAndInjectedIsFencedByTheStore(t *testing.T) {
	clock := fake.NewClock(100)
	store := &hookStore{Store: fake.NewStore(0), after: request.IntentRecorded}
	store.hook = func() { resetSession(t, store.Store) }
	device := fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: domaintest.Receipt()}})
	c := newContext(t, store, device, clock, model.ModeControl)
	c.Mutation = &sync.Mutex{}
	_, err := runWithoutRecheck(t, c)
	if refused := commandError(t, err); refused.Code != model.CodeStaleSession || refused.Effect != model.EffectNone {
		t.Fatalf("reply %v", refused)
	}
	if len(device.Injections()) != 0 {
		t.Fatal("sent into a fenced generation")
	}
	if _, ok := operation(t, store).(request.RejectedState); !ok {
		t.Fatalf("record %#v", operation(t, store))
	}
}

// TestResetBetweenInjectedAndSendIsFencedByTheReceiver: the reset lands after Injected is durable and after the
// recheck; the receiver refuses the plan for the old generation with no effect.
func TestResetBetweenInjectedAndSendIsFencedByTheReceiver(t *testing.T) {
	clock := fake.NewClock(100)
	store := &hookStore{Store: fake.NewStore(0), after: request.Injected}
	device := fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: domaintest.Receipt()}})
	device.SetLive(domaintest.Session(), 2)
	store.hook = func() {
		reset := resetSession(t, store.Store)
		device.SetLive(reset.Session, 0)
	}
	c := newContext(t, store, device, clock, model.ModeControl)
	_, err := runWithoutRecheck(t, c)
	if refused := commandError(t, err); refused.Code != model.CodeStaleSession || refused.Effect != model.EffectNone {
		t.Fatalf("reply %v", refused)
	}
	if len(device.Injections()) != 0 || device.Fenced() != 1 {
		t.Fatalf("%d injections, %d fenced", len(device.Injections()), device.Fenced())
	}
	if _, ok := operation(t, store).(request.RejectedState); !ok {
		t.Fatalf("record %#v", operation(t, store))
	}
}

// runWithoutRecheck runs the default command through the journal with a recheck that always passes, so only the
// store and receiver fences stand between a reset and a stale send.
func runWithoutRecheck(t *testing.T, c *tapContext) (model.ActionReceipt, error) {
	t.Helper()
	plan := domaintest.Plan()
	plan.Wait = model.WaitImmediate
	op := request.Operation{Owner: c.Owner, RequestID: "request", Plan: plan}
	return c.Journal.Run(t.Context(), &journal.Mutation{
		Op: op, Budget: domaintest.Budget(),
		Recheck: func(context.Context) error { return nil },
		Inject: func(ctx context.Context) (model.ActionReceipt, error) {
			return c.Device.Inject(ctx, &plan, op.RequestID, domaintest.Budget())
		},
	})
}

func TestRecheckIsRequired(t *testing.T) {
	j := journal.New(fake.NewStore(0), fake.NewClock(100))
	_, err := j.Run(t.Context(), &journal.Mutation{Op: request.Operation{Owner: "owner", RequestID: "r",
		Plan: domaintest.Plan()}, Budget: domaintest.Budget(),
		Inject: func(context.Context) (model.ActionReceipt, error) { return domaintest.Receipt(), nil }})
	var bad *model.InvalidValue
	if !errors.As(err, &bad) {
		t.Fatalf("a mutation without a recheck ran: %v", err)
	}
}

// cancellingDevice delivers, then cancels the caller's context before returning the receipt, as a client disconnect
// right after the send would.
type cancellingDevice struct {
	*fake.Device
	cancel context.CancelFunc
}

func (d *cancellingDevice) Inject(ctx context.Context, plan *model.InputPlan, id model.RequestID,
	b model.Budget) (model.ActionReceipt, error) {
	receipt, err := d.Device.Inject(ctx, plan, id, b)
	d.cancel()
	return receipt, err
}

// TestReceiptIsRecordedAfterTheCallerDisconnects is review finding 6.
func TestReceiptIsRecordedAfterTheCallerDisconnects(t *testing.T) {
	clock := fake.NewClock(100)
	store := fake.NewStore(0)
	ctx, cancel := context.WithCancel(t.Context())
	device := &cancellingDevice{Device: fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: domaintest.Receipt()}}),
		cancel: cancel}
	c := newContext(t, store, device, clock, model.ModeControl)
	receipt, err := c.Journal.Run(ctx, &journal.Mutation{
		Op: request.Operation{Owner: "owner", RequestID: "request", Plan: domaintest.Plan()}, Budget: domaintest.Budget(),
		Recheck: func(context.Context) error { return nil },
		Inject: func(ctx context.Context) (model.ActionReceipt, error) {
			plan := domaintest.Plan()
			return device.Inject(ctx, &plan, "request", domaintest.Budget())
		},
	})
	if err != nil || receipt != model.ActionReceipt(domaintest.Receipt()) {
		t.Fatalf("receipt %v %v", receipt, err)
	}
	if state := operation(t, store); state.Phase() != request.Delivered {
		t.Fatalf("record %#v", state)
	}
}

// crashStore fails every write after a crash point until the service restarts.
type crashStore struct {
	*fake.Store
	crashAt int64
	writes  atomic.Int64
	crashed atomic.Bool
}

var errCrash = errors.New("service crashed")

func (s *crashStore) CompareAndSwapOperation(ctx context.Context, expected, replacement request.State) (bool, error) {
	if s.writes.Add(1) == s.crashAt {
		s.crashed.Store(true)
	}
	if s.crashed.Load() {
		return false, errCrash
	}
	return s.Store.CompareAndSwapOperation(ctx, expected, replacement)
}

// service is the journal a worker calls; a crash swaps in a fresh journal that reconciles first.
type service struct {
	clock     ports.Clock
	store     *crashStore
	journal   *journal.Journal
	beforeRun func() // runs between the snapshot load and the journal run (the deterministic stale trial)
	stale     atomic.Int64
	mu        sync.Mutex
	recheck   bool
}

func (s *service) current(t *testing.T) *journal.Journal {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.store.crashed.Load() {
		s.store.crashed.Store(false)
		s.journal = journal.New(s.store, s.clock)
		if _, err := s.journal.Reconcile(context.Background()); err != nil {
			t.Error(err)
		}
	}
	return s.journal
}

func (s *service) send(t *testing.T, device *fake.Device, id model.RequestID) {
	snap, ok, err := s.store.Load(context.Background(), domaintest.Session().DeviceID)
	if err != nil || !ok || snap.Phase != model.PhaseReady {
		return
	}
	plan := domaintest.Plan()
	plan.Session, plan.AppEpoch = snap.Session, snap.AppEpoch
	op := request.Operation{Owner: "owner", RequestID: id, Plan: plan}
	if s.beforeRun != nil {
		s.beforeRun()
	}
	_, err = s.current(t).Run(context.Background(), &journal.Mutation{
		Op: op, Budget: domaintest.Budget(),
		Recheck: func(ctx context.Context) error {
			if !s.recheck {
				return nil
			}
			live, found, loadErr := s.store.Load(ctx, plan.Session.DeviceID)
			if loadErr != nil || !found || !request.Live(&live, &op) {
				return journal.Stale()
			}
			return nil
		},
		Inject: func(ctx context.Context) (model.ActionReceipt, error) {
			if _, injectErr := device.Inject(ctx, &plan, id, domaintest.Budget()); injectErr != nil {
				var refused model.CommandError
				if errors.As(injectErr, &refused) {
					return nil, injectErr
				}
			}
			return model.DeliveredReceipt{Receipt: model.Receipt{Session: plan.Session, AppEpoch: plan.AppEpoch,
				RequestID: id, At: 100}}, nil
		},
	})
	var refused model.CommandError
	if errors.As(err, &refused) && refused.Code == model.CodeStaleSession {
		s.stale.Add(1)
	}
}

// resetLoop fences, prunes and relaunches the device a few times. The device unit comes back for the new generation
// before the snapshot says Ready, as a real relaunch does.
func resetLoop(t *testing.T, store ports.StateStore, device *fake.Device) {
	ctx := context.Background()
	for range 3 {
		snap, ok, err := store.Load(ctx, domaintest.Session().DeviceID)
		if err != nil || !ok || snap.Phase != model.PhaseReady {
			return
		}
		reset, _, err := lifecycle.Transition(snap, lifecycle.Reset{Session: snap.Session, AppEpoch: snap.AppEpoch})
		if err != nil {
			t.Error(err)
			return
		}
		if ok, swapErr := store.CompareAndSwap(ctx, &snap, &reset); !ok || swapErr != nil {
			continue
		}
		if _, pruneErr := store.PruneOperations(ctx, reset.Session.DeviceID); pruneErr != nil {
			t.Error(pruneErr)
		}
		booted, _, err := lifecycle.Transition(reset, lifecycle.Start{Session: reset.Session})
		if err != nil {
			t.Error(err)
			return
		}
		ready, _, err := lifecycle.Transition(booted, lifecycle.BecameReady{Session: booted.Session,
			AppEpoch: booted.AppEpoch})
		if err != nil {
			t.Error(err)
			return
		}
		device.SetLive(ready.Session, ready.AppEpoch)
		pairs := [][2]model.Snapshot{{reset, booted}, {booted, ready}}
		for i := range pairs {
			if ok, err := store.CompareAndSwap(ctx, &pairs[i][0], &pairs[i][1]); !ok || err != nil {
				t.Errorf("relaunch: %v", err)
				return
			}
		}
	}
}

// TestNoDoubleInjectionUnderConcurrentResetsAndCrashes is the review's extended property: concurrent callers retry a
// few request ids while a resetter fences generations, prunes and relaunches, and the service crashes at a random
// write and restarts through Reconcile. Every (generation, request id) reaches the device at most once.
func TestNoDoubleInjectionUnderConcurrentResetsAndCrashes(t *testing.T) {
	rng := domaintest.Rand(1404)
	sent, fenced, stale := 0, 0, 0
	for trial := range 64 {
		clock := fake.NewClock(100)
		store := &crashStore{Store: fake.NewStore(0), crashAt: 1 + rng.Int64N(24)}
		seed(t, store.Store)
		device := fake.NewDevice(clock, nil, nil)
		device.SetLive(domaintest.Session(), 2)
		// Half the trials pass every recheck, leaving the store and receiver fences alone against the reset.
		svc := &service{store: store, clock: clock, journal: journal.New(store, clock), recheck: trial%2 == 0}
		ids := []model.RequestID{"a", "b", "c"}
		var wg sync.WaitGroup
		for worker := range 4 {
			wg.Go(func() {
				for attempt := range 6 {
					svc.send(t, device, ids[(worker+attempt)%len(ids)])
				}
			})
		}
		wg.Go(func() { resetLoop(t, store, device) })
		wg.Wait()
		if device.Duplicates() != 0 {
			t.Fatalf("trial %d: %d duplicate injections", trial, device.Duplicates())
		}
		sent += len(device.Injections())
		fenced += device.Fenced()
		stale += int(svc.stale.Load())
	}
	// One trial in a fixed order: a reset lands between a caller's snapshot and its run, so the recheck refuses it. The
	// random trials above may or may not hit that window; this one always does, so the coverage check is deterministic.
	{
		clock := fake.NewClock(100)
		store := &crashStore{Store: fake.NewStore(0), crashAt: -1}
		seed(t, store.Store)
		device := fake.NewDevice(clock, nil, nil)
		device.SetLive(domaintest.Session(), 2)
		svc := &service{store: store, clock: clock, journal: journal.New(store, clock), recheck: true}
		var once sync.Once
		svc.beforeRun = func() { once.Do(func() { resetSession(t, store.Store) }) }
		svc.send(t, device, "fixed")
		stale += int(svc.stale.Load())
		if svc.stale.Load() != 1 || device.Duplicates() != 0 || len(device.Injections()) != 0 {
			t.Fatalf("the fixed trial: %d stale refusals, %d plans sent", svc.stale.Load(), len(device.Injections()))
		}
	}
	// The trials must actually exercise sends and receiver fences, not only early crashes.
	if sent == 0 || stale == 0 {
		t.Fatalf("weak coverage: %d sends, %d stale refusals", sent, stale)
	}
	t.Logf("%d sends, %d stale refusals, %d plans fenced by the receiver", sent, stale, fenced)
}

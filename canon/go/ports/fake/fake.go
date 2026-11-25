// Package fake provides scripted ports for exercising policy without a device, a host process or a database. Every
// fake is safe for concurrent use.
package fake

import (
	"context"
	"errors"
	"strconv"
	"sync"

	"frostline/domain/budget"
	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/domain/request"
	"frostline/ports"
)

// Clock is a manual monotonic clock. WaitUntil moves time forward to at and never back.
type Clock struct {
	mu  sync.Mutex
	now model.MonotonicNS
}

// NewClock starts the clock at now.
func NewClock(now model.MonotonicNS) *Clock { return &Clock{now: now} }

// Now returns the current instant.
func (c *Clock) Now() model.MonotonicNS {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.now
}

// WaitUntil advances the clock to at unless it is already later.
func (c *Clock) WaitUntil(ctx context.Context, at model.MonotonicNS) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	c.now = max(c.now, at)
	return nil
}

// ObserveStep is one scripted Observe result: an observation or an error.
type ObserveStep struct {
	Observation model.Observation
	Err         error
}

// ReceiptStep is one scripted Inject result: a receipt or an error.
type ReceiptStep struct {
	Receipt model.ActionReceipt
	Err     error
}

// Observation records one Observe call.
type Observation struct {
	Request ports.EvidenceRequest
	Budget  model.Budget
}

// Injection records one Inject call.
type Injection struct {
	RequestID model.RequestID
	Plan      model.InputPlan
	Budget    model.Budget
}

// ErrDuplicateInjection is returned, and counted by Duplicates, when the same generation and request id is injected
// twice. Every lost-reply test asserts that Duplicates is zero.
var ErrDuplicateInjection = errors.New("fake: duplicate injection")

type injectionKey struct {
	requestID model.RequestID
	session   model.SessionKey
}

// Device plays scripted observations and receipts. After SetLive it is also a generation fence, as Device.Inject
// requires: a plan for another generation or epoch is refused with no effect.
type Device struct {
	live         *ports.Scope
	receiver     model.ReceiverIdentity
	clock        ports.Clock
	accepted     map[injectionKey]struct{}
	tombstones   map[injectionKey]struct{}
	observations []ObserveStep
	receipts     []ReceiptStep
	observed     []Observation
	injections   []Injection
	duplicates   int
	fenced       int
	mu           sync.Mutex
}

// SetLive makes the device refuse plans for any generation and epoch but these.
func (d *Device) SetLive(session model.SessionKey, epoch model.AppEpoch) {
	d.mu.Lock()
	defer d.mu.Unlock()
	d.live = &ports.Scope{Session: session, AppEpoch: epoch}
}

// SetReceiver sets the identity of the fake's current request log.
func (d *Device) SetReceiver(receiver model.ReceiverIdentity) {
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.receiver != receiver {
		clear(d.accepted)
		clear(d.tombstones)
		d.receiver = receiver
	}
}

// Fenced counts plans refused for another generation.
func (d *Device) Fenced() int {
	d.mu.Lock()
	defer d.mu.Unlock()
	return d.fenced
}

// NewDevice scripts a device.
func NewDevice(clock ports.Clock, observations []ObserveStep, receipts []ReceiptStep) *Device {
	return &Device{
		clock:        clock,
		observations: append([]ObserveStep(nil), observations...),
		receipts:     append([]ReceiptStep(nil), receipts...),
		accepted:     make(map[injectionKey]struct{}),
		tombstones:   make(map[injectionKey]struct{}),
	}
}

// Observe plays the next scripted observation. Past the budget it refuses with a deadline error, and with no script
// left it refuses with evidence-unavailable.
func (d *Device) Observe(_ context.Context, req ports.EvidenceRequest, b model.Budget) (model.Observation, error) {
	if d.clock.Now() > b.Deadline {
		return nil, model.Fail(model.CodeDeadline, model.StageSettle, model.EffectNone, "observation budget expired")
	}
	d.mu.Lock()
	defer d.mu.Unlock()
	d.observed = append(d.observed, Observation{Request: req, Budget: b})
	if len(d.observations) == 0 {
		return nil, model.Fail(model.CodeEvidenceUnavailable, model.StageSettle, model.EffectNone,
			"no scripted observation")
	}
	step := d.observations[0]
	d.observations = d.observations[1:]
	return step.Observation, step.Err
}

// Inject plays the next scripted receipt. Past the budget it refuses with no effect, and with no script left the
// outcome is unknown.
func (d *Device) Inject(_ context.Context, plan *model.InputPlan, requestID model.RequestID,
	b model.Budget) (model.ActionReceipt, error) {
	if budget.Exhausted(b, d.clock.Now()) {
		return nil, model.Fail(model.CodeDeadline, model.StageInject, model.EffectNone, "injection budget expired")
	}
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.live != nil && (plan.Session != d.live.Session || plan.AppEpoch != d.live.AppEpoch) {
		d.fenced++
		return nil, model.Fail(model.CodeStaleSession, model.StageInject, model.EffectNone,
			"plan is for another generation")
	}
	key := injectionKey{session: plan.Session, requestID: requestID}
	if _, tombstoned := d.tombstones[key]; tombstoned {
		return nil, model.Fail(model.CodeServiceRestarting, model.StageInject, model.EffectNone, "request was fenced during restart")
	}
	if _, accepted := d.accepted[key]; accepted {
		d.duplicates++
		return nil, ErrDuplicateInjection
	}
	d.accepted[key] = struct{}{}
	d.injections = append(d.injections, Injection{Plan: *plan, RequestID: requestID, Budget: b})
	if len(d.receipts) == 0 {
		return nil, model.Fail(model.CodeOutcomeUnknown, model.StageInject, model.EffectUnknown, "no scripted receipt")
	}
	step := d.receipts[0]
	d.receipts = d.receipts[1:]
	return step.Receipt, step.Err
}

// Seen reports whether the receiver accepted or fenced the request.
func (d *Device) Seen(_ context.Context, scope ports.Scope, receiver model.ReceiverIdentity, id model.RequestID) (ports.RequestStatus, error) {
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.receiver.Epoch != receiver.Epoch {
		return 0, ErrReceiverChanged
	}
	if d.receiver.Generation != receiver.Generation || d.live != nil && scope != *d.live {
		return 0, ports.ErrStaleGeneration
	}
	key := injectionKey{session: scope.Session, requestID: id}
	if _, tombstoned := d.tombstones[key]; tombstoned {
		return ports.RequestTombstoned, nil
	}
	if _, accepted := d.accepted[key]; accepted {
		return ports.RequestSeen, nil
	}
	return ports.RequestNotSeen, nil
}

// ErrReceiverChanged means the fake's request log belongs to a different receiver epoch.
var ErrReceiverChanged = errors.New("fake receiver changed")

// Tombstone fences an unseen id before a late injection reaches the fake device.
func (d *Device) Tombstone(_ context.Context, scope ports.Scope, receiver model.ReceiverIdentity, id model.RequestID) (bool, error) {
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.receiver != receiver || d.live != nil && scope != *d.live {
		return false, ports.ErrStaleGeneration
	}
	key := injectionKey{session: scope.Session, requestID: id}
	if _, accepted := d.accepted[key]; accepted {
		return false, nil
	}
	d.tombstones[key] = struct{}{}
	return true, nil
}

// Observations returns the Observe calls so far.
func (d *Device) Observations() []Observation {
	d.mu.Lock()
	defer d.mu.Unlock()
	return append([]Observation(nil), d.observed...)
}

// Injections returns the accepted Inject calls so far.
func (d *Device) Injections() []Injection {
	d.mu.Lock()
	defer d.mu.Unlock()
	return append([]Injection(nil), d.injections...)
}

// Duplicates counts refused second injections.
func (d *Device) Duplicates() int {
	d.mu.Lock()
	defer d.mu.Unlock()
	return d.duplicates
}

// DefaultCapacity is the default number of live operation records per device generation.
const DefaultCapacity = 512

// DefaultTombstones is the default number of evicted request ids a device generation remembers.
const DefaultTombstones = 1 << 16

// Store is an in-memory StateStore with the same policy as the SQLite adapter: compare-and-swap, the generation
// fence, capacity with tombstoned eviction, and pruning against the live snapshot. It honors context cancellation on
// every call, as a database would.
type Store struct {
	snapshots  map[model.DeviceID]model.Snapshot
	operations map[ports.OperationKey]request.State
	touched    map[ports.OperationKey]int64
	tombstones map[ports.OperationKey]bool
	capacity   int
	tombCap    int
	clock      int64
	mu         sync.Mutex
}

// NewStore returns an empty store. capacity bounds the live operation records per device generation; 0 means
// DefaultCapacity.
func NewStore(capacity int) *Store { return NewStoreWithTombstones(capacity, 0) }

// NewStoreWithTombstones also bounds the tombstones per device generation; 0 means DefaultTombstones.
func NewStoreWithTombstones(capacity, tombstones int) *Store {
	if capacity <= 0 {
		capacity = DefaultCapacity
	}
	if tombstones <= 0 {
		tombstones = DefaultTombstones
	}
	return &Store{
		capacity:   capacity,
		tombCap:    tombstones,
		snapshots:  map[model.DeviceID]model.Snapshot{},
		operations: map[ports.OperationKey]request.State{},
		touched:    map[ports.OperationKey]int64{},
		tombstones: map[ports.OperationKey]bool{},
	}
}

// Load returns the device's snapshot.
func (s *Store) Load(ctx context.Context, device model.DeviceID) (model.Snapshot, bool, error) {
	if err := ctx.Err(); err != nil {
		return model.Snapshot{}, false, err
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	snap, ok := s.snapshots[device]
	return snap, ok, nil
}

// CompareAndSwap replaces the snapshot when the stored one equals expected and the lifecycle policy allows it.
func (s *Store) CompareAndSwap(ctx context.Context, expected, replacement *model.Snapshot) (bool, error) {
	if err := ctx.Err(); err != nil {
		return false, err
	}
	if !lifecycle.CanReplace(expected, replacement) {
		return false, nil
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	current, ok := s.snapshots[replacement.Session.DeviceID]
	if !matches(ok, current, expected) {
		return false, nil
	}
	s.snapshots[replacement.Session.DeviceID] = *replacement
	return true, nil
}

// matches reports whether the stored snapshot (present when ok) equals expected (nil: no record).
func matches(ok bool, current model.Snapshot, expected *model.Snapshot) bool {
	if expected == nil {
		return !ok
	}
	return ok && current == *expected
}

// Operation returns the record for key, or ErrReceiptEvicted for a tombstone.
func (s *Store) Operation(ctx context.Context, key ports.OperationKey) (request.State, bool, error) {
	if err := ctx.Err(); err != nil {
		return nil, false, err
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.tombstones[key] {
		return nil, false, ports.ErrReceiptEvicted
	}
	state, ok := s.operations[key]
	return state, ok, nil
}

// FindOperation looks up an ID owned by the caller, optionally scoped to device.
func (s *Store) FindOperation(ctx context.Context, owner model.Owner, id model.RequestID, device model.DeviceID) (
	request.State, bool, error) {
	if err := ctx.Err(); err != nil {
		return nil, false, err
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	matches := func(key ports.OperationKey) bool {
		return key.Owner == owner && key.RequestID == id && (device == "" || key.Session.DeviceID == device)
	}
	var state request.State
	var count int
	for key, operation := range s.operations {
		if matches(key) {
			count++
			state = operation
		}
	}
	for key := range s.tombstones {
		if matches(key) {
			count++
		}
	}
	switch {
	case count > 1:
		return nil, false, ports.ErrReceiptAmbiguous
	case count == 1 && state == nil:
		return nil, false, ports.ErrReceiptEvicted
	}
	return state, state != nil, nil
}

// CompareAndSwapOperation replaces the record when the stored one equals expected and the request policy and the
// generation fence allow it.
func (s *Store) CompareAndSwapOperation(ctx context.Context, expected, replacement request.State) (bool, error) {
	if err := ctx.Err(); err != nil {
		return false, err
	}
	if !request.CanReplace(expected, replacement) {
		return false, nil
	}
	op := request.OperationOf(replacement)
	key := ports.KeyOf(&op)
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.tombstones[key] || s.operations[key] != expected {
		return false, nil
	}
	if request.Fenced(expected, replacement) {
		live, ok := s.snapshots[key.Session.DeviceID]
		if !ok || !request.Live(&live, &op) {
			return false, ports.ErrStaleGeneration
		}
	}
	if expected == nil {
		if err := s.makeRoom(key.Session); err != nil {
			return false, err
		}
	}
	s.clock++
	s.operations[key] = replacement
	s.touched[key] = s.clock
	return true, nil
}

// makeRoom evicts the least recently written settled record of the generation into a tombstone when it is full.
func (s *Store) makeRoom(session model.SessionKey) error {
	used, tombs := 0, 0
	var oldest ports.OperationKey
	var oldestAt int64 = -1
	for key, state := range s.operations {
		if key.Session != session {
			continue
		}
		used++
		if state.Phase().Settled() && (oldestAt < 0 || s.touched[key] < oldestAt) {
			oldest, oldestAt = key, s.touched[key]
		}
	}
	if used < s.capacity {
		return nil
	}
	for key := range s.tombstones {
		if key.Session == session {
			tombs++
		}
	}
	if oldestAt < 0 || tombs >= s.tombCap {
		return ports.ErrJournalFull
	}
	delete(s.operations, oldest)
	delete(s.touched, oldest)
	s.tombstones[oldest] = true
	return nil
}

// PendingOperations lists the IntentRecorded and Injected records.
func (s *Store) PendingOperations(ctx context.Context) ([]request.State, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	var pending []request.State
	for _, state := range s.operations {
		if state.Phase().Pending() {
			pending = append(pending, state)
		}
	}
	return pending, nil
}

// PruneOperations deletes the settled records and tombstones of the device's generations older than its live
// snapshot.
func (s *Store) PruneOperations(ctx context.Context, device model.DeviceID) (int, error) {
	if err := ctx.Err(); err != nil {
		return 0, err
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	live, ok := s.snapshots[device]
	if !ok {
		return 0, nil
	}
	pruned := 0
	for key, state := range s.operations {
		if key.Session.DeviceID == device && key.Session.Generation < live.Session.Generation &&
			(state.Phase().Settled() || state.Phase() == request.Queued) {
			delete(s.operations, key)
			delete(s.touched, key)
			pruned++
		}
	}
	for key := range s.tombstones {
		if key.Session.DeviceID == device && key.Session.Generation < live.Session.Generation {
			delete(s.tombstones, key)
			pruned++
		}
	}
	return pruned, nil
}

// Published records one Publish call.
type Published struct {
	Artifact ports.Artifact
	Session  model.SessionKey
}

// Artifacts records publications and returns each artifact's own handle.
type Artifacts struct {
	published []Published
	mu        sync.Mutex
}

// Publish records the artifact.
func (a *Artifacts) Publish(_ context.Context, session model.SessionKey, artifact ports.Artifact) (ports.ArtifactHandle,
	error) {
	if err := artifact.Validate(); err != nil {
		return "", err
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	a.published = append(a.published, Published{Session: session, Artifact: artifact})
	return artifact.Handle, nil
}

// Published returns the publications so far.
func (a *Artifacts) Published() []Published {
	a.mu.Lock()
	defer a.mu.Unlock()
	return append([]Published(nil), a.published...)
}

// ProcessCall records one ProcessHost call.
type ProcessCall struct {
	Session model.SessionKey
	Process ports.ProcessHandle
	Argv    []string
	Budget  model.Budget
}

// Exit scripts one Wait result. Exited == false means the budget ran out.
type Exit struct {
	Status int
	Exited bool
}

// Processes records starts, stops and waits, and plays scripted exits.
type Processes struct {
	exits   []Exit
	started []ProcessCall
	stopped []ProcessCall
	waited  []ProcessCall
	mu      sync.Mutex
}

// NewProcesses scripts the Wait results.
func NewProcesses(exits ...Exit) *Processes { return &Processes{exits: exits} }

// Start records the start and returns handles "1", "2", ...
func (p *Processes) Start(_ context.Context, session model.SessionKey, argv []string) (ports.ProcessHandle, error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	handle := ports.ProcessHandle(strconv.Itoa(len(p.started) + 1))
	p.started = append(p.started, ProcessCall{Session: session, Argv: append([]string(nil), argv...), Process: handle})
	return handle, nil
}

// Stop records the stop.
func (p *Processes) Stop(_ context.Context, session model.SessionKey, process ports.ProcessHandle) error {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.stopped = append(p.stopped, ProcessCall{Session: session, Process: process})
	return nil
}

// Wait records the wait and plays the next scripted exit, or reports that the budget ran out.
func (p *Processes) Wait(_ context.Context, session model.SessionKey, process ports.ProcessHandle,
	b model.Budget) (status int, exited bool, err error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.waited = append(p.waited, ProcessCall{Session: session, Process: process, Budget: b})
	if len(p.exits) == 0 {
		return 0, false, nil
	}
	exit := p.exits[0]
	p.exits = p.exits[1:]
	return exit.Status, exit.Exited, nil
}

// Started returns the recorded starts.
func (p *Processes) Started() []ProcessCall { return p.calls(&p.started) }

// Stopped returns the recorded stops.
func (p *Processes) Stopped() []ProcessCall { return p.calls(&p.stopped) }

// Waited returns the recorded waits.
func (p *Processes) Waited() []ProcessCall { return p.calls(&p.waited) }

func (p *Processes) calls(list *[]ProcessCall) []ProcessCall {
	p.mu.Lock()
	defer p.mu.Unlock()
	return append([]ProcessCall(nil), *list...)
}

// Opened records one handoff.
type Opened struct {
	Owner  model.Owner
	Device model.DeviceID
}

// Handoff returns a fixed device or error and records each Open.
type Handoff struct {
	device ports.Device
	err    error
	opened []Opened
	mu     sync.Mutex
}

// NewHandoff returns device, or err when it is not nil.
func NewHandoff(device ports.Device, err error) *Handoff { return &Handoff{device: device, err: err} }

// Open records the handoff and returns the fixed device or error.
func (h *Handoff) Open(_ context.Context, owner model.Owner, device model.DeviceID) (ports.Device, error) {
	h.mu.Lock()
	defer h.mu.Unlock()
	h.opened = append(h.opened, Opened{Owner: owner, Device: device})
	if h.err != nil {
		return nil, h.err
	}
	return h.device, nil
}

// Opened returns the handoffs so far.
func (h *Handoff) Opened() []Opened {
	h.mu.Lock()
	defer h.mu.Unlock()
	return append([]Opened(nil), h.opened...)
}

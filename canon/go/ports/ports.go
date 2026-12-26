// Package ports declares the effect boundaries of the box service. It holds interfaces and the small typed values
// they exchange, nothing else. Production adapters live under adapters/, scripted fakes under ports/fake.
//
// Error contract, for every port: a model.CommandError is a typed refusal whose Effect field says what reached the
// device; ErrJournalFull and ErrJournalUnavailable are store conditions; any other error is a transport failure. For
// Device.Inject a transport failure means the reply was lost, and the caller must treat delivery as unknown.
package ports

import (
	"context"
	"errors"
	"fmt"

	"frostline/domain/model"
	"frostline/domain/request"
)

// ErrJournalFull means the operation journal has no capacity for a new intent. Existing receipts stay readable.
var ErrJournalFull = errors.New("operation journal is full")

// ErrJournalUnavailable means a durable operation record could not be read or committed.
var ErrJournalUnavailable = errors.New("operation journal is unavailable")

// DamagedRecord means the stored record of one operation does not decode. All it still says is that its request id was used:
// a store never admits that id again, and never guesses what became of it.
type DamagedRecord struct {
	Err error
	Key OperationKey
}

func (e *DamagedRecord) Error() string {
	return fmt.Sprintf("the record of request %q (device %s, launch %d, owner %s) is damaged: %v",
		e.Key.RequestID, e.Key.Session.DeviceID, e.Key.Session.Generation, e.Key.Owner, e.Err)
}

func (e *DamagedRecord) Unwrap() error { return e.Err }

// ErrStaleGeneration means the store refused an intent, or the Injected record before a send, because the device's
// live snapshot is not the operation's generation and app epoch in phase Ready. It is checked in the same transaction
// as the write, so a reset that publishes a newer generation first can never be overtaken.
var ErrStaleGeneration = errors.New("operation generation is not live")

// ErrReceiptEvicted means the request id had a settled record that was evicted to make room. The store keeps a
// tombstone for it, so the id can never be admitted again; its outcome is unknown to the caller.
var ErrReceiptEvicted = errors.New("receipt was evicted")

// ErrReceiptAmbiguous means a caller reused the same ID in more than one session.
var ErrReceiptAmbiguous = errors.New("receipt ID matches more than one session")

// Channel is an evidence channel a settle probe asks for.
type Channel uint8

// The evidence channels.
const (
	ChannelActivity Channel = iota + 1
	ChannelLayerHash
	ChannelAX
	ChannelPixelDiff
)

func (c Channel) String() string {
	switch c {
	case ChannelActivity:
		return "activity"
	case ChannelLayerHash:
		return "layer_hash"
	case ChannelAX:
		return "ax"
	case ChannelPixelDiff:
		return "pixel_diff"
	}
	return fmt.Sprintf("Channel(%d)", uint8(c))
}

// Channels is a set of channels.
type Channels uint8

// ChannelSet builds a set.
func ChannelSet(channels ...Channel) Channels {
	var set Channels
	for _, c := range channels {
		set |= 1 << c
	}
	return set
}

// Has reports whether c is in the set.
func (s Channels) Has(c Channel) bool { return s&(1<<c) != 0 }

// RenderPolicy says whether an observation may ask the display to render.
type RenderPolicy uint8

// The render policies.
const (
	NoRender RenderPolicy = iota + 1
	RenderOnDemand
)

func (r RenderPolicy) String() string {
	switch r {
	case NoRender:
		return "no_render"
	case RenderOnDemand:
		return "on_demand"
	}
	return fmt.Sprintf("RenderPolicy(%d)", uint8(r))
}

// EvidenceRequest asks the device for one observation of a generation and epoch, on the given channels, captured after
// After.
type EvidenceRequest struct {
	Session  model.SessionKey
	AppEpoch model.AppEpoch
	After    model.MonotonicNS
	Channels Channels
	Render   RenderPolicy
}

// Validate requires a valid scope, at least one channel and a declared render policy.
func (r EvidenceRequest) Validate() error {
	if err := r.Session.Validate(); err != nil {
		return err
	}
	if r.AppEpoch < 0 || r.After < 0 || r.Channels == 0 || (r.Render != NoRender && r.Render != RenderOnDemand) {
		return &model.InvalidValue{Field: "evidence request"}
	}
	return nil
}

// OperationKey identifies an operation record: request ids are scoped to the caller and the session generation.
type OperationKey struct {
	Owner     model.Owner
	RequestID model.RequestID
	Session   model.SessionKey
}

// Validate requires an owner, a request id of 1 to request.MaxRequestID bytes and a valid session key.
func (k OperationKey) Validate() error {
	if k.Owner == "" || len(k.RequestID) == 0 || len(k.RequestID) > request.MaxRequestID {
		return &model.InvalidValue{Field: "operation key"}
	}
	return k.Session.Validate()
}

// KeyOf is the record key of an operation.
func KeyOf(op *request.Operation) OperationKey {
	return OperationKey{Owner: op.Owner, Session: op.Plan.Session, RequestID: op.RequestID}
}

// Device observes and injects on one device.
type Device interface {
	// Observe returns one observation. A model.CommandError means no usable observation.
	Observe(ctx context.Context, req EvidenceRequest, budget model.Budget) (model.Observation, error)
	// Inject sends plan once. A model.CommandError with EffectNone is a refusal; any other error means the reply was
	// lost and delivery is unknown. Inject never retries. The receiver is the last generation fence: it must refuse,
	// with EffectNone, a plan whose Session or AppEpoch is not the device's live generation and epoch.
	Inject(ctx context.Context, plan *model.InputPlan, requestID model.RequestID, budget model.Budget) (
		model.ActionReceipt, error)
}

// SnapshotStore is the single authority for session snapshots.
type SnapshotStore interface {
	// Load returns the device's snapshot, or ok == false when the device has no record.
	Load(ctx context.Context, device model.DeviceID) (snapshot model.Snapshot, ok bool, err error)
	// CompareAndSwap replaces the stored snapshot when it equals expected (nil: no record) and
	// lifecycle.CanReplace(expected, replacement) holds. The swap and its transition log entry commit together.
	CompareAndSwap(ctx context.Context, expected, replacement *model.Snapshot) (bool, error)
}

// OperationStore is the durable intent journal's storage.
type OperationStore interface {
	// FindOperation looks up a caller's receipt by request ID. With a device, it only searches that device.
	// It refuses ambiguous matches and reports ErrReceiptEvicted for a matching tombstone.
	FindOperation(ctx context.Context, owner model.Owner, id model.RequestID, device model.DeviceID) (request.State, bool, error)
	// Operation returns the record, or found == false when there is none, or ErrReceiptEvicted.
	Operation(ctx context.Context, key OperationKey) (state request.State, found bool, err error)
	// CompareAndSwapOperation replaces the record when it equals expected (nil: no record, and no tombstone) and
	// request.CanReplace(expected, replacement) holds. A new intent, and the Injected record, also need the device's
	// live snapshot to name the operation's generation and epoch in phase Ready (ErrStaleGeneration otherwise).
	//
	// Capacity: a device generation holds at most Capacity live records. A new intent past it evicts the oldest
	// settled record (Delivered, Rejected, OutcomeUnknown) into a tombstone; with nothing settled to evict, or past
	// the tombstone bound, it returns ErrJournalFull, which the journal answers with Busy. Nothing is ever forgotten
	// in a way that would admit the same request id twice.
	CompareAndSwapOperation(ctx context.Context, expected, replacement request.State) (bool, error)
	// PendingOperations lists every IntentRecorded and Injected record, for restart reconciliation, and reads no other.
	// One of them that does not decode fails the call with a DamagedRecord: it is never skipped.
	PendingOperations(ctx context.Context) ([]request.State, error)
	// PruneOperations deletes the settled records and tombstones of the device's generations older than its live
	// snapshot, read in the same transaction, and returns how many it deleted. Pending records are never pruned, and
	// a device with no snapshot prunes nothing.
	PruneOperations(ctx context.Context, device model.DeviceID) (int, error)
}

// StateStore is the service's one state authority: snapshots plus the operation journal.
type StateStore interface {
	SnapshotStore
	OperationStore
}

// Clock is the host monotonic clock.
type Clock interface {
	Now() model.MonotonicNS
	// WaitUntil blocks until at or until ctx ends.
	WaitUntil(ctx context.Context, at model.MonotonicNS) error
}

// ArtifactHandle names a published artifact.
type ArtifactHandle string

// Artifact is an artifact to publish for a session.
type Artifact struct {
	Handle   ArtifactHandle
	Format   string
	MaxBytes int64
}

// Validate requires a handle, a format and a positive size cap.
func (a Artifact) Validate() error {
	if a.Handle == "" || a.Format == "" || a.MaxBytes <= 0 {
		return &model.InvalidValue{Field: "artifact"}
	}
	return nil
}

// ArtifactStore publishes artifacts scoped to a session generation.
type ArtifactStore interface {
	Publish(ctx context.Context, session model.SessionKey, artifact Artifact) (ArtifactHandle, error)
}

// ProcessHandle names a process started for a session generation.
type ProcessHandle string

// ProcessHost starts and stops processes owned by one session generation.
type ProcessHost interface {
	Start(ctx context.Context, session model.SessionKey, argv []string) (ProcessHandle, error)
	Stop(ctx context.Context, session model.SessionKey, process ProcessHandle) error
	// Wait returns the exit status, or exited == false when the budget ran out first.
	Wait(ctx context.Context, session model.SessionKey, process ProcessHandle, budget model.Budget) (status int,
		exited bool, err error)
}

// ServiceHandoff opens the device port for an owner, after the trusted handoff established who the caller is.
type ServiceHandoff interface {
	Open(ctx context.Context, owner model.Owner, device model.DeviceID) (Device, error)
}

// Scope is the generation and app epoch a low-level device read or write is bound to.
type Scope struct {
	Session  model.SessionKey
	AppEpoch model.AppEpoch
}

// Present is the display's last presentation record in host time.
type Present struct {
	// Sequence is the record's sequence number; Count the number of presents so far.
	Sequence, Count int64
	// At is the presentation time converted to host monotonic time.
	At model.MonotonicNS
}

// TileFrame is a captured frame as tile hashes, bracketed by the presentation record read before and after.
type TileFrame struct {
	Tiles         []uint64
	Before, After Present
	Width, Height int64
}

// Frames reads the DisplayHost presentation record and frames. Every guest-writable read goes through adapters/guest.
type Frames interface {
	Present(ctx context.Context, scope Scope) (Present, error)
	Capture(ctx context.Context, scope Scope, render RenderPolicy, budget model.Budget) (TileFrame, error)
}

// AXQuery names the accessibility targets of an expectation. Locator syntax belongs to the input lane.
type AXQuery struct {
	Target     string
	GoneTarget string
}

// AX reads accessibility evidence.
type AX interface {
	Evidence(ctx context.Context, scope Scope, query AXQuery, budget model.Budget) (model.AX, error)
}

// HID sends an input plan through the device injector. Same contract as Device.Inject.
type HID interface {
	Send(ctx context.Context, plan *model.InputPlan, requestID model.RequestID, budget model.Budget) (
		model.ActionReceipt, error)
}

// RequestStatus reports whether the receiver accepted a request or fenced it.
type RequestStatus uint8

// Request log states.
const (
	RequestNotSeen RequestStatus = iota + 1
	RequestSeen
	RequestTombstoned
)

// RequestLog reports only host-side log state. Guest injector evidence is never a receipt here.
type RequestLog interface {
	// Seen validates the original epoch and generation before reporting status.
	Seen(ctx context.Context, scope Scope, receiver model.ReceiverIdentity, id model.RequestID) (RequestStatus, error)
	// Tombstone reports true only when the receiver confirmed the fence at the original epoch and generation.
	Tombstone(ctx context.Context, scope Scope, receiver model.ReceiverIdentity, id model.RequestID) (bool, error)
}

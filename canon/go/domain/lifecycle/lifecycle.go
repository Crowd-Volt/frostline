// Package lifecycle owns session lifecycle transitions and generation-scoped host effects.
//
// A claim allocates a fresh generation. Every other event names the exact generation and app epoch it applies to, so a
// late cancellation, cleanup or receipt for an older generation is an illegal transition rather than an effect on the
// current one.
//
// Reset is the rev 2 out-of-band reset lane (down --force, relaunch of a wedged device). It bumps the generation before
// any teardown: the snapshot moves to generation N+1 in phase Resetting, so every store write and every injector send
// still bound to N is refused while N's processes are killed. Resetting then ends Ended or boots again at N+1.
//
// The core v2 rows ported from Python are CoreV2Rows; the reset and unit-exit rows are added on top. device.go holds
// the scheduler's device reachability machine.
package lifecycle

import (
	"fmt"

	"frostline/domain/machine"
	"frostline/domain/model"
)

// Phase is the lifecycle state tag: Unclaimed for a Vacant slot, otherwise the snapshot's phase.
type Phase uint8

// The lifecycle phases.
const (
	Unclaimed Phase = iota + 1
	Claimed
	Booting
	Ready
	Stopping
	Failed
	Cleaning
	Ended
	Cleaned
	Resetting
)

func (p Phase) String() string {
	switch p {
	case Unclaimed:
		return "unclaimed"
	case Claimed:
		return "claimed"
	case Booting:
		return "booting"
	case Ready:
		return "ready"
	case Stopping:
		return "stopping"
	case Failed:
		return "failed"
	case Cleaning:
		return "cleaning"
	case Ended:
		return "ended"
	case Cleaned:
		return "cleaned"
	case Resetting:
		return "resetting"
	}
	return fmt.Sprintf("lifecycle.Phase(%d)", uint8(p))
}

// PhaseOf maps a snapshot phase to its table tag, or 0 for an invalid phase.
func PhaseOf(p model.SessionPhase) Phase {
	switch p {
	case model.PhaseClaimed:
		return Claimed
	case model.PhaseBooting:
		return Booting
	case model.PhaseReady:
		return Ready
	case model.PhaseStopping:
		return Stopping
	case model.PhaseFailed:
		return Failed
	case model.PhaseCleaning:
		return Cleaning
	case model.PhaseEnded:
		return Ended
	case model.PhaseCleaned:
		return Cleaned
	case model.PhaseResetting:
		return Resetting
	}
	return 0
}

// sessionPhase maps a claimed table tag back to the snapshot phase. Unclaimed has none.
func sessionPhase(p Phase) model.SessionPhase {
	switch p {
	case Claimed:
		return model.PhaseClaimed
	case Booting:
		return model.PhaseBooting
	case Ready:
		return model.PhaseReady
	case Stopping:
		return model.PhaseStopping
	case Failed:
		return model.PhaseFailed
	case Cleaning:
		return model.PhaseCleaning
	case Ended:
		return model.PhaseEnded
	case Cleaned:
		return model.PhaseCleaned
	case Resetting:
		return model.PhaseResetting
	case Unclaimed:
	}
	return 0
}

// EventKind is the event tag.
type EventKind uint8

// The event kinds.
const (
	KindClaim EventKind = iota + 1
	KindStart
	KindRelaunch
	KindBecameReady
	KindStop
	KindFault
	KindBeginCleanup
	KindFinishedCleanup
	KindReset
	KindExited
)

func (k EventKind) String() string {
	switch k {
	case KindClaim:
		return "Claim"
	case KindStart:
		return "Start"
	case KindRelaunch:
		return "Relaunch"
	case KindBecameReady:
		return "BecameReady"
	case KindStop:
		return "Stop"
	case KindFault:
		return "Fault"
	case KindBeginCleanup:
		return "BeginCleanup"
	case KindFinishedCleanup:
		return "FinishedCleanup"
	case KindReset:
		return "Reset"
	case KindExited:
		return "Exited"
	}
	return fmt.Sprintf("lifecycle.EventKind(%d)", uint8(k))
}

// Event is a lifecycle event. Check it with ValidateEvent.
//
//sumtype:decl
type Event interface{ isEvent() }

// Claim takes a vacant slot for Owner at TimeScale.
type Claim struct {
	Owner     model.Owner
	TimeScale model.TimeScale
}

// SessionEvent is the identity every post-claim event carries.
type SessionEvent struct {
	Session  model.SessionKey
	AppEpoch model.AppEpoch
}

type (
	// Start launches the app for the claimed (or reset) generation.
	Start SessionEvent
	// Relaunch restarts the app in the same generation with a new app epoch.
	Relaunch SessionEvent
	// BecameReady publishes readiness for the booting epoch.
	BecameReady SessionEvent
	// Stop ends the generation and cleans its resources.
	Stop SessionEvent
	// Fault marks the generation failed.
	Fault SessionEvent
	// BeginCleanup starts cleaning a failed generation's resources.
	BeginCleanup SessionEvent
	// FinishedCleanup reports that the generation's resources are gone.
	FinishedCleanup SessionEvent
	// Reset fences the named generation: the snapshot moves to the next generation in Resetting before teardown.
	Reset SessionEvent
	// Exited reports that the device unit or its app process exited on its own.
	Exited SessionEvent
)

func (Claim) isEvent()           {}
func (Start) isEvent()           {}
func (Relaunch) isEvent()        {}
func (BecameReady) isEvent()     {}
func (Stop) isEvent()            {}
func (Fault) isEvent()           {}
func (BeginCleanup) isEvent()    {}
func (FinishedCleanup) isEvent() {}
func (Reset) isEvent()           {}
func (Exited) isEvent()          {}

// KindOf returns the event's tag, or 0 for anything that is not an event value.
func KindOf(e Event) EventKind {
	switch e.(type) {
	case Claim:
		return KindClaim
	case Start:
		return KindStart
	case Relaunch:
		return KindRelaunch
	case BecameReady:
		return KindBecameReady
	case Stop:
		return KindStop
	case Fault:
		return KindFault
	case BeginCleanup:
		return KindBeginCleanup
	case FinishedCleanup:
		return KindFinishedCleanup
	case Reset:
		return KindReset
	case Exited:
		return KindExited
	}
	return 0
}

// Validate requires an owner and a valid time scale.
func (c Claim) Validate() error {
	if c.Owner == "" || !c.TimeScale.Valid() {
		return &model.InvalidValue{Field: "claim owner and time scale"}
	}
	return nil
}

// Validate requires a valid session key and a non-negative epoch.
func (e SessionEvent) Validate() error {
	if err := e.Session.Validate(); err != nil {
		return err
	}
	if e.AppEpoch < 0 {
		return &model.InvalidValue{Field: "lifecycle epoch"}
	}
	return nil
}

// ValidateEvent checks that e is one of the event values and that its invariants hold.
func ValidateEvent(e Event) error {
	if claim, ok := e.(Claim); ok {
		return claim.Validate()
	}
	id, ok := identity(e)
	if !ok {
		return &model.InvalidValue{Field: "lifecycle event"}
	}
	return id.Validate()
}

func identity(e Event) (SessionEvent, bool) {
	switch e := e.(type) {
	case Start:
		return SessionEvent(e), true
	case Relaunch:
		return SessionEvent(e), true
	case BecameReady:
		return SessionEvent(e), true
	case Stop:
		return SessionEvent(e), true
	case Fault:
		return SessionEvent(e), true
	case BeginCleanup:
		return SessionEvent(e), true
	case FinishedCleanup:
		return SessionEvent(e), true
	case Reset:
		return SessionEvent(e), true
	case Exited:
		return SessionEvent(e), true
	case Claim:
	}
	return SessionEvent{}, false
}

// CoreV2Rows are the rows ported from Python core v2 (frostline_domain/lifecycle.py), in its order. The checked-in
// diagram and the Python oracle cover exactly these.
func CoreV2Rows() []machine.Row[Phase, EventKind] {
	return []machine.Row[Phase, EventKind]{
		machine.R(Unclaimed, KindClaim, Claimed),
		machine.R(Claimed, KindStart, Booting),
		machine.R(Claimed, KindStop, Stopping),
		machine.R(Claimed, KindFault, Failed),
		machine.R(Booting, KindBecameReady, Ready),
		machine.R(Booting, KindStop, Stopping),
		machine.R(Booting, KindFault, Failed),
		machine.R(Ready, KindRelaunch, Booting),
		machine.R(Ready, KindStop, Stopping),
		machine.R(Ready, KindFault, Failed),
		machine.R(Stopping, KindFinishedCleanup, Ended),
		machine.R(Stopping, KindFault, Failed),
		machine.R(Failed, KindBeginCleanup, Cleaning),
		machine.R(Cleaning, KindFinishedCleanup, Cleaned),
	}
}

// resetRows are the rev 2 rows: the reset fence from every live phase, the reset lane's two exits, and a unit or app
// exit ending a generation that has not failed.
func resetRows() []machine.Row[Phase, EventKind] {
	return []machine.Row[Phase, EventKind]{
		machine.R(Claimed, KindReset, Resetting),
		machine.R(Booting, KindReset, Resetting),
		machine.R(Ready, KindReset, Resetting),
		machine.R(Stopping, KindReset, Resetting),
		machine.R(Failed, KindReset, Resetting),
		machine.R(Cleaning, KindReset, Resetting),
		machine.R(Resetting, KindFinishedCleanup, Ended),
		machine.R(Resetting, KindStart, Booting),
		machine.R(Resetting, KindFault, Failed),
		machine.R(Claimed, KindExited, Ended),
		machine.R(Booting, KindExited, Ended),
		machine.R(Ready, KindExited, Ended),
		machine.R(Stopping, KindExited, Ended),
		machine.R(Resetting, KindExited, Ended),
	}
}

var table = machine.New(append(CoreV2Rows(), resetRows()...)...)

// Table returns the lifecycle transition table. The table is immutable.
func Table() machine.Table[Phase, EventKind] { return table }

// EffectKind is a host effect the lifecycle asks the service to perform.
type EffectKind uint8

// The effect kinds.
const (
	StartProcess EffectKind = iota + 1
	RelaunchProcess
	StopAndClean
	CleanResources
	// KillGeneration kills the fenced generation's process group and cancels its calls (reset lane step 3).
	KillGeneration
)

func (k EffectKind) String() string {
	switch k {
	case StartProcess:
		return "start_process"
	case RelaunchProcess:
		return "relaunch_process"
	case StopAndClean:
		return "stop_and_clean"
	case CleanResources:
		return "clean_resources"
	case KillGeneration:
		return "kill_generation"
	}
	return fmt.Sprintf("lifecycle.EffectKind(%d)", uint8(k))
}

// Effect is a host effect scoped to the exact generation and app epoch that owns its resources.
type Effect struct {
	Session  model.SessionKey
	AppEpoch model.AppEpoch
	Kind     EffectKind
}

// PhaseOfSlot returns the table tag of a slot, or 0 for anything that is not a slot value.
func PhaseOfSlot(s model.Slot) Phase {
	switch s := s.(type) {
	case model.Vacant:
		return Unclaimed
	case model.Snapshot:
		return PhaseOf(s.Phase)
	}
	return 0
}

// VacantAfter opens the device slot after its generation has no remaining resources.
func VacantAfter(s *model.Snapshot) (model.Vacant, error) {
	if s == nil {
		return model.Vacant{}, &model.InvalidValue{Field: "snapshot"}
	}
	if err := s.Validate(); err != nil {
		return model.Vacant{}, err
	}
	if !s.Phase.Terminal() {
		return model.Vacant{}, machine.Illegal(PhaseOf(s.Phase), KindClaim)
	}
	return model.Vacant{DeviceID: s.Session.DeviceID, Revision: s.Revision, Generation: s.Session.Generation}, nil
}

// Transition applies event to the slot and returns the new snapshot and its effects.
func Transition(slot model.Slot, event Event) (model.Snapshot, []Effect, error) {
	if err := model.ValidateSlot(slot); err != nil {
		return model.Snapshot{}, nil, err
	}
	if err := ValidateEvent(event); err != nil {
		return model.Snapshot{}, nil, err
	}
	phase, kind := PhaseOfSlot(slot), KindOf(event)
	target, err := table.Next(phase, kind)
	if err != nil {
		return model.Snapshot{}, nil, err
	}
	switch slot := slot.(type) {
	case model.Vacant:
		claim, ok := event.(Claim)
		if !ok {
			return model.Snapshot{}, nil, machine.Illegal(phase, kind)
		}
		return model.Snapshot{
			Revision:  slot.Revision + 1,
			Session:   model.SessionKey{DeviceID: slot.DeviceID, Generation: slot.Generation + 1},
			Owner:     claim.Owner,
			Phase:     sessionPhase(target),
			AppEpoch:  0,
			TimeScale: claim.TimeScale,
		}, nil, nil
	case model.Snapshot:
		return advance(&slot, event, phase, target)
	}
	return model.Snapshot{}, nil, machine.Illegal(phase, kind)
}

func advance(state *model.Snapshot, event Event, phase, target Phase) (model.Snapshot, []Effect, error) {
	id, ok := identity(event)
	if !ok || id.Session != state.Session || id.AppEpoch != state.AppEpoch {
		return model.Snapshot{}, nil, machine.Illegal(phase, KindOf(event))
	}
	next := *state
	next.Phase = sessionPhase(target)
	next.Revision++
	var effects []Effect
	switch event.(type) {
	case Start:
		next.AppEpoch++
		effects = []Effect{{Kind: StartProcess, Session: next.Session, AppEpoch: next.AppEpoch}}
	case Relaunch:
		next.AppEpoch++
		effects = []Effect{{Kind: RelaunchProcess, Session: next.Session, AppEpoch: next.AppEpoch}}
	case Stop:
		effects = []Effect{{Kind: StopAndClean, Session: next.Session, AppEpoch: next.AppEpoch}}
	case BeginCleanup:
		effects = []Effect{{Kind: CleanResources, Session: next.Session, AppEpoch: next.AppEpoch}}
	case Reset:
		// Fence first: the new generation is published before anything of the old one is touched.
		next.Session.Generation++
		next.AppEpoch = 0
		effects = []Effect{{Kind: KillGeneration, Session: state.Session, AppEpoch: state.AppEpoch}}
	case Claim, BecameReady, Fault, FinishedCleanup, Exited:
	}
	return next, effects, nil
}

// CanReplace is the snapshot compare-and-swap policy every StateStore enforces, after checking that its stored slot
// equals expected. A nil expected means the device has no record. Within a generation the revision must increase, the
// owner stay and the app epoch never go back, and a terminal generation is frozen. A new generation must be exactly
// one newer and start at epoch 0: either Claimed after a terminal generation, or Resetting as the fence over a live
// one, keeping its owner.
func CanReplace(expected, replacement *model.Snapshot) bool {
	if replacement == nil || replacement.Validate() != nil {
		return false
	}
	if expected == nil {
		return true
	}
	if expected.Validate() != nil || expected.Session.DeviceID != replacement.Session.DeviceID ||
		replacement.Revision <= expected.Revision {
		return false
	}
	generation, prior := replacement.Session.Generation, expected.Session.Generation
	terminal := expected.Phase.Terminal()
	if generation == prior {
		return !terminal && replacement.AppEpoch >= expected.AppEpoch && replacement.Owner == expected.Owner
	}
	if generation != prior+1 || replacement.AppEpoch != 0 {
		return false
	}
	if terminal {
		return replacement.Phase == model.PhaseClaimed
	}
	return replacement.Phase == model.PhaseResetting && replacement.Owner == expected.Owner
}

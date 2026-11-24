// Package readiness evaluates scoped host facts before a lifecycle can publish ready.
package readiness

import (
	"fmt"
	"slices"

	"frostline/domain/machine"
	"frostline/domain/model"
)

// Phase is the readiness state tag.
type Phase uint8

// The readiness phases.
const (
	Waiting Phase = iota + 1
	Ready
	Failed
)

func (p Phase) String() string {
	switch p {
	case Waiting:
		return "waiting"
	case Ready:
		return "ready"
	case Failed:
		return "failed"
	}
	return fmt.Sprintf("readiness.Phase(%d)", uint8(p))
}

// Signal classifies an event against the waiting state.
type Signal uint8

// The readiness signals.
const (
	Incomplete Signal = iota + 1
	Verified
	DeadlineReached
)

func (s Signal) String() string {
	switch s {
	case Incomplete:
		return "incomplete"
	case Verified:
		return "verified"
	case DeadlineReached:
		return "deadline"
	}
	return fmt.Sprintf("readiness.Signal(%d)", uint8(s))
}

// Table returns the readiness transition table. The table is immutable.
func Table() machine.Table[Phase, Signal] { return table }

var table = machine.New(
	machine.R(Waiting, Incomplete, Waiting),
	machine.R(Waiting, Verified, Ready),
	machine.R(Waiting, DeadlineReached, Failed),
)

// Identity scopes readiness to one generation and app epoch.
type Identity struct {
	Session  model.SessionKey
	AppEpoch model.AppEpoch
}

// Validate requires a valid session key and a non-negative epoch.
func (i Identity) Validate() error {
	if err := i.Session.Validate(); err != nil {
		return err
	}
	if i.AppEpoch < 0 {
		return &model.InvalidValue{Field: "readiness epoch"}
	}
	return nil
}

// Markers is a set of extension readiness markers, sorted and unique. Build it with NewMarkers.
type Markers []string

// NewMarkers sorts and deduplicates names.
func NewMarkers(names ...string) Markers {
	set := slices.Clone(names)
	slices.Sort(set)
	return slices.Compact(set)
}

func (m Markers) validate(field string) error {
	for i, name := range m {
		if name == "" || (i > 0 && name <= m[i-1]) {
			return &model.InvalidValue{Field: field}
		}
	}
	return nil
}

// SubsetOf reports whether every marker in m is in other.
func (m Markers) SubsetOf(other Markers) bool {
	for _, name := range m {
		if _, found := slices.BinarySearch(other, name); !found {
			return false
		}
	}
	return true
}

// State is a readiness state.
//
//sumtype:decl
type State interface {
	isState()
	// Phase is the state's tag.
	Phase() Phase
}

// Event is a readiness event: HostEvidence or Deadline.
//
//sumtype:decl
type Event interface{ isEvent() }

// Effect is what the service must do after a transition.
//
//sumtype:decl
type Effect interface{ isEffect() }

type (
	// WaitingState collects evidence until every requirement holds.
	WaitingState struct {
		RequiredMarkers Markers
		Identity        Identity
	}
	// ReadyState holds the evidence that proved readiness.
	ReadyState struct{ Evidence HostEvidence }
	// FailedState reached its deadline first.
	FailedState struct{ Identity Identity }
)

// HostEvidence is a set of host-owned readiness facts for one generation and epoch.
type HostEvidence struct {
	ExtensionMarkers Markers
	Identity         Identity
	AppAlive         bool
	FirstUIPresented bool
	AXPresent        bool
}

// Deadline is the readiness deadline for one generation and epoch.
type Deadline struct{ Identity Identity }

type (
	// PublishReady publishes readiness for the identity.
	PublishReady struct{ Identity Identity }
	// CollectEvidence asks for more evidence.
	CollectEvidence struct{ Identity Identity }
)

func (WaitingState) isState() {}
func (ReadyState) isState()   {}
func (FailedState) isState()  {}

// Phase returns Waiting.
func (WaitingState) Phase() Phase { return Waiting }

// Phase returns Ready.
func (ReadyState) Phase() Phase { return Ready }

// Phase returns Failed.
func (FailedState) Phase() Phase { return Failed }

func (HostEvidence) isEvent() {}
func (Deadline) isEvent()     {}

func (PublishReady) isEffect()    {}
func (CollectEvidence) isEffect() {}

// Validate checks the identity and the required markers.
func (s WaitingState) Validate() error {
	if err := s.Identity.Validate(); err != nil {
		return err
	}
	return s.RequiredMarkers.validate("nonempty required markers")
}

// Validate checks the identity and the markers.
func (e HostEvidence) Validate() error {
	if err := e.Identity.Validate(); err != nil {
		return err
	}
	return e.ExtensionMarkers.validate("nonempty readiness markers")
}

// Validate checks the identity.
func (e Deadline) Validate() error { return e.Identity.Validate() }

// Transition applies event to state.
func Transition(state State, event Event) (State, []Effect, error) {
	var scope Identity
	switch e := event.(type) {
	case HostEvidence:
		if err := e.Validate(); err != nil {
			return nil, nil, err
		}
		scope = e.Identity
	case Deadline:
		if err := e.Validate(); err != nil {
			return nil, nil, err
		}
		scope = e.Identity
	default:
		return nil, nil, &model.InvalidValue{Field: "readiness event"}
	}
	var waiting WaitingState
	switch s := state.(type) {
	case WaitingState:
		waiting = s
	case ReadyState, FailedState:
		return nil, nil, &machine.IllegalTransition{State: s.Phase().String(), Event: eventName(event)}
	default:
		return nil, nil, &model.InvalidValue{Field: "readiness state"}
	}
	if err := waiting.Validate(); err != nil {
		return nil, nil, err
	}
	if scope != waiting.Identity {
		return nil, nil, &machine.IllegalTransition{State: Waiting.String(), Event: eventName(event)}
	}
	signal := DeadlineReached
	evidence, isEvidence := event.(HostEvidence)
	if isEvidence {
		signal = Incomplete
		if evidence.AppAlive && evidence.FirstUIPresented && evidence.AXPresent &&
			waiting.RequiredMarkers.SubsetOf(evidence.ExtensionMarkers) {
			signal = Verified
		}
	}
	target, err := table.Next(Waiting, signal)
	if err != nil {
		return nil, nil, err
	}
	switch target {
	case Waiting:
		return waiting, []Effect{CollectEvidence{Identity: waiting.Identity}}, nil
	case Ready:
		if isEvidence {
			return ReadyState{Evidence: evidence}, []Effect{PublishReady{Identity: waiting.Identity}}, nil
		}
	case Failed:
		return FailedState{Identity: waiting.Identity}, nil, nil
	}
	return nil, nil, machine.Illegal(Waiting, signal)
}

func eventName(e Event) string {
	switch e.(type) {
	case HostEvidence:
		return "HostEvidence"
	case Deadline:
		return "Deadline"
	}
	return fmt.Sprintf("%T", e)
}

package lifecycle

import (
	"fmt"

	"frostline/domain/machine"
	"frostline/domain/model"
)

// The session document's `state` vocabulary: every value a writer stores.
const (
	StateBooting       = "booting"        // `up` published the record; the supervisor may not be running yet
	StateLaunching     = "launching"      // the launch prefix exists, or a warm claim was published
	StateLaunchPending = "launch-pending" // the launcher is alive but has named no prefix
	StateFirstUI       = "first-ui"       // the first frame is drawn, readiness is not published
	StateRelaunching   = "relaunching"
	StateReady         = "ready"
	StateStandby       = "standby" // ready and unclaimed
	StateStopping      = "stopping"
	StateFailing       = "failing" // the supervisor decided the launch failed and is tearing it down
	StateFailed        = "failed"
	StateEnded         = "ended"
)

// DocStates is the whole vocabulary.
func DocStates() []string {
	return []string{StateBooting, StateLaunching, StateLaunchPending, StateFirstUI, StateRelaunching, StateReady,
		StateStandby, StateStopping, StateFailing, StateFailed, StateEnded}
}

// TransitionError is a session state change the lifecycle refuses. To is "claim" when a new session would replace a record
// that is still live.
type TransitionError struct {
	cause    error
	From, To string
}

func (e *TransitionError) Error() string {
	from := e.From
	if from == "" {
		from = "no session"
	}
	if e.To == claimTarget {
		return fmt.Sprintf("illegal session transition: a new session cannot replace a live one (state %s)", from)
	}
	return fmt.Sprintf("illegal session transition: %s -> %s", from, e.To)
}

// Unwrap is the table's own refusal, when the table was asked.
func (e *TransitionError) Unwrap() error { return e.cause }

const claimTarget = "claim"

type docChange struct{ from, to string }

// docChanges lists every legal change of `state`, each with the lifecycle events it means. No events: a new name inside
// one phase. A pair that is not here is illegal; failed and ended are never a "from", so a finished session is frozen.
func docChanges() map[docChange][]EventKind {
	out := map[docChange][]EventKind{}
	add := func(to string, events []EventKind, from ...string) {
		for _, f := range from {
			out[docChange{f, to}] = events
		}
	}
	// Inside the launch.
	add(StateLaunching, nil, StateBooting, StateLaunchPending)
	add(StateLaunchPending, nil, StateBooting)
	add(StateFirstUI, nil, StateBooting, StateLaunching, StateLaunchPending)
	for _, ready := range []string{StateReady, StateStandby} {
		add(ready, []EventKind{KindBecameReady}, StateBooting, StateLaunching, StateLaunchPending, StateFirstUI)
	}
	add(StateReady, []EventKind{KindBecameReady}, StateRelaunching)
	// A new app epoch: a relaunch, or a warm claim of a standby.
	add(StateRelaunching, []EventKind{KindRelaunch}, StateReady)
	add(StateLaunching, []EventKind{KindRelaunch}, StateStandby)
	// The ends.
	live := []string{StateBooting, StateLaunching, StateLaunchPending, StateFirstUI, StateRelaunching, StateReady, StateStandby}
	for _, to := range []string{StateStopping, StateFailing} {
		add(to, []EventKind{KindStop}, live...)
	}
	add(StateFailing, nil, StateStopping)
	add(StateStopping, nil, StateFailing)
	add(StateFailed, []EventKind{KindFault}, append(live, StateStopping, StateFailing)...)
	add(StateEnded, []EventKind{KindExited}, live...)
	add(StateEnded, []EventKind{KindFinishedCleanup}, StateStopping, StateFailing)
	return out
}

// Follow takes the record described by f to the document state to and returns the snapshot after it. Every event of the
// change goes through Transition, so the table decides. The same state is no transition (a terminal record may still take
// diagnostics). Anything else the table or the vocabulary does not allow is a *TransitionError.
func Follow(f *LegacyFacts, to string) (model.Snapshot, error) {
	snap, ok, err := SnapshotOf(f)
	if f.State == to && ok {
		return snap, nil
	}
	refused := &TransitionError{From: f.State, To: to}
	if err != nil {
		refused.cause = err
		return model.Snapshot{}, refused
	}
	events, legal := docChanges()[docChange{f.State, to}]
	if !ok || !legal {
		refused.cause = machine.Illegal(PhaseOf(snap.Phase), eventless(to))
		return model.Snapshot{}, refused
	}
	// A record without a supervisor pid is only claimed; whoever reports readiness has started it.
	if snap.Phase == model.PhaseClaimed && len(events) == 1 && events[0] == KindBecameReady {
		events = []EventKind{KindStart, KindBecameReady}
	}
	for _, kind := range events {
		next, _, terr := Transition(snap, sessionEvent(kind, SessionEvent{Session: snap.Session, AppEpoch: snap.AppEpoch}))
		if terr != nil {
			refused.cause = terr
			return model.Snapshot{}, refused
		}
		snap = next
	}
	return snap, nil
}

// eventless names a refused target in the table's error.
type eventless string

func (e eventless) String() string { return "state " + string(e) }

func sessionEvent(kind EventKind, id SessionEvent) Event {
	switch kind {
	case KindStart:
		return Start(id)
	case KindRelaunch:
		return Relaunch(id)
	case KindBecameReady:
		return BecameReady(id)
	case KindStop:
		return Stop(id)
	case KindFault:
		return Fault(id)
	case KindFinishedCleanup:
		return FinishedCleanup(id)
	case KindExited:
		return Exited(id)
	case KindClaim, KindBeginCleanup, KindReset:
	}
	return nil // Transition refuses it
}

// Claimable reports whether state is one a new session's record starts in.
func Claimable(state string) bool { return state == StateBooting || state == StateLaunching }

// Finished reports whether a record in state is of a session that is over: no change of state leaves it (docChanges).
func Finished(state string) bool { return state == StateFailed || state == StateEnded }

// Replace judges a new session (a new id, stored in state to) over the record f describes; f is nil for an empty slot. The
// old session must be over: terminal, or not terminal but gone (its supervisor died, or another boot), which is a Fault
// through the table first.
func Replace(f *LegacyFacts, gone bool, to string) error {
	if !Claimable(to) {
		return &TransitionError{To: to}
	}
	if f == nil || Finished(f.State) {
		return nil
	}
	refused := &TransitionError{From: f.State, To: claimTarget}
	if !gone {
		return refused
	}
	if _, err := Follow(f, StateFailed); err != nil {
		refused.cause = err
		return refused
	}
	return nil
}

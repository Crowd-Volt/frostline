package service

import (
	"errors"
	"testing"
)

func TestCallMachineIllegalTransitions(t *testing.T) {
	states := []CallState{Received, Authenticated, Decoded, Authorized, Queued, Running, Replied, Refused, Cancelled,
		DeadlineExceeded, OutcomeUnknown, Restarting}
	events := []CallEvent{CeAuthenticated, CeDecoded, CeAuthorized, CeQueued, CeStarted, CeFinished, CeRefused,
		CeCancelled, CeDeadline, CeLost, CeDrain}
	legal := 0
	for _, s := range states {
		for _, e := range events {
			to, err := CallMachine().Next(s, e)
			var ill *IllegalTransition
			if _, ok := CallMachine()[s][e]; ok {
				legal++
				if err != nil {
					t.Fatalf("%s on %s: %v", s, e, err)
				}
				continue
			}
			if !errors.As(err, &ill) || to != s {
				t.Fatalf("%s on %s: want an illegal transition that changes nothing, got %s %v", s, e, to, err)
			}
		}
	}
	if legal != 5*5+5 {
		t.Fatalf("legal transitions = %d", legal)
	}
	for _, s := range []CallState{Replied, Refused, Cancelled, DeadlineExceeded, OutcomeUnknown, Restarting} {
		if !s.Terminal() {
			t.Fatalf("%s should be terminal", s)
		}
	}
	// The order cannot be skipped: nothing runs without authorization.
	for _, s := range []CallState{Received, Authenticated, Decoded, Authorized} {
		if _, err := CallMachine().Next(s, CeStarted); err == nil {
			t.Fatalf("%s may start a handler", s)
		}
	}
	// Only a started call can end OutcomeUnknown.
	for s, row := range CallMachine() {
		if row[CeLost] == OutcomeUnknown && s != Running {
			t.Fatalf("%s can end outcome-unknown", s)
		}
	}
}

func TestLifecycleIllegalTransitions(t *testing.T) {
	path := []Event{EvOpened, EvProbed, EvStop, EvDrained}
	s := Starting
	for _, e := range path {
		var err error
		if s, err = Lifecycle().Next(s, e); err != nil {
			t.Fatal(err)
		}
	}
	if s != Stopped {
		t.Fatal(s)
	}
	for _, c := range []struct {
		s State
		e Event
	}{{Starting, EvProbed}, {Ready, EvOpened}, {Draining, EvProbed}, {Stopped, EvOpened}, {Failed, EvOpened},
		{Ready, EvDrained}, {Ready, EvDrainCap}, {Cancelling, EvProbed}, {Cancelling, EvDrainCap}} {
		if _, err := Lifecycle().Next(c.s, c.e); err == nil {
			t.Fatalf("%s on %s accepted", c.s, c.e)
		}
	}
	for _, st := range []State{Starting, Reconciling, Draining, Cancelling, Stopped, Failed} {
		if st.Admits() {
			t.Fatalf("%s admits calls", st)
		}
	}
}

func TestStopIsLegalInEveryLiveState(t *testing.T) {
	for _, st := range []State{Starting, Reconciling, Ready, Degraded, Draining, Cancelling} {
		if _, err := Lifecycle().Next(st, EvStop); err != nil {
			t.Fatalf("SIGTERM in %s is illegal", st)
		}
	}
	// degraded recovers when a later reconcile pass sees every device
	if to, _ := Lifecycle().Next(Degraded, EvProbed); to != Ready {
		t.Fatal(to)
	}
}

// The drain's cap passing is an event of the machine, not a flag beside it: from Cancelling, what registers is cancelled.
func TestTheDrainCapMovesDrainingToCancelling(t *testing.T) {
	path := []Event{EvOpened, EvProbed, EvStop, EvDrainCap, EvStop, EvDrained}
	want := []State{Reconciling, Ready, Draining, Cancelling, Cancelling, Stopped}
	s := Starting
	for i, e := range path {
		var err error
		if s, err = Lifecycle().Next(s, e); err != nil || s != want[i] {
			t.Fatalf("%s: %v %v", e, s, err)
		}
	}
}

// A call that registers after the drain's cap, or after the service is over, is cancelled where it registers.
func TestLateCallsAreCancelledFromTheCapOn(t *testing.T) {
	for st, want := range map[State]bool{Starting: false, Reconciling: false, Ready: false, Degraded: false, Draining: false, Cancelling: true, Stopped: true, Failed: true} {
		if st.cancelsLate() != want {
			t.Errorf("%s: cancelsLate %t", st, st.cancelsLate())
		}
	}
}

package service

// State is the box service's lifecycle state (design §2).
type State string

// The service states.
const (
	Starting    State = "starting"
	Reconciling State = "reconciling"
	Ready       State = "ready"
	Degraded    State = "ready-degraded"
	Draining    State = "draining"
	Cancelling  State = "cancelling" // the drain cap passed: calls in flight are cancelled, and a call that registers now is too
	Stopped     State = "stopped"
	Failed      State = "failed"
)

// Event moves the service machine.
type Event string

// The service events.
const (
	EvOpened        Event = "opened"         // config, state store open, journal replay done
	EvProbed        Event = "probed"         // every device unit answered its probe
	EvProbeDeadline Event = "probe-deadline" // some device did not answer in 10 s
	EvStop          Event = "stop"           // SIGTERM or stop
	EvDrainCap      Event = "drain-cap"      // the drain's time ran out with calls in flight
	EvDrained       Event = "drained"        // in-flight empty, or the exit grace passed
	EvFatal         Event = "fatal"          // state store corrupt, invariant broken
)

type lt = Transition[State, Event]

// Lifecycle is the service machine (design §2, root's rulings 9): a stop is legal in every live state, a degraded
// service recovers when a later reconcile pass sees every device, and Stopped and Failed are terminal.
func Lifecycle() Table[State, Event] {
	return NewTable(
		lt{Starting, EvOpened, Reconciling}, lt{Starting, EvStop, Stopped}, lt{Starting, EvFatal, Failed},
		lt{Reconciling, EvProbed, Ready}, lt{Reconciling, EvProbeDeadline, Degraded}, lt{Reconciling, EvStop, Stopped},
		lt{Reconciling, EvFatal, Failed},
		lt{Ready, EvProbed, Ready}, lt{Ready, EvProbeDeadline, Degraded}, lt{Ready, EvStop, Draining}, lt{Ready, EvFatal, Failed},
		lt{Degraded, EvProbed, Ready}, lt{Degraded, EvProbeDeadline, Degraded}, lt{Degraded, EvStop, Draining},
		lt{Degraded, EvFatal, Failed},
		lt{Draining, EvStop, Draining}, lt{Draining, EvDrainCap, Cancelling}, lt{Draining, EvDrained, Stopped}, lt{Draining, EvFatal, Failed},
		lt{Cancelling, EvStop, Cancelling}, lt{Cancelling, EvDrained, Stopped}, lt{Cancelling, EvFatal, Failed},
	)
}

// cancelsLate says a call that registers in this state is cancelled at once: the drain's cap has passed, or the service is over.
func (s State) cancelsLate() bool { return s == Cancelling || s == Stopped || s == Failed }

// Admits reports whether a service in state s accepts new calls.
func (s State) Admits() bool { return s == Ready || s == Degraded }

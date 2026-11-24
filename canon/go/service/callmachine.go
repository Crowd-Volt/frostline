package service

// CallState is one call's state (design §2). Terminal states have no outgoing transitions.
type CallState string

// The call states.
const (
	Received         CallState = "received"
	Authenticated    CallState = "authenticated"
	Decoded          CallState = "decoded"
	Authorized       CallState = "authorized"
	Queued           CallState = "queued"
	Running          CallState = "running"
	Replied          CallState = "replied"
	Refused          CallState = "refused"
	Cancelled        CallState = "cancelled"
	DeadlineExceeded CallState = "deadline-exceeded"
	OutcomeUnknown   CallState = "outcome-unknown"
	Restarting       CallState = "service-restarting"
)

// CallEvent moves a call's machine.
type CallEvent string

// The call events.
const (
	CeAuthenticated CallEvent = "authenticated" // the kernel peer passed the §3 table
	CeDecoded       CallEvent = "decoded"       // the call frame decoded and its env passed the allowlist
	CeAuthorized    CallEvent = "authorized"    // service/authz allowed it
	CeQueued        CallEvent = "queued"        // admitted to the device queue
	CeStarted       CallEvent = "started"       // the handler started
	CeFinished      CallEvent = "finished"      // the handler returned an exit
	CeRefused       CallEvent = "refused"       // auth, decode, authz or admission said no (nothing ran)
	CeCancelled     CallEvent = "cancelled"     // cancel frame or closed connection, before any effect
	CeDeadline      CallEvent = "deadline"      // the call's deadline passed before any effect
	CeLost          CallEvent = "lost"          // cancel, deadline or drain after the effect may have started (a mutation)
	CeDrain         CallEvent = "drain"         // the service drained while the call had no effect in flight
)

type ct = Transition[CallState, CallEvent]

// CallMachine is the call table. Every state before Running can end refused, cancelled, past its deadline or by a drain; once running, a
// mutation's cancel, deadline or drain after its effect may have started ends OutcomeUnknown (CeLost), anything else ends
// Cancelled, DeadlineExceeded or Restarting. Terminal states have no rows.
func CallMachine() Table[CallState, CallEvent] {
	rows := []ct{
		{Received, CeAuthenticated, Authenticated}, {Authenticated, CeDecoded, Decoded}, {Decoded, CeAuthorized, Authorized},
		{Authorized, CeQueued, Queued}, {Queued, CeStarted, Running},
		{Running, CeFinished, Replied}, {Running, CeLost, OutcomeUnknown}, {Running, CeCancelled, Cancelled},
		{Running, CeDeadline, DeadlineExceeded}, {Running, CeDrain, Restarting},
	}
	for _, s := range []CallState{Received, Authenticated, Decoded, Authorized, Queued} {
		rows = append(rows, ct{s, CeRefused, Refused}, ct{s, CeCancelled, Cancelled}, ct{s, CeDeadline, DeadlineExceeded},
			ct{s, CeDrain, Restarting})
	}
	return NewTable(rows...)
}

// Terminal reports whether no event leaves s.
func (s CallState) Terminal() bool { return len(CallMachine()[s]) == 0 }

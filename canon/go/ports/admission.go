package ports

import (
	"net"
	"os"

	"frostline/domain/principal"
)

// Admission is the transport's half of admitting a connection: who a peer is, from kernel credentials and the box's callers
// policy. api/local implements it; the service sees only this, so it never imports the transport that admitted a caller.
type Admission interface {
	// PeerUID is the kernel's uid for the connection (one getsockopt), read before anything shared is spent on it.
	PeerUID(raw *net.UnixConn) (uint32, error)
	// Current is the policy in force now, as ONE snapshot: every decision of one call that must agree reads the same one.
	Current() (Admitter, error)
}

// Admitter is one snapshot of the box's callers policy and account database.
type Admitter interface {
	// Team reports a team box (a users group is configured): it never depends on reading the group file.
	Team() bool
	// AdmitConn reads the connection's kernel credentials and admits the peer. An error is a refusal (the caller says why in
	// the service log; the peer hears principal.RefusedMessage).
	AdmitConn(raw *net.UnixConn) (principal.Principal, error)
	// AdmitSender admits the process that wrote a call, by the credentials the kernel attached to the call and its pidfd:
	// the connector, or another process the connection was handed to. A call without a pidfd has no sender to admit.
	AdmitSender(pid int32, uid, gid uint32, pidfd *os.File) (principal.Principal, error)
	// Delegate is who a call from p acts as, given the account the call says it is made for (wire Call.ActingFor).
	Delegate(p principal.Principal, actingFor string) (principal.Principal, error)
}

package local

import (
	"errors"
	"fmt"
	"net"
	"os"

	"frostline/api/wire"
	"frostline/domain/principal"
)

// Admission is service.Admission over the kernel's peer credentials: the core runs as one account and admits that account's
// own processes, except the ones that are, or may be, inside a device.
//
// A peer is admitted when, in this order of the checks, all of these hold:
//
//	its uid is the core's uid          (no other account, and not root, is the core's user)
//	no thread has NoNewPrivs           (a device's processes and sandboxed callers cannot gain privileges; a caller that can
//	                                    set the flag has nothing to gain here either)
//	it has not exited (pidfd)          (its pid may already be another process's)
//	it is not in a device's cgroup     (every process of a device tree is untrusted)
//
// There is no mount-namespace row. The core runs inside the user's holder namespace so it sees the device mounts; the user's
// shell, the front and an MCP server run outside it. The core holds no capability there, so it cannot read another
// namespace's /proc/PID/ns links (ptrace_may_access): the row could not tell them from a device. It does not need to. A device
// tree always has NoNewPrivs (the launcher sets it before the tree's first exec, and its Landlock guard needs it) and always
// lives in its launch unit's cgroup; it can clear neither.
//
// A caller /proc hides (hidepid=invisible hides a non-dumpable process, a core step or a supervisor, even from its own account)
// is read by the namespace service instead (WithHidden): the same facts, for exactly the kernel's credentials of the caller.
type Admission struct {
	hidden  Hidden
	account string
	uid     uint32
}

// WithHidden reads the callers hidepid hides from the core (its own non-dumpable processes) through hidden.
func (a *Admission) WithHidden(hidden Hidden) *Admission {
	a.hidden = hidden
	return a
}

// NewAdmission admits the processes of uid (the core's own), named account.
func NewAdmission(uid uint32, account string) *Admission {
	return &Admission{uid: uid, account: account}
}

// PeerUID is the kernel's uid for the connection.
func (a *Admission) PeerUID(raw *net.UnixConn) (uint32, error) { return PeerUID(raw) }

// AdmitConn admits the connecting process.
func (a *Admission) AdmitConn(raw *net.UnixConn) (principal.Principal, error) {
	peer, err := readPeer(raw, a.hidden)
	if err != nil {
		return principal.Principal{}, err
	}
	return a.Admit(peer)
}

// AdmitSender admits the process that wrote a call.
func (a *Admission) AdmitSender(pid int32, uid, gid uint32, pidfd *os.File) (principal.Principal, error) {
	peer, err := InspectSender(&wire.Sender{Pidfd: pidfd, PID: pid, UID: uid, GID: gid}, a.hidden)
	if err != nil {
		return principal.Principal{}, err
	}
	return a.Admit(peer)
}

// Refusal is a connection the admission refuses. Message is what the front prints; the exit status is principal.RefusedExit.
type Refusal struct {
	Reason  string // for the core's log
	Message string
}

func (r *Refusal) Error() string { return r.Reason }

// Admit applies the table above to a peer.
func (a *Admission) Admit(p Peer) (principal.Principal, error) {
	deny := func(reason string) (principal.Principal, error) {
		return principal.Principal{}, &Refusal{Reason: reason, Message: principal.RefusedMessage}
	}
	switch {
	case p.UID != a.uid:
		return deny(fmt.Sprintf("uid %d pid %d is not the core's account (uid %d)", p.UID, p.PID, a.uid))
	case p.NoNewPrivs:
		return deny(fmt.Sprintf("uid %d pid %d has NoNewPrivs set", p.UID, p.PID))
	case !p.Alive:
		return deny(fmt.Sprintf("uid %d pid %d exited before it was authenticated", p.UID, p.PID))
	case p.DeviceCgroup:
		return deny(fmt.Sprintf("pid %d runs inside a device unit or keeps a device's conditions", p.PID))
	}
	if a.account == "" {
		return principal.Principal{}, errors.New("admission has no account name")
	}
	return principal.Principal{UID: p.UID, GID: p.GID, PID: p.PID, Account: a.account}, nil
}

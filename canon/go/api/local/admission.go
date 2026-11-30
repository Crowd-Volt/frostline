package local

import (
	"net"
	"os"

	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/ports"
)

// Admission is service.Admission over the kernel's peer credentials, the box's callers policy and its account database.
type Admission struct {
	policies PolicySource
	accounts Accounts
}

// NewAdmission admits connections by the policy source's current policy, resolving accounts through accounts.
func NewAdmission(policies PolicySource, accounts Accounts) *Admission {
	return &Admission{policies: policies, accounts: accounts}
}

// PeerUID is the kernel's uid for the connection.
func (a *Admission) PeerUID(raw *net.UnixConn) (uint32, error) { return PeerUID(raw) }

// Current is the policy in force now, as one snapshot.
func (a *Admission) Current() (ports.Admitter, error) {
	pol, err := a.policies.Current()
	if err != nil {
		return nil, err
	}
	return snapshot{pol: pol, accounts: a.accounts}, nil
}

// snapshot is one reading of the policy.
type snapshot struct {
	accounts Accounts
	pol      Policy
}

func (s snapshot) Team() bool { return s.pol.UsersGID != nil }

func (s snapshot) AdmitConn(raw *net.UnixConn) (principal.Principal, error) {
	peer, err := ReadPeer(raw)
	if err != nil {
		return principal.Principal{}, err
	}
	return s.pol.Admit(peer, s.accounts)
}

func (s snapshot) AdmitSender(pid int32, uid, gid uint32, pidfd *os.File) (principal.Principal, error) {
	peer, err := InspectSender(&wire.Sender{Pidfd: pidfd, PID: pid, UID: uid, GID: gid})
	if err != nil {
		return principal.Principal{}, err
	}
	return s.pol.Admit(peer, s.accounts)
}

func (s snapshot) Delegate(p principal.Principal, actingFor string) (principal.Principal, error) {
	return s.pol.Delegate(p, actingFor, s.accounts)
}

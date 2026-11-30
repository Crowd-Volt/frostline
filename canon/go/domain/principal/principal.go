// Package principal is who a connected caller is once the box has admitted it: the vocabulary the service decides every call
// by, and that the transport (api/local) produces from kernel credentials and the box's callers policy. It holds no I/O, so
// the service layer depends on it and not on the transport that admitted the caller.
package principal

// Role is how a connected principal was admitted.
type Role string

// The roles.
const (
	RoleRoot    Role = "root"    // uid 0: single-user semantics
	RoleService Role = "service" // the service user itself (bin/frostline run as the service account)
	RoleAdmin   Role = "admin"   // the recorded installing admin (sudoers: ADMIN ALL=(svc) NOPASSWD: bin/frostline)
	RoleMember  Role = "member"  // a member of frostline-users on a team box
)

// Principal is a connected, admitted caller. Account is the peer uid's account name; it replaces SUDO_USER. A request never
// carries identity.
type Principal struct {
	Account string
	Role    Role
	Groups  []uint32
	UID     uint32
	GID     uint32
	PID     int32
	// Delegated marks a call the service account made for Account (wire Call.ActingFor): UID, GID, Groups and PID are the
	// service's, Account and Role are the account's.
	Delegated bool
}

// RefusedExit is the exit status of a refused connection.
const RefusedExit = 125

// RefusedMessage is the line a refused caller sees (today sudo -n printed "sudo: a password is required" and exited 1).
const RefusedMessage = "frostline: this account may not use Frostline on this box. An admin adds people with " +
	"`sudo usermod -aG frostline-users NAME`; the new member then logs in again."

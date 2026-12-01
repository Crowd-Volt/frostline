// Package principal is who a connected caller is once the core has admitted it: the vocabulary the service decides every call
// by, and that the transport (api/local) produces from kernel credentials. It holds no I/O, so the service layer depends on it
// and not on the transport that admitted the caller.
//
// The core runs as one account and admits only that account's own processes, so a principal carries no role: every admitted
// caller is the core's user.
package principal

// Principal is a connected, admitted caller. Account is the peer uid's account name. A request never carries identity.
type Principal struct {
	Account string
	UID     uint32
	GID     uint32
	PID     int32
}

// RefusedExit is the exit status of a refused connection.
const RefusedExit = 125

// RefusedMessage is the line a refused caller sees.
const RefusedMessage = "frostline: this process may not use Frostline. Only the account that runs the core may, and not from " +
	"inside a device or a sandbox that cannot gain privileges."

package ports

import (
	"context"
	"encoding/json"
	"errors"

	"frostline/domain/limits"
	"frostline/domain/model"
	"frostline/domain/status"
)

// HostSteps is the device runtime's own records, read as the caller, for the read verbs the core serves (status, stats, wait):
// what the core does not read itself because only the runtime knows how (the guest's frames, the shared cache, the background
// job, the run's processes). Each call is one step and answers the JSON object it printed; a step that refuses answers
// *StopFailure with the refusal as the CLI made it.
type HostSteps interface {
	Step(ctx context.Context, t StopTarget, phase string, flags ...string) (map[string]json.RawMessage, error)
}

// ErrStatusOwner means the named caller does not own the selected run.
var ErrStatusOwner = errors.New("device status is private to its owner")

// StatusSession is the host-owned portion of a session as status reads it. The run owner is read from the matching run's owner
// record, never a field in session.json.
type StatusSession struct {
	ID      string `json:"id"`
	Run     string `json:"run"`
	Device  string `json:"device"`
	State   string `json:"state"`
	BootID  string `json:"boot_id"`
	Variant string `json:"variant"`
	Owner   string `json:"-"`
	Raw     []byte `json:"-"` // the record as read, for the status domain's own decoding
	PID     int    `json:"supervisor_pid"`
}

// RunLimitsResult is a run's limit rows, and whether the read was partial (more folder entries, subfolders or logs than one call
// looks at, more new log bytes than it reads, or the call's deadline): the next call goes on from there. Partial is about the
// run's own logs; GuestPartial about the guest's.
type RunLimitsResult struct {
	Rows         []limits.Row
	Partial      bool
	GuestPartial bool
}

// StatusHost is what status reads of the host: the selected session and its run owner, the supervisor's /proc entry, the bounds
// the run hit, the kit's release and whether a caller's locale is installed.
type StatusHost interface {
	// Session is the session of a device ("solo" is the solo one) for an account ("" for the service). An absent session wraps
	// os.ErrNotExist; another member's run is ErrStatusOwner.
	Session(ctx context.Context, device, account string) (StatusSession, error)
	// Liveness is the supervisor's /proc entry and the boot's id.
	Liveness(pid int, id string) status.Liveness
	// Limits reads the bounds the run hit.
	Limits(ctx context.Context, run string, appRun, frames model.GuestPath) (RunLimitsResult, error)
	// Kit is the kit's release, nil when it names none.
	Kit() *string
}

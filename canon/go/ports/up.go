package ports

import (
	"context"
	"encoding/json"
	"io"
)

// LaunchIn is one `up` or `relaunch` as the host steps are asked for it: the call's arguments as the canonical command line
// the Python grammar parses (the owner's --force taken out: it is the step's own flag), the registry app a member's uploaded
// folder was installed as, and the launch secrets (the step reads them from its standard input, once).
type LaunchIn struct {
	Secrets io.Reader
	AppPath string
	Argv    []string
}

// LaunchStarted is what the host answers once a launch's supervisor runs. Reply is the whole answer when the launch ended
// there: a standby claimed, the app already running, or a launch asked not to wait. Else Carry is what the wait and Finish
// need, and the fields beside it are what the wait itself reads of it.
type LaunchStarted struct {
	Reply   StopAnswer
	Session string
	Carry   json.RawMessage
	WaitS   float64
	Pid     int
	Standby bool
}

// DeviceLauncher is the host's part of `up` and `relaunch`: what only the host can do (the device's locks and capacity, the
// app's staging, the supervisor's start, the runner's request). The verb decides, installs an uploaded app, waits for the
// launch and answers; each call is one step, run as the caller. A step that fails answers *StopFailure.
type DeviceLauncher interface {
	// Check is the device check the CLI makes before any command (the caller's own device, a slot another may claim): nothing
	// has changed when it refuses.
	Check(ctx context.Context, t StopTarget, in *LaunchIn) error
	// Launch configures, reserves and stages the launch and starts its supervisor.
	Launch(ctx context.Context, t StopTarget, in *LaunchIn) (LaunchStarted, error)
	// Finish is the answer of a launch that was waited for: whether its supervisor still ran when the wait ended and the
	// reads that wait ignored. It answers `up`, or answers with the failure of the launch.
	Finish(ctx context.Context, t StopTarget, in *LaunchIn, carry json.RawMessage, running bool, transient map[string]int) (StopAnswer, error)
	// Relaunch restarts the app of the live session: the runner's request, the wait for the new generation, the record settled.
	Relaunch(ctx context.Context, t StopTarget, in *LaunchIn) (StopAnswer, error)
}

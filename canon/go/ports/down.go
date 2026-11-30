package ports

import (
	"context"
	"encoding/json"
	"errors"
)

// ErrClaimBusy is the answer of a stop that waited for a warm claim of the standby on the device and was still held off.
var ErrClaimBusy = errors.New("a warm claim of the standby on this device is in progress")

// StopTarget is the device a stop step runs on and who it runs as: the caller's account ("" for the service) and the
// environment the caller's call carried.
type StopTarget struct {
	Env     map[string]string
	Device  string // "" is the solo device
	Account string
	Force   bool // an admin's --all stops every device of the box, others' too: the step is told it may (the owner gate)
	// RunOwnerOnly is a Code Mode call's mark: the CLI rechecks that the run it reads is the caller's own.
	RunOwnerOnly bool
}

// StopWords are the words of one `down` the host steps judge by.
type StopWords struct {
	StartedBefore *float64
	Session       string
	Why           string
	Timeout       float64
	Unclaimed     bool
	NoRefill      bool
	Wait          bool
}

// StopBegin is what the host did before the stop: the pool's cancel (its epoch) and whether the session is a developer overlay.
type StopBegin struct {
	PoolEpoch *int
	Overlay   bool
}

// StopAsk is the stop asked of one session. Changed is set when the device's record is no longer the session asked (Current
// is the one it holds now); By is the stop record the session keeps as `stop_by`.
type StopAsk struct {
	Current      string
	By           json.RawMessage
	ExecsStopped json.RawMessage
	Audio        json.RawMessage
	Changed      bool
	AliveAtDown  bool
}

// StopFinish is what the host needs to finish a stop once the supervisor is gone. It carries no session record and no
// scope: the step reads the record from the store by the session's id, and takes who may be stopped from the caller it runs as.
type StopFinish struct {
	PoolEpoch   *int
	Execs       json.RawMessage
	Audio       json.RawMessage
	Started     float64
	Deadline    float64
	AliveAtDown bool
}

// StopAnswer is a step's answer, as the JSON object `down` answers with.
type StopAnswer map[string]json.RawMessage

// AllEnd is what `down --all` asks of the host after its devices were stopped: the processes of their launches and the
// devices still live among those it meant. Whether anyone else's leftover is named too is the step's own call, from the
// caller it runs as.
type AllEnd struct {
	Prefixes []string
	Meant    [][2]string // (device, session)
	Timeout  float64
	Wait     bool
}

// AllEnded is the host's answer to AllEnd.
type AllEnded struct {
	Freed   json.RawMessage
	Left    json.RawMessage // the processes left: a list of {pid, comm, prefix, age_s}
	Live    []string
	Others  json.RawMessage // what others left over: a list of {prefix, pids, count, names, oldest_s}
	Waited  float64
	Settled bool
}

// DeviceStopper is the host's part of `down`: what only the host can do (the pool, the background build, the execs, the
// launch's processes and mounts). The verb decides and orders them; each call is one step, run as the caller. A step that
// fails answers *StopFailure.
type DeviceStopper interface {
	// Begin cancels the pool's refills of the device under its lock and thaws or releases the background build.
	Begin(ctx context.Context, t StopTarget, w StopWords) (StopBegin, error)
	// Refuse notes in the session's run folder that a stop meant for another session was refused.
	Refuse(ctx context.Context, t StopTarget, w StopWords, message string) error
	// Ask stops the session's execs, keeps its audio, asks its standby to tear down and writes the stop file.
	Ask(ctx context.Context, t StopTarget, w StopWords, sid string) (StopAsk, error)
	// Reap is the ended session with no supervisor: its execs, processes and mounts. It answers `down`.
	Reap(ctx context.Context, t StopTarget, w StopWords, sid string) (StopAnswer, error)
	// Finish is everything after the supervisor is gone. It answers `down`.
	Finish(ctx context.Context, t StopTarget, w StopWords, sid string, in *StopFinish) (StopAnswer, error)
	// End starts the background build's hold, after a stop that did not end in a developer overlay.
	End(ctx context.Context, t StopTarget) error
	// AllBegin withdraws the pool's refills of the devices the caller may stop (a member's own, every account's for an admin or the
	// service: the step decides from the caller it runs as) and answers what it withdrew.
	AllBegin(ctx context.Context, t StopTarget) (json.RawMessage, error)
	// AllEnd waits (when asked) until the launches are gone, then reports what is left and frees the shared roots no launch uses.
	AllEnd(ctx context.Context, t StopTarget, in AllEnd) (AllEnded, error)
}

// StopFailure is a step the host refused: its class and words, with the other fields it answered with.
type StopFailure struct {
	Fields  map[string]json.RawMessage
	Class   string
	Message string
}

func (e *StopFailure) Error() string { return e.Class + ": " + e.Message }

package ports

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
)

// ErrClaimBusy is the answer of a stop that waited for a warm claim of the standby on the device and was still held off.
var ErrClaimBusy = errors.New("a warm claim of the standby on this device is in progress")

// StopSpec is one `down` as the runtime judges it: which session is meant, why, and how long it may take.
type StopSpec struct {
	StartedBefore *float64
	Session       string
	Why           string
	Timeout       float64
	// Caller is the process that asked for the stop as the kernel named it when it connected (SO_PEERCRED): the one the stop
	// record names. A zero PID is a stop the core makes itself.
	Caller    StopCaller
	Unclaimed bool
	NoRefill  bool
	Wait      bool
}

// StopCaller is the process that asked for a stop and its account.
type StopCaller struct {
	PID int32
	UID uint32
}

// StopBegin is what the host did before the stop: the pool's cancel (its epoch) and whether the session is a developer overlay.
type StopBegin struct {
	PoolEpoch *int
	Overlay   bool
}

// AllBegun is what `down --all`'s first step did: the devices whose refill request it removed (a JSON list of names), and the
// devices it had to leave as they were, each with why. The verb stops the other devices anyway and answers the call as failed.
type AllBegun struct {
	Withdrawn   json.RawMessage
	Unwithdrawn []Unwithdrawn
}

// Unwithdrawn is a device whose pending refill `down --all` could not withdraw: Why is plain words for the answer.
type Unwithdrawn struct {
	Device string `json:"device"`
	Why    string `json:"why"`
}

// StopAsk is the stop asked of one session. Changed is set when the device's record is no longer the session asked (Current
// is the one it holds now); By is the stop record the session keeps as `stop_by`. Again is set when the session was
// ending already (an earlier stop): AliveAtDown then says nothing about the app.
type StopAsk struct {
	Current      string
	By           json.RawMessage
	ExecsStopped json.RawMessage
	Audio        json.RawMessage
	Changed      bool
	AliveAtDown  bool
	Again        bool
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
	Again       bool // the StopAsk's
}

// StopAnswer is a step's answer as the JSON object it printed (the steps that are not yet runtime phases answer with it).
type StopAnswer map[string]json.RawMessage

// Resource is something a stop left behind: a kind of leftover (a runtime process, a private mount, an exec) and what names it.
type Resource struct {
	Count *int   `json:"count,omitempty"`
	PID   *int   `json:"pid,omitempty"`
	Kind  string `json:"kind"`
}

// Teardown is what a stop ended in. The fields are what the verb decides by; Report is the whole of what the runtime reported
// (they are read from it), and what the verb forwards as the answer.
type Teardown struct {
	Session   string
	State     string
	Report    Report
	Remaining []Resource // what outlived the stop, as data
	OK        bool
	Already   bool
}

// UnmarshalJSON reads a teardown from the object the runtime printed.
func (t *Teardown) UnmarshalJSON(data []byte) error {
	var report Report
	if err := json.Unmarshal(data, &report); err != nil {
		return err
	}
	*t = Teardown{Report: report}
	for key, into := range map[string]any{"ok": &t.OK, "session": &t.Session, "state": &t.State, "already": &t.Already, "remaining_resources": &t.Remaining} {
		if raw, ok := report[key]; ok {
			if err := json.Unmarshal(raw, into); err != nil {
				return fmt.Errorf("the teardown's %s is not as expected: %w", key, err)
			}
		}
	}
	return nil
}

// Stopper is the host's part of `down`: what only the host can do (the pool, the background build, the execs, the launch's
// processes and mounts). The verb decides and orders them; each call is one request, run as the caller. A request that fails
// answers *StopFailure. The core does all of it itself (adapters/hostfacts.Stopper); what follows a clean stop's answer is a RuntimeJobs job.
type Stopper interface {
	// Begin cancels the pool's refills of the device under its lock and thaws or releases the background build.
	Begin(ctx context.Context, as RunAs, w StopSpec) (StopBegin, error)
	// End starts the background build's hold, after a stop that did not end in a developer overlay.
	End(ctx context.Context, as RunAs) error
	// Refuse notes in the session's run folder that a stop meant for another session was refused.
	Refuse(ctx context.Context, as RunAs, w StopSpec, message string) error
	// Ask stops the session's execs, keeps its audio, asks its standby to tear down and writes the stop file.
	Ask(ctx context.Context, as RunAs, w StopSpec, sid string) (StopAsk, error)
	// Reap is the ended session with no supervisor: its execs, processes and mounts. It answers `down`.
	Reap(ctx context.Context, as RunAs, w StopSpec, sid string) (Teardown, error)
	// Finish is everything after the supervisor is gone. It answers `down`.
	Finish(ctx context.Context, as RunAs, w StopSpec, sid string, in *StopFinish) (Teardown, error)
	// AllBegin is `down --all`'s first step: it withdraws every pending refill of the account's devices under each one's pool lock
	// and answers the devices it withdrew and the ones it could not (their lock could not be opened, or stayed held).
	AllBegin(ctx context.Context, as RunAs) (AllBegun, error)
	// ReleaseStable is `down --all`'s last step: it releases the shared stable roots no launch uses and answers the targets.
	ReleaseStable(ctx context.Context, as RunAs) json.RawMessage
}

// Job is a runtime job the core starts and does not wait for: a detached process of the runtime's CLI, its output appended to the
// job log (AGENT/bgjobs.log, never the shared-cache worker's bgcache.log). The job's body stays the runtime's; the core decides
// when it runs.
type Job string

// JobAfterDown is `frostline _cache-kick --after-down`: after a foreground stop that ended clean, outside a developer overlay, the
// recordings an order-record pass left pending are noted as due.
const JobAfterDown Job = "after-down"

// JobRetention is `frostline _cache-kick --retention`: the records' retention pass, started when one is due after a launch or a stop and
// no phone starts beside it. It also asks for the shared cache that a phone started with `--no-wait` runs without: that `up` had answered
// before anybody could know.
const JobRetention Job = "retention"

// JobCacheBuild is `frostline _cache-kick --build`: the shared-cache build of the runtime's own Settings, which `wait --for
// cache-ready` starts when it finds no cache, no build and no failed one (a first launch that did not run left none).
const JobCacheBuild Job = "cache-build"

// JobOrderDue is `frostline _cache-kick --order-due`: a hidden load-order recording whose noted time has come (AGENT/bgcache.due)
// starts if no device was used lately; else the job notes a later time.
const JobOrderDue Job = "order-due"

// DueStarter starts the hidden load-order recordings whose noted time has come (JobOrderDue) and the retention pass that was asked for
// (JobRetention). The core asks it once a minute, on a tick it has anyway (HostWork): both wait for a pause, and no process runs and no lock
// is held for that wait.
type DueStarter interface {
	StartDue(ctx context.Context)
}

// HostWork is what a host keeps doing while the core serves, started with it on its context. Start must not block. The host calls EACH
// (nil: nothing) about once a minute.
type HostWork interface {
	Start(ctx context.Context, each func(ctx context.Context))
}

// AfterLaunch is what follows a launch's answer: it asks for the records' retention pass (JobRetention), which starts later, when no phone
// starts beside it.
type AfterLaunch interface {
	AfterUp(ctx context.Context, as RunAs)
}

// Started is a job the launcher started: its process, and Exited, closed once it has ended and been reaped.
type Started struct {
	Exited <-chan struct{}
	PID    int
}

// RuntimeJobs is the one launcher of the runtime's jobs (L5).
type RuntimeJobs interface {
	// Start starts job as the caller, in its own session, and answers once it runs; it never waits for the job. ctx bounds the start.
	Start(ctx context.Context, as RunAs, job Job) (Started, error)
}

// StopFailure is a step the host refused: its class and words, with the other fields it answered with.
type StopFailure struct {
	Fields  map[string]json.RawMessage
	Class   string
	Message string
}

func (e *StopFailure) Error() string { return e.Class + ": " + e.Message }

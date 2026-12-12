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

// StopTail is what a stop's tail is told of its teardown: which phase it follows ("reap" or "finish"), whether the teardown
// ended clean, whether the app was alive when the stop was asked, and the pool epoch the begin read.
type StopTail struct {
	PoolEpoch   *int
	After       string
	OK          bool
	AliveAtDown bool
}

// StopAnswer is a step's answer as the JSON object it printed (the steps that are not yet runtime phases answer with it).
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
// answers *StopFailure. The core does the begin, the refusal, the ask and the end itself (adapters/hostfacts.Stopper); the rest are RuntimeStops.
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
	RuntimeStops
}

// RuntimeStops are the phases of a stop the device runtime still does.
type RuntimeStops interface {
	// Tail is what follows a reap's or a finish's teardown (its doctor report, the learned services, the first-touch tracer's
	// abort, the order-record kick and the warm pool's refill request): the fields it adds to the answer. Advisory: what fails
	// in it is said in its field and never fails the stop.
	Tail(ctx context.Context, as RunAs, w StopSpec, sid string, in StopTail) (map[string]json.RawMessage, error)
	// AllBegin withdraws the pool's refills of the devices the caller may stop (a member's own, every account's for an admin or the
	// service: the runtime decides from the caller it runs as) and answers what it withdrew.
	AllBegin(ctx context.Context, as RunAs) (json.RawMessage, error)
	// AllEnd waits (when asked) until the launches are gone, then reports what is left and frees the shared roots no launch uses.
	AllEnd(ctx context.Context, as RunAs, in AllEnd) (AllEnded, error)
}

// StopFailure is a step the host refused: its class and words, with the other fields it answered with.
type StopFailure struct {
	Fields  map[string]json.RawMessage
	Class   string
	Message string
}

func (e *StopFailure) Error() string { return e.Class + ": " + e.Message }

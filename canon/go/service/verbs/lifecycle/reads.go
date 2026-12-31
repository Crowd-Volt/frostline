package lifecycleverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"maps"
	"math"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/capability"
	"frostline/domain/lifecycle"
	"frostline/domain/load"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/service"
)

// Reads are the host facts the read verbs of the family (apps, devices, ps) answer from. The core wires them (adapters/
// hostfacts and the state store); tests replace them.
type Reads struct { //nolint:govet // fields grouped by what they read, not by pointer alignment
	// ProcessAge is how long a process has run, 0 when nobody knows (nil: a host that does not say).
	ProcessAge func(pid int32) time.Duration
	// Born is when this service began (zero: nobody says).
	Born     time.Time
	BgFrozen func() *lifecycle.BgPause
	Procs    func(ctx context.Context, scope lifecycle.ProcScope) ([]lifecycle.DeviceProc, error)
	Profiles func() ([]status.Profile, error)
	Types    func() ([]lifecycle.DeviceType, error)
	// Runtimes are the kit's iOS runtimes and which this state derived, for `up --runtime`; nil: none read, so --runtime is refused.
	Runtimes func() ([]lifecycle.Runtime, error)
	Apps     func() ([]lifecycle.App, error)
	Judge    func() service.Judge
	Now      func() time.Time
	HostCPUs func() []int
	Forwards func(device string) []lifecycle.Forward
	Sessions func(ctx context.Context) (map[string]json.RawMessage, error)
	// Live is Sessions without the records that are over (nil: Sessions, for a reader that skips those itself).
	Live func(ctx context.Context) (map[string]json.RawMessage, error)
	// Changed is closed at the next change to the session record at key: a wait on one reads it again then, not on a timer.
	Changed func(key string) <-chan struct{}
	// State is the device runtime's read-only records (status, stats, wait and doctor); StatusHost the host's status facts.
	State      ports.Reader
	StatusHost ports.StatusHost
	Marks      func(c *service.Request) status.Marks
	AgentRoot  string
	AppsDir    string
	// TrustedRoots lists the development roots a device trusts on its later launches (`device trust`), as status shows them.
	TrustedRoots func(device string) []lifecycle.TrustedRoot
	// Capture is the device's motion capture state (the observe family's: `motion status` was its verb), as status shows it; nil: none.
	Capture func(ctx context.Context, c *service.Request) json.RawMessage
	// WebGL keeps each app's saved WebGL setting, which `up` saves and status and `app list` show (nil: none kept).
	WebGL ports.WebGLSettings
	// Usage is a device's use of the host (cpu, memory, time up) for its `device list` row; nil: none shown.
	Usage func(of lifecycle.UsageOf, now time.Time) *lifecycle.DeviceUsage
	// Posture is how the phone whose frames folder that is, is folded: closed, half or open, "" when nothing says so. Nil: nobody can tell.
	Posture func(ctx context.Context, frames model.GuestPath) string
	// Box is this box's facts for the capability check (`--requires`); nil: none read, so a capability that needs one is partial.
	Box func() capability.Box
	// AppSeen keeps when each registry app was last launched and last shown as unused (unused.go); nil: neither is kept, so an
	// app is shown as unused but never removed as one.
	AppSeen ports.AppSeen
	// Paused says whether `device pause` stopped the device's processes, for its `status` and `device list` mark; nil: no
	// pauser, so nothing is marked. An unreadable unit is not paused.
	Paused func(ctx context.Context, device string) bool
	// Sleeping is a device that sleeps between calls (`up --sleep-idle`) and whether it sleeps now, for the same two marks; ok false: it
	// never does. An error is a device whose record cannot be read for this: it does not sleep, whatever its up said. Nil: no device does.
	Sleeping func(ctx context.Context, device string) (state ports.SleepState, ok bool, err error)
	// Slept says that device slept within its last measured minute or sleeps now, for the load; nil: no device does.
	Slept func(ctx context.Context, device string) bool
	// AppEnded says that a device's app ended while its session stayed up, with the supervisor's account of it, for `wait --for ready`
	// (the observe family's); nil: nobody can tell.
	AppEnded func(ctx context.Context, device string) (record json.RawMessage, ended bool)
	// Locked says `device lock` holds the device's app out of sight, for its `device list` mark; nil: nothing is marked.
	Locked func(ctx context.Context, device string) bool
	// DisplayHeld says that the device's display draws nothing and could not be started again, for its `status`, its `device list` row and
	// `wait --for ready`; nil: nobody can tell.
	DisplayHeld func(ctx context.Context, device string) bool
	// Pool is the warm pool's decision for a caller's environment (hostfacts Stopper.PoolDecision, what that caller's next down
	// would use), as doctor shows it; nil: no row.
	Pool func(env map[string]string) lifecycle.PoolDecision
	// ServeWarning is what this account's serve warns about the address it listens on (a private address can be a cloud VM's
	// public address's 1:1 NAT target), as doctor shows it; "" or nil: no row.
	ServeWarning func() string
	// CutInstall says that the last install of a kit stopped before its end, and the command that finishes it, as doctor shows it; "" or
	// nil: no row.
	CutInstall func() (saw, fix string)
	// Logs opens a log of a run, for the display's word about its glass, as doctor shows it; nil: no row.
	Logs RunLogs
	// Load samples the box and the given launch units for doctor's load readout (ports.LoadSampler); nil: no readout.
	Load func(ctx context.Context, units []load.Unit) (load.Sample, error)
	// LoadNow is Load with no window (ports.LoadSampler); nil: only Load.
	LoadNow func(ctx context.Context, units []load.Unit) (load.Sample, error)
	// Most is how many devices the account may have up on this box, for `_admit` and `device list` (ports.DeviceCounter); nil: no count.
	Most func() load.Most
	// Price is the cost model's prediction for one active device of an app (ports.AppPricer); nil: the prior.
	Price func(ctx context.Context, key load.Key) load.Prediction
	// atStart is the host's own work the lifecycle family starts with the core (ports.HostWork.Start); nil: none.
	atStart    func(ctx context.Context, each func(ctx context.Context))
	ServiceUID uint32
}

// RunLogs is the part of ports.LogHost that doctor reads.
type RunLogs interface {
	Open(ctx context.Context, dir model.GuestPath, name string) (ports.LogFile, error)
}

// bgDevice is the runtime's own background device: the shared-cache build and its order passes; lsDevice its LaunchServices
// prep. Both are internal: neither is the caller's, and the core's device cap counts neither (frostline_core._holders).
const (
	bgDevice = "bgcache"
	lsDevice = "bgls"
)

const (
	// longestWait is how long a command may have run before it asked: one that is older did something else first.
	longestWait = time.Hour
	// startsWithin is how long this service may need until it answers: a command that began later had the answer at once.
	startsWithin = 30 * time.Second
)

// typed is when the person began to wait for what c asks, which this service has had since started: when they typed the command. A
// service that was not running yet (the machine was just switched on) got the call seconds later. A caller that serves others, and a host
// that does not say, begin with the call. So does a command that began when this service was there: its age may be another's, since the
// last command of `bash -c "build && frostline up"` runs in the shell's own process.
func (r *Reads) typed(c *service.Request, started time.Time) time.Time {
	if r.ProcessAge == nil || c.Origin.Restricted() {
		return started
	}
	if typed := r.now().Add(-r.ProcessAge(c.Principal.PID)); typed.Before(started) && started.Sub(typed) < longestWait && typed.Before(r.Born.Add(startsWithin)) {
		return typed
	}
	return started
}

func (r *Reads) now() time.Time {
	if r.Now != nil {
		return r.Now()
	}
	return time.Now()
}

// round1 is Python's round(x, 1).
func round1(x float64) float64 { return math.Round(x*10) / 10 }

// headFirst is res as JSON with the keys of head, those it has, before the others.
func headFirst(res map[string]any, head []string) ([]byte, error) {
	rest, out := maps.Clone(res), []byte("{")
	for _, key := range head {
		value, has := rest[key]
		if !has {
			continue
		}
		raw, err := json.Marshal(value)
		if err != nil {
			return nil, fmt.Errorf("encode %s: %w", key, err)
		}
		out = append(append(append(out, strconv.Quote(key)+":"...), raw...), ',')
		delete(rest, key)
	}
	raw, err := json.Marshal(rest)
	if err != nil {
		return nil, fmt.Errorf("encode the rest: %w", err)
	}
	return append(out, raw[1:]...), nil
}

// reply writes a read verb's answer as frostline_core.emit does: the result with cmd and ms, as JSON, as the typed reply, or
// as the human lines.
func (r *Reads) reply(c *service.Request, cmd string, started time.Time, res map[string]any, human func(status.Marks) []string) (service.Reply, error) {
	settleNext(res, string(c.Device))
	checkNext(res)
	res["cmd"] = cmd
	res["ms"] = round1(float64(r.now().Sub(started).Microseconds()) / 1000)
	body, err := json.Marshal(res)
	if err == nil && res["starts"] == false {
		body, err = headFirst(res, addHead)
	}
	if err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "could not encode "+cmd)
	}
	if c.Reply == wire.ReplyTyped {
		if len(body) > wire.MaxFrame-4096 {
			return service.Reply{}, failure(wire.CodeEvidenceUnavailable, "the "+cmd+" result exceeds the typed reply limit")
		}
		return service.Reply{Started: true, Result: body}, nil
	}
	text := string(body)
	if c.Output != wire.OutputJSON {
		marks := status.UnicodeMarks
		if r.Marks != nil {
			marks = r.Marks(c)
		}
		text = strings.Join(human(marks), "\n")
	}
	if text != "" {
		if _, err := fmt.Fprintln(c.Stdout, text); err != nil {
			return service.Reply{}, failure(wire.CodeDeviceFailure, "could not write "+cmd)
		}
	}
	return service.Reply{Started: true}, nil
}

// failure is a read that could not be answered, nothing changed: the pipeline answers it with the standard exit of its code.
func failure(code wire.Code, message string) *service.Failure { return service.FailCode(code, message) }

// stored is one session record with the facts every read verb needs from it.
type stored struct {
	key   string
	doc   map[string]any
	rec   service.SessionRecord
	alive bool
}

func str(m map[string]any, k string) string {
	s, _ := m[k].(string)
	return s
}

// load reads every stored session and judges its supervisor (frostline_core.stored_sessions and supervisor_alive).
func (r *Reads) load(ctx context.Context) ([]*stored, error) { return r.loadFrom(ctx, r.Sessions) }

// loadLive is load for a reader that passes over the records that are ended or failed.
func (r *Reads) loadLive(ctx context.Context) ([]*stored, error) {
	if r.Live == nil {
		return r.load(ctx)
	}
	return r.loadFrom(ctx, r.Live)
}

func (r *Reads) loadFrom(ctx context.Context, sessions func(context.Context) (map[string]json.RawMessage, error)) ([]*stored, error) {
	docs, err := sessions(ctx)
	if err != nil {
		return nil, err
	}
	judge := r.Judge()
	keys := make([]string, 0, len(docs))
	for k := range docs {
		keys = append(keys, k)
	}
	slices.Sort(keys)
	var out []*stored
	for _, k := range keys {
		var doc map[string]any
		var rec service.SessionRecord
		if json.Unmarshal(docs[k], &doc) != nil || json.Unmarshal(docs[k], &rec) != nil || doc == nil {
			continue
		}
		out = append(out, &stored{key: k, doc: doc, rec: rec,
			alive: rec.SupervisorPID > 0 && judge.Judge(&rec) == service.Alive})
	}
	return out, nil
}

func (s *stored) device() string {
	if d := str(s.doc, "device"); d != "" {
		return d
	}
	if s.key == soloKey {
		return ""
	}
	return s.key
}

func terminal(state string) bool { return state == "ended" || state == "failed" }

// unclaimedStandby is whether a session record is a warm-pool standby no `up` has claimed yet (claimed_at stays 0 until one does,
// lifecycle.DownSessionOf) whose supervisor runs and whose state is not terminal. The device list marks its row and status its
// answer with it, in every live state (booting too), so no caller takes a standby for its own device.
func unclaimedStandby(doc map[string]any, alive bool) bool {
	sb, _ := doc["standby"].(map[string]any)
	if len(sb) == 0 || !alive || terminal(str(doc, "state")) {
		return false
	}
	at, _ := sb["claimed_at"].(float64)
	return at == 0
}

// psFailure answers as frostline_core's Fail(error, message, phase=, next=) does for `_ps`: the JSON refusal on stdout (the human line on
// stderr), the exit code of its class, and the same refusal as the wire error's data.
func psFailure(c *service.Request, class service.Class, message string, next nextstep.Step) service.Reply {
	f := service.Fail(class, message).WithText("phase", "process-inspection")
	f.Cmd, f.Step = "_ps", next
	f.Human = func(status.Marks) []string { return append([]string{"frostline: " + message}, f.Said().Lines()...) }
	return f.Reply(c, status.UnicodeMarks)
}

// ForegroundLive is frostline_core._bg_fg_live: a session of any device but the background one is booting or running.
func (r *Reads) ForegroundLive(ctx context.Context) (bool, error) {
	return r.anyLive(ctx, func(*stored) bool { return true })
}

// DeviceUp is frostline_core._fg_quiet's rule for a device that is up: as ForegroundLive, without the warm pool's standbys nobody took
// (_free_standby).
func (r *Reads) DeviceUp(ctx context.Context) (bool, error) {
	return r.anyLive(ctx, func(s *stored) bool {
		standby := obj(s.doc, "standby")
		claimed, _ := fnum(standby, "claimed_at")
		return len(standby) == 0 || claimed != 0
	})
}

// Starting is whether a device other than the background one is before its first picture, a warm pool's standby included.
func (r *Reads) Starting(ctx context.Context) (bool, error) {
	return r.anyLive(ctx, func(s *stored) bool { return starting(str(s.doc, "state")) })
}

func (r *Reads) anyLive(ctx context.Context, counts func(*stored) bool) (bool, error) {
	all, err := r.load(ctx)
	if err != nil {
		return false, err
	}
	for _, s := range all {
		if s.key != bgDevice && s.alive && !terminal(str(s.doc, "state")) && counts(s) {
			return true, nil
		}
	}
	return false, nil
}

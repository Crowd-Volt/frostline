package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
	"frostline/service/webgl"
	agentsession "frostline/session"
)

// DownSessions is the session records `down` reads and writes: the core's own store, written as the core (the same write as
// `_session merge`, so the run folder's projection follows).
type DownSessions interface {
	Get(ctx context.Context, key string) ([]byte, bool, error)
	Merge(ctx context.Context, key string, doc []byte, fields []string, expect map[string]json.RawMessage) (bool, error)
	// Changed is closed at the next change to the session record at key (a write by the runtime through the core, or the core's own).
	Changed(key string) <-chan struct{}
}

// Down serves `frostline down` (frostline_commands.lifecycle.down): it decides which session is meant, orders the stop, waits
// for the supervisor and records the end; the host's effects (pool, execs, processes, mounts) are the Stopper's steps.
type Down struct {
	Stopper  ports.Stopper
	Sessions DownSessions
	// Claim takes the device's standby-claim lock, the one `up --warm` holds (ports.ErrClaimBusy when a claim holds it for longer
	// than within). The solo device is "".
	Claim func(ctx context.Context, device string, within time.Duration) (release func(), err error)
	// Exit returns once the process is gone, after within, or when ctx ends, and reports whether it is gone.
	Exit func(ctx context.Context, pid int, within time.Duration) (bool, error)
	// WebGL files an app that asked for WebGL in a launch without it (nil: nothing watches).
	WebGL *webgl.Watch
	// InUse says why the call's device is in the middle of something that ends with its launch (a recording, a forward), ""
	// when nothing is; `relaunch` asks before it starts a device again (nil: nothing to ask).
	InUse func(ctx context.Context, c *service.Request) string
	// FinalSave says whether the stop of the run saved the app's data, and why not, or what it left out; `down` tells it, and `relaunch` asks before it starts a device
	// again on the saved copy (nil: nothing to ask).
	FinalSave func(ctx context.Context, run string) (saved bool, why string)
	// ups are the launches in flight (Family shares them with up).
	ups *launches
	// Prepared is the core's prepared devices (nil: none); `down --all` halts their refills while it runs, and a
	// device's `down` stops its own.
	Prepared *Prepared
	Reads
	// Appear is how long a record whose launch names no supervisor yet gets to name one (0: supervisorAppears).
	Appear time.Duration
}

// supervisorAppears is the wait for a supervisor to name itself: an `up` writes its record first and starts the supervisor
// right after, and one whose client was killed between the two never does.
const supervisorAppears = 10 * time.Second

// downTimeout is `down --timeout`'s default.
const downTimeout = 240.0

// MaxStopTimeout is a day, the most seconds a stop's --timeout may be: a larger number would overflow the stop's deadline (a
// time.Duration counts nanoseconds in an int64, so about 9.2e9 s wraps or saturates, by CPU). `frostline-core stop` (cli/labstop)
// takes the same bound.
const MaxStopTimeout = 86400

// ValidStopTimeout is whether T is a number of seconds a stop may take: above zero and at most a day, so never NaN, infinite,
// zero or negative. Every use of a timeout as a time.Duration comes after this check, so none of them can overflow.
func ValidStopTimeout(t float64) bool { return t > 0 && t <= MaxStopTimeout }

// downAllReserve is the most of a `down --all` call's time that the device stops may not use (a third of a shorter call): the
// last check needs it. Without it, one stop on a box short of memory used the whole call and the check "did not start" (CI
// proof, 12-05: 326 s, `internal`).
const downAllReserve = 45 * time.Second

// downEndLimit bounds the step after a stop that must run even when the call has ended.
const downEndLimit = 15 * time.Second

// downOpts are the words of one call that are not about which session is meant.
type downOpts struct {
	why      string
	timeout  float64
	wait     bool
	noRefill bool
	// tree is the lab route's stop (TreeStop): a record that is no longer the session it read is not its to note a refusal in.
	tree bool
}

func (o downOpts) words(ask lifecycle.DownAsk) ports.StopSpec {
	return ports.StopSpec{Session: ask.Session, StartedBefore: ask.StartedBefore, Unclaimed: ask.Unclaimed, Why: o.why,
		Timeout: o.timeout, NoRefill: o.noRefill, Wait: o.wait}
}

// next is the step a refusal tells its caller to take: normal, or for the lab route's stop (TreeStop) the tree's own
// lab_down.sh with twice the time, because `frostline down` and `frostline wait` are served by the account's core, which never
// sees a tree's launch (the reason lab_down exists).
func (o downOpts) next(normal nextstep.Step) nextstep.Step {
	if !o.tree {
		return normal
	}
	again := 120.0
	if o.timeout > 60 { // twice the time, never past the lab stop's own bound (a NaN or smaller one asks for the least)
		again = min(2*o.timeout, MaxStopTimeout)
	}
	return nextstep.Program("stack/tools/lab_down.sh", "--timeout", strconv.Itoa(int(again))).Hint("it returns when the tree's launch is down")
}

func unixSeconds(t time.Time) float64 { return float64(t.UnixNano()) / 1e9 }

// cliFail is a refusal as the CLI's Fail makes it: a class, its words and the fields the object carries beside them.
func cliFail(class, message string, fields map[string]any) *service.Failure {
	f := service.StepFailure(class, message)
	for k, v := range fields {
		if step, ok := v.(nextstep.Step); ok && k == "next" { // the answer puts the call's device in
			f.Step = step
			continue
		}
		f.Set(k, mustRaw(v))
	}
	if next := f.Text("next"); next != "" {
		f.Next = next
	}
	return f
}

// failWithRaw is fail with the fields as raw JSON.
func failWithRaw(class, message string, fields map[string]json.RawMessage) *service.Failure {
	f := service.StepFailure(class, message)
	for k, v := range fields {
		f.Set(k, v)
	}
	if next := f.Text("next"); next != "" {
		f.Next = next
	}
	return f
}

// stepFailureOf is a step's refusal (ports.StopFailure: its class and words, with the fields it answered with) as the verb's failure.
func stepFailureOf(step *ports.StopFailure) *service.Failure {
	f := service.StepFailure(step.Class, step.Message)
	for k, v := range step.Fields {
		f.Set(k, v)
	}
	if next := f.Text("next"); next != "" {
		f.Next = next
	}
	return f
}

// plain is a step's answer as the object the verb works on.
func plain(a map[string]json.RawMessage) map[string]any {
	out := make(map[string]any, len(a))
	for k, v := range a {
		var value any
		if json.Unmarshal(v, &value) == nil {
			out[k] = value
		}
	}
	return out
}

// failureOf is err as a refusal: a step's own, else an internal failure.
func failureOf(err error) *service.Failure {
	var own *service.Failure
	if errors.As(err, &own) {
		return own
	}
	var step *ports.StopFailure
	if errors.As(err, &step) {
		return stepFailureOf(step)
	}
	return cliFail("internal", err.Error(), nil)
}

// downRec is a stored session as `down` judges it.
type downRec struct {
	doc     map[string]any
	raw     []byte
	id      string
	state   string
	rec     service.SessionRecord
	standby bool
}

func (r *downRec) session() *lifecycle.DownSession {
	if r == nil {
		return nil
	}
	return lifecycle.DownSessionOf(r.raw)
}

// OfDevice is the stored session record of a device ("" for the solo device): the record the core's own stop begin judges
// (adapters/hostfacts.Stopper).
func (h *Down) OfDevice(ctx context.Context, device string) ([]byte, bool, error) {
	if device == "" {
		device = soloKey
	}
	return h.Sessions.Get(ctx, device)
}

func (r *downRec) value(key string) any {
	if r == nil {
		return nil
	}
	return nilIfEmpty(str(r.doc, key))
}

func (h *Down) read(ctx context.Context, key string) (*downRec, error) {
	raw, found, err := h.Sessions.Get(ctx, key)
	if err != nil || !found {
		return nil, err
	}
	r := &downRec{raw: raw}
	if json.Unmarshal(raw, &r.doc) != nil || json.Unmarshal(raw, &r.rec) != nil || r.doc == nil {
		return nil, nil //nolint:nilnil,nilerr // a record that is not a session is none
	}
	r.id, r.state = str(r.doc, "id"), str(r.doc, "state")
	r.standby = r.doc["standby"] != nil && r.doc["standby"] != false
	return r, nil
}

func (h *Down) alive(r *downRec) bool {
	return r.rec.SupervisorPID > 0 && h.Judge().Judge(&r.rec) == service.Alive
}

// supervisorGone waits until the session's supervisor has ended, up to until (frostline_core.supervisor_alive, watched
// instead of polled): its process is watched for exit, then the record is judged again.
func (h *Down) supervisorGone(ctx context.Context, r *downRec, until time.Time) bool {
	if r.rec.SupervisorPID <= 0 || h.Judge().Judge(&r.rec) != service.Alive { // no pid after named(): nothing runs it
		return true
	}
	if pid := r.rec.SupervisorPID; h.Exit != nil {
		gone, err := h.Exit(ctx, pid, max(0, until.Sub(h.now())))
		if err != nil || !gone {
			return false
		}
	}
	return h.Judge().Judge(&r.rec) != service.Alive
}

func target(c *service.Request, device string) ports.RunAs {
	return ports.RunAs{Device: device, Env: c.Env}
}

// Handle answers one down call.
func (h *Down) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, ok := typedArgs[schema.DownArgs](c.Args)
	if !ok {
		return service.Reply{}, failure(wire.CodeUsage, "down takes no arguments of that kind")
	}
	ask := lifecycle.DownAsk{Session: deref(args.Session), StartedBefore: args.StartedBefore, Unclaimed: isSet(args.Unclaimed)}
	opts := downOpts{why: deref(args.Why), timeout: downTimeout, wait: isSet(args.Wait), noRefill: isSet(args.NoRefill)}
	if args.Timeout != nil {
		// the one place a call's timeout enters (a flag, a JSON call and Code Mode all arrive as these args): later it becomes a
		// time.Duration, which a number past a day would overflow
		if !ValidStopTimeout(*args.Timeout) {
			return h.refuse(c, started, cliFail("usage", fmt.Sprintf("--timeout takes a number of seconds above 0 and at most %d (got %v)", MaxStopTimeout, *args.Timeout), nil)), nil
		}
		opts.timeout = *args.Timeout
	}
	if isSet(args.All) {
		if msg := lifecycle.DownAllUsage(ask); msg != "" {
			return h.refuse(c, started, cliFail("usage", msg, nil)), nil
		}
		return h.all(ctx, c, started, opts)
	}
	if ask.StartedBefore != nil && !lifecycle.ValidStartedBefore(*ask.StartedBefore) {
		return h.refuse(c, started, cliFail("usage", fmt.Sprintf("--started-before takes a time in seconds since 1970 (got %v)", *ask.StartedBefore), nil)), nil
	}
	// No standby takes the place of an agent's device, nor of a device an agent session holds: a standby is a newer run, which
	// would end the session's claim and hand its saved data to the next `up` (REVIEW-2180 F1). A private device has none either:
	// a standby is nobody's, and it would run on a private name. A session's own a-ID ends often from the agent's shell; once the
	// session has gone nobody would ever take a standby under that name.
	opts.noRefill = opts.noRefill || c.RunOwnerOnly || agentsession.IsSessionDevice(string(c.Device)) || c.AgentOwned(string(c.Device)) || c.Private(string(c.Device))
	res, err := h.one(ctx, c, string(c.Device), ask, opts, started)
	// also after a refusal: a device already over may have left some. What --timeout has left bounds the wait
	left := h.Prepared.Retire(ctx, c, string(c.Device), time.Duration(opts.timeout*float64(time.Second))-h.now().Sub(started))
	if err != nil {
		return h.refuse(c, started, failureOf(err)), nil
	}
	if len(left) > 0 {
		res["prepared_left"] = left
	}
	hideStop(c, res, ask.Session)
	return h.answer(c, started, res)
}

// named is cur once its record names a supervisor or is over, and cur as it last read when neither came: an abandoned launch.
// The stop is asked by then and its marker is on disk, so a supervisor that starts later ends before it starts anything.
func (h *Down) named(ctx context.Context, key string, cur *downRec) (*downRec, error) {
	wait := h.Appear
	if wait <= 0 {
		wait = supervisorAppears
	}
	end := time.Now().Add(wait)
	for cur.rec.SupervisorPID <= 0 && !terminal(cur.state) {
		changed := h.Sessions.Changed(key)
		again, err := h.read(ctx, key)
		if err != nil {
			return nil, err
		}
		if again == nil || again.id != cur.id {
			break
		}
		if cur = again; cur.rec.SupervisorPID > 0 || terminal(cur.state) {
			break
		}
		left := time.Until(end)
		if left <= 0 {
			break
		}
		if !awaitRecord(ctx, min(waitSafety, left), nil, changed) {
			return nil, ctx.Err()
		}
	}
	return cur, nil
}

// one stops one device (frostline_commands.lifecycle.down and _cmd_down): the pool's cancel, the decision, the stop asked, the
// wait for the supervisor, the end of the record, the rest of the teardown, and the background build's hold at the end.
func (h *Down) one(ctx context.Context, c *service.Request, device string, ask lifecycle.DownAsk, o downOpts, started time.Time) (map[string]any, error) {
	tgt, words, key := target(c, device), o.words(ask), device
	words.Caller = ports.StopCaller{PID: c.Principal.PID, UID: c.Principal.UID}
	tgt.Solo = true
	if key == "" {
		key = soloKey
	}
	if ctx.Value(restartsOwn{}) == nil && !ask.Unclaimed {
		h.ups.callOff(ask, func(d string) bool { return d == device })
	}
	cancelled := h.ups.cancel(coveredBy(device, ask))
	launched, over := settled(ctx, cancelled, time.Duration(o.timeout*float64(time.Second)))
	if !over {
		return nil, cliFail("timeout", fmt.Sprintf("an up on this device was still starting after %d s; it is asked to stop", int(o.timeout)),
			map[string]any{"stopping": true, "teardown": "partial", "next": o.next(nextstep.Frostline("down"))})
	}
	begun, err := h.Stopper.Begin(ctx, tgt, words)
	if err != nil {
		return nil, err
	}
	if !begun.Overlay {
		defer func() { // the hold counts from the user's last down
			end, done := context.WithTimeout(context.WithoutCancel(ctx), downEndLimit)
			defer done()
			_ = h.Stopper.End(end, tgt)
		}()
	}
	cur, err := h.read(ctx, key)
	if err != nil {
		return nil, err
	}
	release := func() {}
	if cur == nil && len(cancelled) > 0 && !launched {
		return cancelledLaunch(), nil
	}
	if cur != nil && cur.standby {
		within := time.Duration(max(o.timeout, 1) * float64(time.Second))
		raw, claimErr := h.Claim(ctx, device, within)
		release = sync.OnceFunc(raw) // let go once, whichever of the paths below gets there first
		if err = claimErr; err != nil {
			if errors.Is(err, ports.ErrClaimBusy) {
				return nil, cliFail("busy", "a warm claim of the standby on this device is in progress: nothing was stopped",
					map[string]any{"next": o.next(nextstep.Frostline("down").Hint("again, once the claim is done"))})
			}
			return nil, err
		}
		again, rerr := h.read(ctx, key)
		if rerr != nil {
			release()
			return nil, rerr
		}
		if again == nil || again.id != cur.id {
			release()
			return alreadyStopped(map[string]any{"ok": true, "already": true, "session": cur.id, "superseded_by": again.value("id")}), nil
		}
		cur = again
	}
	defer release()
	early, asked, err := h.ask(ctx, tgt, key, device, ask, words, cur, o.tree)
	release()
	if early != nil || err != nil {
		return early, err
	}
	if cur == nil {
		return nil, noSession()
	}
	deadline := h.now().Add(time.Duration(o.timeout * float64(time.Second)))
	if cur, err = h.named(ctx, key, cur); err != nil {
		return nil, err
	}
	if !h.supervisorGone(ctx, cur, deadline) {
		return nil, cliFail("timeout", fmt.Sprintf("the stop was asked for, but the device is still tearing down after %d s (it goes on by itself)", int(o.timeout)),
			map[string]any{"session": cur.id, "stopping": true, "teardown": "partial",
				"remaining_resources": []map[string]any{{"kind": "supervisor", "pid": cur.rec.SupervisorPID}},
				"next": o.next(nextstep.Frostline("wait", "--for", "device-gone", "--timeout", "120").Hint("it returns when the device is down").
					Or(nextstep.Frostline("down", "--wait", "--timeout", "120")))})
	}
	// the record read again may be a NEWER session (this one ended, an `up` waiting on the device lock published its own): what
	// follows acts on the session this down read first, and the newer one is never touched
	after, err := h.read(ctx, key)
	if err != nil {
		return nil, err
	}
	fin := &ports.StopFinish{Execs: asked.ExecsStopped, Audio: asked.Audio, PoolEpoch: begun.PoolEpoch,
		Started: unixSeconds(started), Deadline: unixSeconds(deadline)}
	before := cur.state
	if after != nil && after.id == cur.id {
		before = after.state // a newer session on the device is the step's to name (it reads the store), never this down's to end
	}
	tell := h.WebGL.Check(ctx, device, cur.id) // the app is gone: its log is complete
	answered, err := h.Stopper.Finish(ctx, tgt, words, cur.id, fin)
	if err != nil {
		return nil, err
	}
	res := plain(answered.Report)
	if tell {
		res["webgl_note"] = webgl.DownNote
	}
	if lost := h.unsavedBy(ctx, cur); lost != "" {
		res["unsaved"] = lost
	}
	// the record is ended after the teardown, by the core: a session whose supervisor did not finish it is ended here, but only
	// while the record is still this session's
	if !terminal(before) && terminal(answered.State) {
		// an orphaned session (its supervisor died) is answered "failed" by the step, as the CLI shows it; either way it is over and
		// the record says so, or `devices` lists it as orphaned for ever
		// the store applies a merge only to the record whose id the document carries (MergeSession), so the id is in it
		doc, merr := json.Marshal(map[string]any{"id": cur.id, "state": answered.State, "ended": unixSeconds(h.now())})
		if merr == nil {
			_, _ = h.Sessions.Merge(ctx, key, doc, []string{"state", "ended"}, map[string]json.RawMessage{"id": mustRaw(cur.id)})
		}
	}
	return res, nil
}

// unsavedBy says that the stop of cur's launch did not save the app's data, or not all of it, and what follows from it, "" when it did or when the launch
// keeps none or never was ready. Nobody else would tell: the next `up` starts from an older save.
func (h *Down) unsavedBy(ctx context.Context, cur *downRec) string {
	data, _ := cur.doc["app_data"].(map[string]any)
	if h.FinalSave == nil || cur.state != "ready" || str(data, "store") == "" {
		return ""
	}
	saved, why := h.FinalSave(ctx, str(cur.doc, "run"))
	switch {
	case saved && why == "":
		return ""
	case saved:
		return "The app's data was saved without what could not be read: " + why + "."
	}
	return "The app's data was not saved (" + why + "). " + unsaved(why)
}

// cancelledLaunch is the answer of a down that stopped an up before it started anything.
func cancelledLaunch() map[string]any {
	return alreadyStopped(map[string]any{"ok": true, "cancelled_launch": true, "session": nil,
		"message": "the up that was starting on this device was cancelled before it started anything"})
}

// alreadyStopped is the stock teardown result of an answer that stopped nothing (_teardown_result: no resources remain).
func alreadyStopped(m map[string]any) map[string]any {
	m["remaining_resources"], m["teardown"] = []any{}, "already-stopped"
	return m
}

func mustRaw(v any) json.RawMessage {
	b, err := json.Marshal(v)
	if err != nil {
		return nil
	}
	return b
}

// ask is the part of `down` that decides and asks (_down_ask): the answer when it is done here (not the session meant, or
// already ended), else the stop asked of the session.
func (h *Down) ask(ctx context.Context, tgt ports.RunAs, key, device string, ask lifecycle.DownAsk, words ports.StopSpec, cur *downRec, tree bool) (map[string]any, ports.StopAsk, error) {
	if miss := lifecycle.DownMismatch(ask, device, cur.session()); miss != "" && tree {
		return alreadyStopped(map[string]any{"ok": true, "already": true, "session": nilIfEmpty(ask.Session), "current": cur.value("id"),
			"message": "nothing of this tree to stop"}), ports.StopAsk{}, nil
	} else if miss != "" {
		if err := h.Stopper.Refuse(ctx, tgt, words, miss); err != nil {
			return nil, ports.StopAsk{}, err
		}
		return alreadyStopped(map[string]any{"ok": true, "already": true, "not_current": true, "session": nilIfEmpty(ask.Session), "current": cur.value("id"),
			"current_state": cur.value("state"), "message": miss + ": nothing was stopped"}), ports.StopAsk{}, nil
	}
	if cur == nil {
		return nil, ports.StopAsk{}, noSession()
	}
	if terminal(cur.state) && !h.alive(cur) {
		res, err := h.Stopper.Reap(ctx, tgt, words, cur.id)
		return plain(res.Report), ports.StopAsk{}, err
	}
	asked, err := h.Stopper.Ask(ctx, tgt, words, cur.id)
	if err != nil {
		return nil, asked, err
	}
	if asked.Changed {
		return map[string]any{"ok": true, "already": true, "session": cur.id, "superseded_by": nilIfEmpty(asked.Current)}, asked, nil
	}
	// REVIEW-1286 F9: the first stop asked is the one that ended it; a second down during the teardown does not rename it
	doc, err := json.Marshal(map[string]json.RawMessage{"id": mustRaw(cur.id), "stop_by": asked.By}) // the store's rule: the id of the record meant
	if err != nil {
		return nil, asked, err
	}
	if _, err := h.Sessions.Merge(ctx, key, doc, []string{"stop_by"}, map[string]json.RawMessage{"id": mustRaw(cur.id)}); err != nil {
		return nil, asked, fmt.Errorf("the stop could not be recorded: %w", err)
	}
	return nil, asked, nil
}

// all is `down --all` (_down_all): every live device (never the runtime's own device), each stopped by the session its listing saw, then the check that none of their processes is left.
func (h *Down) all(ctx context.Context, c *service.Request, started time.Time, o downOpts) (service.Reply, error) {
	defer h.Prepared.Halt()()
	tgt := target(c, "")
	tgt.Solo = true
	h.ups.callOff(lifecycle.DownAsk{}, func(d string) bool { return d != bgDevice })
	cancelled := h.ups.cancel(func(p *launch) bool { return p.device != bgDevice })
	if _, over := settled(ctx, cancelled, time.Duration(o.timeout*float64(time.Second))); !over {
		return h.refuse(c, started, cliFail("timeout", fmt.Sprintf("an up was still starting after %d s; it is asked to stop", int(o.timeout)),
			map[string]any{"stopping": true, "next": nextstep.Frostline("device", "list").Hint("when it still shows one that you stopped, give down --all again")})), nil
	}
	begun, err := h.Stopper.AllBegin(ctx, tgt) // before the snapshot, so no refill starts after it
	if err != nil {
		return h.refuse(c, started, failureOf(err)), nil
	}
	rows, err := h.rows(ctx)
	if err != nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the device's session records could not be read; nothing was done")
	}
	mine, _ := lifecycle.DownAllScope(rows, "", false)
	child := downOpts{why: "down --all", timeout: o.timeout, noRefill: true}
	stopped := make([]map[string]any, 0, len(mine))
	for _, p := range cancelled {
		if !p.started { // it left no record to list
			stopped = append(stopped, map[string]any{"device": nilIfEmpty(strings.TrimPrefix(p.device, anySolo)), "ok": true, "cancelled_launch": true,
				"session": nil, "app": nil, "leftover": []any{}, "reaped": []any{}, "down_s": nil})
		}
	}
	// the stops share what the call has, less the last check's part: a stop that is cut there is asked again by the next down
	stops, done := ctx, context.CancelFunc(func() {})
	var reserve time.Duration
	if end, bounded := ctx.Deadline(); bounded {
		reserve = min(downAllReserve, time.Until(end)/3)
		stops, done = context.WithDeadline(ctx, end.Add(-reserve))
	}
	defer done()
	late := []string{}
	for i := range mine {
		r := &mine[i]
		var res map[string]any
		var err error
		if stops.Err() == nil {
			res, err = h.one(stops, c, r.Device, r.StopsOne(), child, h.now())
		}
		if stops.Err() != nil && (res == nil || err != nil) {
			name := r.Device
			if name == "" {
				name = "the solo session"
			}
			late = append(late, name)
			res, err = map[string]any{"ok": false, "error": "timeout", "message": "down --all ran out of time before this device was stopped"}, nil
		}
		if err != nil {
			f := failureOf(err).For(wire.DeviceID(r.Device))
			res = map[string]any{"ok": false, "error": f.Class, "message": f.Message}
			for k, v := range plain(f.Fields) {
				res[k] = v
			}
		}
		row := map[string]any{"device": nilIfEmpty(r.Device), "session": nilIfEmpty(r.Session), "app": nilIfEmpty(r.App), "ok": res["ok"] == true,
			"down_s": res["down_s"], "leftover": listOr(res["leftover"]), "reaped": listOr(res["reaped"])}
		if v, ok := res["remaining_resources"]; ok && truthy(v) {
			row["remaining_resources"] = v
		}
		if res["not_current"] == true {
			row["not_current"], row["current"] = true, res["current"]
		}
		if v, ok := res["superseded_by"]; ok && truthy(v) {
			row["superseded_by"] = v
		}
		if v, ok := res["webgl_note"]; ok {
			row["webgl_note"] = v
		}
		if v, ok := res["unsaved"]; ok {
			row["unsaved"] = v
		}
		if res["ok"] != true {
			row["message"] = res["message"]
		}
		stopped = append(stopped, row)
	}
	return h.allEnd(ctx, c, started, o, tgt, mine, stopped, begun, late, reserve)
}

func listOr(v any) any {
	if l, ok := v.([]any); ok && len(l) > 0 {
		return l
	}
	return []any{}
}

func truthy(v any) bool {
	switch x := v.(type) {
	case nil:
		return false
	case bool:
		return x
	case string:
		return x != ""
	case []any:
		return len(x) > 0
	}
	return true
}

// rows are the sessions `down --all` stops: every record that is not over, without the runtime's own devices. That includes the
// orphaned ones, whose supervisor is gone before its record ended: nothing else tears down their launch unit (the device tree
// keeps running up to its 24 minutes), releases their mounts or ends their record, and `devices` shows them for ever (lab 5,
// 12-01: a supervisor that died, then `down --all` answered "nothing of yours was up" beside 20 live device processes). It also
// includes a record that names no supervisor yet: the ups the core serves are past their launch step by now.
func (h *Down) rows(ctx context.Context) ([]lifecycle.DownRow, error) {
	all, err := h.load(ctx)
	if err != nil {
		return nil, err
	}
	var rows []lifecycle.DownRow
	for _, s := range all {
		if terminal(str(s.doc, "state")) || s.device() == bgDevice {
			continue
		}
		app := ""
		if a, ok := s.doc["app"].(map[string]any); ok {
			app = str(a, "app_name")
		}
		rows = append(rows, lifecycle.DownRow{Device: s.device(), Session: str(s.doc, "id"), State: str(s.doc, "state"),
			Launch: str(s.doc, "prefix"), App: app})
	}
	return rows, nil
}

func (h *Down) allEnd(ctx context.Context, c *service.Request, started time.Time, o downOpts, tgt ports.RunAs,
	mine []lifecycle.DownRow, stopped []map[string]any, begun ports.AllBegun, late []string, reserve time.Duration) (service.Reply, error) {
	withdrawn := begun.Withdrawn
	prefixes := map[string]bool{}
	for _, r := range mine {
		if r.Launch != "" {
			prefixes[r.Launch] = true
		}
	}
	newer := map[string]bool{}
	for _, s := range stopped {
		if s["not_current"] == true || truthy(s["superseded_by"]) {
			newer[fmt.Sprint(s["device"])] = true
		}
	}
	in := allEndIn{prefixes: prefixes, meant: map[[2]string]bool{}, timeout: o.timeout, wait: o.wait}
	for _, r := range mine {
		if !newer[fmt.Sprint(nilIfEmpty(r.Device))] {
			in.meant[[2]string{r.Device, r.Session}] = true
		}
	}
	if deadline, bounded := ctx.Deadline(); bounded { // the wait for what is left ends before the call does (0: one read)
		in.timeout = max(0, min(in.timeout, (time.Until(deadline)-reserve/3).Seconds()))
	}
	ended, err := h.hostEnd(ctx, c, tgt, in)
	if err != nil {
		return h.refuse(c, started, failureOf(err)), nil
	}
	hideDown(c, stopped, ended.live, late)
	stoppedOK := true
	for _, s := range stopped {
		stoppedOK = stoppedOK && s["ok"] == true
	}
	// the teardown is what the stops and the leftover check say; a refill left running is a separate trouble (it may start a standby
	// after the stops) that fails the call but does not make the teardown any less verified
	torn := ended.settled && stoppedOK && len(late) == 0
	ok := torn && len(begun.Unwithdrawn) == 0
	left := ended.left
	live := ended.live
	if live == nil {
		live = []string{}
	}
	shown := left[:min(len(left), 40)]
	others := []map[string]any{}
	for _, line := range ended.others {
		if p, _ := line["prefix"].(string); !prefixes[p] {
			others = append(others, line)
		}
	}
	out := map[string]any{"ok": ok, "all": true, "stopped": stopped, "count": len(stopped), "still_live": live, "left_processes": shown,
		"cleanup_verified": torn && o.wait, "waited_s": ended.waited, "total_s": round1(h.now().Sub(started).Seconds()),
		"other_leftover": others}
	if len(ended.freed) > 0 && string(ended.freed) != "null" && string(ended.freed) != "[]" {
		out["stable_views_released"] = ended.freed
	}
	if len(begun.Unwithdrawn) > 0 {
		out["refills_not_withdrawn"] = begun.Unwithdrawn
	}
	if len(withdrawn) > 0 && string(withdrawn) != "null" && string(withdrawn) != "[]" && string(withdrawn) != "0" && string(withdrawn) != "false" {
		out["refills_withdrawn"] = withdrawn
	}
	var meanwhile []string
	for d := range newer {
		if d == fmt.Sprint(nil) { // the solo session has no device name
			d = "the solo session"
		}
		meanwhile = append(meanwhile, d)
	}
	hideDown(c, nil, meanwhile)
	if len(meanwhile) > 0 {
		slices.Sort(meanwhile)
		out["started_meanwhile"] = meanwhile
	}
	if len(stopped) == 0 {
		out["note"] = "nothing of yours was up"
	}
	out["teardown"] = "complete"
	remaining := []map[string]any{}
	for _, d := range live {
		remaining = append(remaining, map[string]any{"kind": "device", "device": d})
	}
	if len(left) > 0 {
		remaining = append(remaining, map[string]any{"kind": "runtime-processes", "count": len(left)})
	}
	for _, row := range stopped {
		if rr, isList := row["remaining_resources"].([]any); isList {
			for _, r := range rr {
				if m, isMap := r.(map[string]any); isMap {
					merged := map[string]any{"device": row["device"]}
					for k, v := range m {
						merged[k] = v
					}
					remaining = append(remaining, merged)
				}
			}
		}
	}
	out["remaining_resources"] = remaining
	if !ok {
		if !torn {
			out["teardown"] = "unverified"
			if len(remaining) > 0 {
				out["teardown"] = "partial"
			}
		}
		if len(late) > 0 {
			return h.refuse(c, started, lateFailure(out, late)), nil
		}
		return h.refuse(c, started, allFailure(out, stopped, left, live, ended.waited, begun.Unwithdrawn)), nil
	}
	if !o.wait && len(stopped) > 0 {
		out["note"] = "add --wait to have the leftover check repeated until nothing is left"
	}
	return h.answer(c, started, out)
}

// lateFailure is the timeout of a `down --all` whose stops did not fit the call: which devices, and what to do.
func lateFailure(out map[string]any, late []string) *service.Failure {
	fields := map[string]any{"next": nextstep.Frostline("device", "list").Or(nextstep.Frostline("limits")).
		Hint("the list shows what is still up: give down --all again with a longer --timeout. limits shows your memory share: a box short of it stops slowly")}
	for k, v := range out {
		if k != "ok" {
			fields[k] = v
		}
	}
	return cliFail("timeout", fmt.Sprintf("down --all ran out of time: %s not stopped yet", strings.Join(late, ", ")), fields)
}

// allFailure is the cleanup-failed refusal of a `down --all` that left something: it carries the whole answer. Every trouble is
// said: a stop that failed is never hidden behind a refill that could not be withdrawn, nor the other way round.
func allFailure(out map[string]any, stopped []map[string]any, left []map[string]any, live []string, waited float64, unwithdrawn []ports.Unwithdrawn) *service.Failure {
	var what []string
	var next nextstep.Step
	if len(left) > 0 {
		what = append(what, fmt.Sprintf("%d process(es) are left after %.0f s", len(left), waited))
		pids := []int{}
		for _, p := range left {
			if n, ok := p["pid"].(int); ok {
				pids = append(pids, n)
			}
		}
		next = leftoverNext(pids[:min(len(pids), 6)])
	}
	if len(live) > 0 {
		what = append(what, "still live: "+strings.Join(live, ", "))
	}
	failed := []string{}
	for _, s := range stopped {
		if ok, said := s["ok"].(bool); said && !ok {
			name := "the solo session"
			if d, isName := s["device"].(string); isName {
				name = d
			}
			failed = append(failed, name)
		}
	}
	fields := map[string]any{}
	if len(failed) > 0 && len(what)+len(unwithdrawn) > 0 { // alone it is the default words below; beside another trouble it is named
		what = append(what, "the stop of "+strings.Join(failed, ", ")+" failed")
		fields["failed_stops"] = failed
	}
	if len(unwithdrawn) > 0 {
		names := make([]string, 0, len(unwithdrawn))
		for _, u := range unwithdrawn {
			names = append(names, u.Device)
		}
		what = append(what, "could not withdraw the pending refill of "+strings.Join(names, ", ")+" ("+unwithdrawn[0].Why+")")
		next = next.Or(nextstep.Frostline("device", "list")).
			Hint("give down --all again once nothing holds or blocks the pool lock of " + strings.Join(names, ", "))
	}
	if len(what) == 0 {
		what = []string{"a down failed"}
	}
	if next.IsZero() {
		next = nextstep.Frostline("device", "list").Hint("what is still up")
	}
	fields["next"] = next
	for k, v := range out {
		if k != "ok" {
			fields[k] = v
		}
	}
	return cliFail("cleanup-failed", fmt.Sprintf("down --all stopped %d device(s) but %s", len(stopped), strings.Join(what, "; and ")), fields)
}

// answer writes a `down` result; one that is not ok (a teardown that left something) is a refusal of class cleanup-failed.
func (h *Down) answer(c *service.Request, started time.Time, res map[string]any) (service.Reply, error) {
	if res["ok"] == false {
		class, _ := res["error"].(string)
		message, _ := res["message"].(string)
		fields := map[string]any{}
		for k, v := range res {
			if k != "ok" && k != "error" && k != "message" {
				fields[k] = v
			}
		}
		return h.refuse(c, started, cliFail(class, message, fields)), nil
	}
	return h.reply(c, "down", started, res, func(m status.Marks) []string { return downLines(m, res, string(c.Device)) })
}

// refuse is frostline_core's Fail for `down`: the JSON object on stdout (the human line on stderr), the exit of its class.
func (h *Down) refuse(c *service.Request, started time.Time, f *service.Failure) service.Reply {
	f.Cmd, f.Started = "down", true
	switch f.Public() { // the kinds of the table whose words fit a stop; what is still up is its own answer
	case "busy", "timeout":
		f.Default(nextstep.Frostline("device", "list"))
	case "usage", "no-session", "cleanup-failed", "error", "internal":
		f.Default(nextstep.OfKind(f.Public(), "down"))
	}
	f.SetMS(float64(h.now().Sub(started).Microseconds()) / 1000)
	return f.Reply(c, h.marks(c))
}

// downLines is what a person reads of one down: its session, then the prepared devices of it that are still up.
func downLines(m status.Marks, o map[string]any, device string) []string {
	lines := downSessionLines(m, o, device)
	left, _ := o["prepared_left"].([]string)
	var next nextstep.Step
	for _, name := range left {
		lines = append(lines, "  Still up: "+name+", a prepared copy of this device. A launch that needs the whole box waits for it.")
		next = next.Or(nextstep.Frostline("--device", name, "down"))
	}
	return append(lines, next.Said("").Lines()...)
}

// downSessionLines is frostline_human.r_down (no colour).
func downSessionLines(m status.Marks, o map[string]any, device string) []string {
	ok := func(text string) string { return m.OK + " " + text }
	if o["not_current"] == true {
		message, _ := o["message"].(string)
		if message == "" {
			message = "That session is not running here: nothing was stopped."
		}
		return []string{ok(message)}
	}
	if o["already"] == true {
		return []string{ok("Nothing was running.")}
	}
	var newer []string
	if s, _ := o["superseded_by"].(string); s != "" {
		newer = append(newer, "  The device runs a newer session "+s+" now, which this down left alone.")
	}
	if list, ok := o["started_meanwhile"].([]string); ok {
		for _, d := range list {
			newer = append(newer, "  Left alone: a newer session started meanwhile on "+d)
		}
	}
	if left, _ := o["leftover"].([]any); len(left) > 0 {
		plural := "es"
		if len(left) == 1 {
			plural = ""
		}
		lines := []string{fmt.Sprintf("%s Stopped, but %d process%s outlived the session:", m.Warn, len(left), plural)}
		for _, l := range left[:min(len(left), 5)] {
			text := fmt.Sprint(l)
			if r := []rune(text); len(r) > 120 {
				text = string(r[:120])
			}
			lines = append(lines, "  "+text)
		}
		again := nextstep.Frostline("down").Hint("again: it only ever touches this session")
		return append(append(lines, newer...), again.Said(device).Lines()...)
	}
	seconds, _ := o["down_s"].(float64)
	if math.IsNaN(seconds) {
		seconds = 0
	}
	lines := []string{ok("Stopped  (" + status.HumanTime(seconds) + ")")}
	if note, _ := o["webgl_note"].(string); note != "" {
		lines = append(lines, "  "+note)
	}
	if lost, _ := o["unsaved"].(string); lost != "" {
		lines = append(lines, m.Warn+" "+lost)
	}
	rows, _ := o["stopped"].([]map[string]any)
	for _, row := range rows {
		if lost, _ := row["unsaved"].(string); lost != "" {
			lines = append(lines, fmt.Sprintf("%s %v: %s", m.Warn, row["device"], lost))
		}
	}
	return append(lines, newer...)
}

// Native is down, ready to register: a stop that repeats finds the device stopped, and answers so. A device that stopped takes
// its agent's open ask with it (service.Holds.Withdraw): nobody waits on that device any more, and a later device of its name is
// another one.
func (h *Down) Native() service.Native {
	return service.Native{Name: "down", Handle: func(ctx context.Context, c *service.Request) (service.Reply, error) {
		r, err := h.Handle(ctx, c)
		if err == nil && r.Code == 0 && c.People != nil {
			c.People.Withdraw(string(c.Device))
		}
		return r, err
	}, Repeat: service.Converges}
}

// noSession is the refusal of a stop with nothing to stop, with the shutdown block of a teardown that was not done.
func noSession() *service.Failure {
	return cliFail("no-session", "no frostline session", map[string]any{"shutdown_resources": map[string]any{
		"runtime_stopped": nil, "private_mounts": "unknown", "retained_shared_caches": []string{}, "errors": []string{"no-session"}, "cleanup_verified": false}})
}

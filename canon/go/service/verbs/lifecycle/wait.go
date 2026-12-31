package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/logs"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/domain/status"
	"frostline/domain/waitcond"
	"frostline/internal/events"
	"frostline/internal/sampler"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// The words and the clock of `wait` (frostline_wait.py): a poll every quarter second, every second after forty polls, and the
// seconds a `wait` gives an `up` that comes after it, or beside it, to publish its session (r.unstarted).
// maxWaitS bounds --timeout: a day is longer than any wait means and keeps the poll interval arithmetic in range.
const maxWaitS = 86400.0

const (
	waitDefaultTimeoutS = 300.0
	waitPeriod          = 250 * time.Millisecond
	waitSlowPolls       = 40
	waitGraceS          = 8.0
	// waitStepPeriod is how often a condition that asks the device runtime (a file, a run, the shared cache) is polled: each ask
	// is a process (a file is the core's own look, polled with the rest).
	waitStepPeriod = time.Second
	stallQuietS    = 120.0 // a job that is overdue and used no CPU for this long is reported as stalled
	stallMinOverS  = 300.0
	// dueNamesMax is how many apps a due recording names in a wait's answer.
	dueNamesMax = 3
	// stallPlaceS (bg-idle, SEC-3453 F5): a pass that reports its place and stays on one app this long is stalled. One recording is
	// bounded at about 830 s: its `up` 400 s + 120 s, the tracer settle up to 250 s and its tail (_prewarm_order). MEASURED lab 8:
	// 29.6 to 79.0 s an app.
	stallPlaceS = 900.0
	// placeMaxApps bounds a pass's progress numbers: a record outside 0 <= skipped <= done <= total <= this, or with
	// a start in the future, is damaged and read as no progress (the job stays busy).
	placeMaxApps = 1e6
	// readGraceS is how long the device runtime's reads may fail in a row before a sampled wait gives up: the Python client's
	// RESUME_WAIT_S (frostline_sessions), the same bound for the same store.
	readGraceS = 120.0
)

// cacheRetry is the way on from a build of the shared cache that failed (frostline_core CACHE_RETRY).
func cacheRetry() nextstep.Step {
	return nextstep.Frostline("setup").Or(nextstep.Frostline("wait", "--for", "cache-ready")).
		Hint("it tries the shared-cache build again; then wait until the cache is ready")
}

// cacheReport is the last word on a cache that was built and that no launch takes: another build is no advice (frostline_core CACHE_REPORT).
func cacheReport() nextstep.Step {
	return nextstep.Frostline("report", "--out", "/tmp").Hint("one file to send us: this should not happen")
}

// waitLate is where to look when a condition did not come in time.
func waitLate(cond, arg string) nextstep.Step {
	switch cond {
	case "first-ui":
		return nextstep.Frostline("status").Or(nextstep.Frostline("autopsy")).Hint("status has the boot stage reached; autopsy says why when it never draws")
	case "ready":
		return nextstep.Frostline("status").Or(observe.SeeScreen()).Hint("status has the boot stage reached; the picture shows what is drawn")
	case "device-gone": // who stops it is not this call's to say
		return nextstep.Frostline("device", "list").Hint("it shows what is still up: was the device stopped?")
	case "cache-ready":
		return nextstep.Frostline("status").Hint("its shared_cache and background say how far it is: the build can take 30 minutes after an install or update")
	case "background-idle":
		return nextstep.Frostline("status").Hint("it shows which background job runs and its eta")
	case "quiet":
		return nextstep.Frostline("status").Or(nextstep.Frostline("device", "list")).Hint("status shows which background job runs and its eta, the list which devices are up")
	case "run-done":
		return nextstep.Frostline("run", "show", arg).Hint("its state now")
	case "file":
		return nextstep.Program("ls", "-la", arg).Hint("is it there, and who writes it?")
	}
	return nextstep.Step{}
}

// Wait serves `frostline wait --for CONDITION` (frostline_commands/conditions.wait): block until something is true, answer what
// was seen, fail on a timeout with the last thing seen and what to run next. The session's own conditions are read from the
// core's records; the ones that ask the device runtime (a file as the caller, a run, the shared cache and the background job)
// ask the runtime's state (ports.Reader); a file is the core's own to look at.
type Wait struct {
	Sleep func(ctx context.Context, d time.Duration) bool
	Clock func() time.Time
	// Files looks at the path of `--for file`.
	Files ports.FileWatch
	// Screen is the share of `wait` that reads the screen (a label, --still): the observe family's. The host conditions of --for
	// are this handler's. A call Screen.Is says yes to is the screen's, and the read stage refuses it to a device's non-owner;
	// without a Screen every call is a condition.
	Screen service.Part
	// Jobs starts the shared-cache build a cache-ready wait finds missing (ports.JobCacheBuild); nil starts none.
	Jobs ports.RuntimeJobs
	Reads
}

func (h *Wait) clock() time.Time {
	if h.Clock != nil {
		return h.Clock()
	}
	return time.Now()
}

func (h *Wait) sleep(ctx context.Context, d time.Duration) bool {
	if h.Sleep != nil {
		return h.Sleep(ctx, d)
	}
	return sampler.Pause(ctx, d) == nil
}

// waitUsage is a refusal of how `wait` was called.
func (h *Wait) waitUsage(c *service.Request, started time.Time, message string, next nextstep.Step) service.Reply {
	return h.refuseLaunch(c, "wait", started, cliFail("usage", message, map[string]any{"next": next}))
}

func rawString(s string) json.RawMessage {
	b, _ := json.Marshal(s)
	return b
}

// seenRow is what a poll saw: the keys in the order they were found (the timeout's message names the first six).
type seenRow struct {
	rows []seenKV
}

type seenKV struct {
	value any
	key   string
}

func (s *seenRow) set(k string, v any) {
	for i := range s.rows {
		if s.rows[i].key == k {
			s.rows[i].value = v
			return
		}
	}
	s.rows = append(s.rows, seenKV{value: v, key: k})
}

func (s *seenRow) object() map[string]any {
	out := make(map[string]any, len(s.rows))
	for _, kv := range s.rows {
		out[kv.key] = kv.value
	}
	return out
}

// brief is frostline_wait._brief.
func (s *seenRow) brief() string {
	if len(s.rows) == 0 {
		return "nothing"
	}
	var parts []string
	for _, kv := range s.rows[:min(len(s.rows), 6)] {
		parts = append(parts, kv.key+"="+pyS(kv.value))
	}
	return strings.Join(parts, ", ")
}

// waitStop is a condition that can no longer come true (frostline_wait.Stop): its words, what it adds to the answer, and the way on when extra
// holds none.
type waitStop struct {
	extra   map[string]any
	message string
	// class is the class of the answer; "" for the one that goes with extra's why.
	class string
	step  nextstep.Step
}

// cacheStop is a stop whose way on the runtime's record of the shared cache names (sc); other when it names none.
func cacheStop(message, why string, sc map[string]any, other nextstep.Step) *waitStop {
	stop := &waitStop{message: message, extra: map[string]any{"why": why, "shared_cache": sc}, step: other}
	if said := saidNext(sc); !said.IsZero() {
		stop.step = nextstep.Step{}
		sayNext(stop.extra, said)
	}
	return stop
}

// quietHold is frostline_wait.Hold: a condition that must stay true for hold seconds in a row.
type quietHold struct {
	since *time.Time
	holdS float64
}

func (h *quietHold) update(isClear bool, now time.Time) (done bool, held float64) {
	if !isClear {
		h.since = nil
		return false, 0
	}
	if h.since == nil {
		h.since = &now
	}
	held = now.Sub(*h.since).Seconds()
	return held >= h.holdS, status.Round(held, 1)
}

// progress is frostline_wait.Progress: it watches a background job across polls and says why a wait should stop now.
type progress struct {
	cpu                 *float64
	tCPU, tGone, tPlace *time.Time
	place               string
}

func fnum(m map[string]any, k string) (float64, bool) {
	switch v := m[k].(type) {
	case float64:
		return v, true
	case json.Number:
		f, err := v.Float64()
		return f, err == nil
	}
	return 0, false
}

// decodeNumbers reads a step's JSON keeping each number as written: Python prints an int and a float of the same value differently
// (pid 77, eta 12.0), and the timeout's message names what it last saw.
func decodeNumbers(raw json.RawMessage, into any) {
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	_ = dec.Decode(into)
}

func (p *progress) stalled(bg map[string]any, now time.Time) string {
	running, _ := bg["running"].(bool)
	if _, hasPID := bg["holder_pid"]; !running || !hasPID {
		p.cpu, p.tCPU, p.tGone = nil, nil, nil
		return ""
	}
	job, pid := pyS(bg["job"]), pyS(bg["holder_pid"])
	if alive, _ := bg["holder_alive"].(bool); !alive {
		if p.tGone == nil {
			p.tGone = &now
		}
		if now.Sub(*p.tGone).Seconds() >= stallQuietS {
			return "the " + job + " lock is held, but the process that took it (pid " + pid + ") is gone"
		}
		return ""
	}
	p.tGone = nil
	if waiting, _ := bg["waiting"].(string); waiting != "" { // its turn on the box's one build, or the memory it needs: it uses no CPU by design
		p.cpu, p.tCPU, p.tPlace = nil, nil, nil
		return ""
	}
	if pl, ok := readPlace(bg, now); ok { // a pass that says where it is: stalled when that place does not move
		key := fmt.Sprint(pl.done, "/", pl.total, "/", pl.app)
		if p.tPlace == nil || p.place != key {
			p.place, p.tPlace = key, &now
			return ""
		}
		if on := now.Sub(*p.tPlace).Seconds(); on >= stallPlaceS {
			return fmt.Sprintf("the %s (pid %s) has been on %s (%d of %d apps) for %d s, longer than one app's recording takes (%d s)",
				job, pid, pl.app, int(pl.done), int(pl.total), int(on), int(stallPlaceS))
		}
		return ""
	}
	cpu, has := fnum(bg, "holder_cpu_s")
	same := (p.cpu == nil && !has) || (p.cpu != nil && has && *p.cpu == cpu)
	if !same || p.tCPU == nil {
		if has {
			p.cpu = &cpu
		} else {
			p.cpu = nil
		}
		p.tCPU = &now
		return ""
	}
	over, _ := fnum(bg, "overdue_s")
	typical, _ := fnum(bg, "typical_s")
	if quiet := now.Sub(*p.tCPU).Seconds(); over >= math.Max(typical, stallMinOverS) && quiet >= stallQuietS {
		return fmt.Sprintf("the %s (pid %s) is %d s past the length of the last one (%d s) and has used no CPU for %d s", job, pid, int(over), int(typical), int(quiet))
	}
	return ""
}

// waitRun is one wait: what it reads and keeps between polls.
type waitRun struct {
	h *Wait
	c *service.Request
	// build is the shared-cache build this wait started (startBuild), closed once its job has ended; nil while it started none.
	build <-chan struct{}
	// serving is closed once the server that answers look and tap serves, when that is what the wait waits for.
	serving <-chan struct{}
	progr   progress
	started time.Time
	began   time.Time // the first look, on the wait's own clock
	// unstarted is since when nobody starts anything on the device, as far as this wait has seen.
	unstarted time.Time
	quiet     quietHold
	arg       string
	cond      string
	device    string
	// readFail is when the device runtime's reads began to fail in a row; nil while the last one answered.
	readFail *time.Time
	// admitted is when this wait first saw a shared cache that is there while the build that made it still runs (buildPhoneS).
	admitted *time.Time
	// endSeen is when this wait first saw that the device's app has ended (appGone); nil while it runs.
	endSeen *time.Time
	// pids are the processes whose exit may change what the next look finds: the supervisor and, for device-gone, the app.
	pids  []int
	scale int
	// restartS is how long this wait gives an app that has ended to be started again.
	restartS float64
}

// waitReport is what one poll saw.
type waitReport struct {
	stop    *waitStop
	refusal *service.Failure
	seen    seenRow
	done    bool
}

// Handle answers one wait call: the screen's share to the part that serves it, the host conditions here.
func (h *Wait) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	if h.Screen.Is != nil && h.Screen.Handle != nil && h.Screen.Is(c.Args) {
		return h.Screen.Handle(ctx, c)
	}
	return h.conditions(ctx, c)
}

// conditions answers `wait --for CONDITION`.
func (h *Wait) conditions(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	if h.State == nil || h.Files == nil {
		return service.Reply{}, failure(wire.CodeDeviceFailure, "the device runtime's records for wait could not be read")
	}
	var words []string
	timeout, holdArg := waitDefaultTimeoutS, (*float64)(nil)
	if args, ok := typedArgs[schema.WaitArgs](c.Args); ok {
		words = args.Cond
		if args.Timeout != nil {
			seconds, ok := waitSeconds(args.Timeout)
			if !ok {
				return h.waitUsage(c, started, "--timeout with --for is a number of wall seconds, 0 or greater", nextstep.Frostline("wait", "--for", "ready", "--timeout", "120")), nil
			}
			timeout = seconds
		}
		holdArg = args.Hold
	}
	cond, arg, hasArg, perr := waitcond.Parse(words)
	if perr != "" {
		return h.waitUsage(c, started, perr, nextstep.Help("wait")), nil
	}
	timeout = min(timeout, maxWaitS)
	if math.IsNaN(timeout) || math.IsInf(timeout, 0) || timeout < 0 {
		return h.waitUsage(c, started, "--timeout must be a finite number of seconds, 0 or greater", nextstep.Step{}), nil
	}
	if holdArg != nil && (cond != "quiet" || math.IsNaN(*holdArg) || math.IsInf(*holdArg, 0) || *holdArg < 0) {
		return h.waitUsage(c, started, "--hold S (seconds, 0 or more) goes with --for quiet", nextstep.Frostline("wait", "--for", "quiet", "--hold", "180")), nil
	}
	run := &waitRun{h: h, c: c, cond: cond, arg: arg, started: started, scale: 1, restartS: min(waitGraceS, timeout)}
	if holdArg != nil {
		run.quiet.holdS = *holdArg
	}
	run.device = h.deviceOf(c)
	loopStart := h.clock()
	run.began, run.unstarted = loopStart, loopStart
	polls := 0
	var seen seenRow
	for {
		polls++
		var changed <-chan struct{} // taken before the look: a write between the look and the wait is not missed
		if h.Changed != nil && h.Sleep == nil {
			changed = h.Changed(storeKey(run.device))
		}
		run.pids, run.serving = run.pids[:0], nil
		rep := run.probe(ctx)
		if rep.refusal != nil {
			return h.refuseLaunch(c, "wait", started, rep.refusal), nil //nolint:nilerr // the refusal is the answer
		}
		seen = rep.seen
		waited := h.clock().Sub(loopStart).Seconds()
		if rep.stop != nil {
			return h.stopped(c, started, cond, arg, hasArg, rep.stop, waited), nil
		}
		if rep.done {
			res := map[string]any{"ok": true, "for": cond, "waited_s": status.Round(waited, 2), "seen": seen.object()}
			if hasArg {
				res["arg"] = arg
			}
			return h.scaled(c, "wait", started, res, run.scale, func(m status.Marks) []string { return waitLines(m, res) })
		}
		if waited >= timeout {
			return h.timedOut(c, started, cond, arg, hasArg, timeout, waited, &seen), nil
		}
		period := waitPeriod
		if polls >= waitSlowPolls {
			period *= 4
		}
		sampled := cond == "run-done" || cond == "cache-ready" || cond == "background-idle" || cond == "quiet"
		if sampled {
			period = max(period, waitStepPeriod) // these ask the device runtime, one process a look: no event says they changed
		}
		left := time.Duration((timeout - waited) * float64(time.Second))
		if changed != nil && !sampled {
			// first-ui, ready and device-gone are what the session record and the supervisor say: the next look is when the
			// record changes or a process exits; waitSafety is the net under a missed wake, not a cadence.
			if !run.awaitEvents(ctx, min(waitSafety, left, run.untilRestart()), changed) {
				return service.Reply{}, failure(wire.CodeDeadline, "the wait was cut short by its call's deadline")
			}
			continue
		}
		if !h.sleep(ctx, min(period, left)) {
			return service.Reply{}, failure(wire.CodeDeadline, "the wait was cut short by its call's deadline")
		}
	}
}

// storeKey is the session store's key for a device: the solo session has none of its own.
func storeKey(device string) string {
	if device == "" {
		return soloKey
	}
	return device
}

// waitSafety is the longest a wait on the session record goes without looking again: a record change and a process exit wake it
// sooner, so this only bounds the damage of a wake that never came.
const waitSafety = 2 * time.Second

// awaitEvents waits for the session record to change, one of the watched processes to exit, or d. It reports false when ctx ended.
func (r *waitRun) awaitEvents(ctx context.Context, d time.Duration, changed <-chan struct{}) bool {
	wakes := []<-chan struct{}{changed}
	if r.serving != nil {
		wakes = append(wakes, r.serving)
	}
	var stops []func()
	defer func() {
		for _, stop := range stops {
			stop()
		}
	}()
	for _, pid := range r.pids {
		exited, stop := events.ExitChan(pid)
		stops = append(stops, stop)
		select {
		case <-exited: // gone already: the look just made saw it, and a channel that is closed would end every wait at once
		default:
			wakes = append(wakes, exited)
		}
	}
	return sampler.PauseOrWake(ctx, d, wakes...) == nil
}

// deviceOf is the device a wait reads: the one named, else the solo session.
func (h *Wait) deviceOf(c *service.Request) string {
	return string(c.Device)
}

// waitSession is the selected device's record as read_session gives it: its state as the caller sees it, whether its
// supervisor lives, and the record.
type waitSession struct {
	doc   map[string]any
	state string
	// silent is the reason that what answers look and tap did not come; soon: it is still on its way.
	silent string
	raw    []byte
	alive  bool
	soon   bool
}

// errNoRecord is a device with no session record: the wait goes on without one.
var errNoRecord = errors.New("no session record")

// session reads the selected device's record; a device with no record answers errNoRecord.
func (r *waitRun) session(ctx context.Context) (*waitSession, error) {
	h := r.h
	if r.c.Reads == nil || h.StatusHost == nil {
		return nil, errors.New("no status host")
	}
	key := r.device
	if key == "" {
		key = "solo"
	}
	access := r.c.Reads.Read(ctx, key)
	if access.Err != nil {
		return nil, fmt.Errorf("read session: %w", access.Err)
	}
	if !access.Found || !r.c.Reaches(key) || !r.c.ReachesRun(access.Session.ID) { // the device became private while this wait ran: for a call without its key it is not there
		return nil, errNoRecord // an absent one has no record
	}
	sess := access.Session
	parsed, perr := status.ParseSession(sess.Raw)
	if perr != nil {
		return nil, fmt.Errorf("read session: %w", perr)
	}
	now := float64(h.now().UnixNano()) / 1e9
	l := h.StatusHost.Liveness(parsed.PID, parsed.Ino)
	alive := status.SupervisorAlive(parsed, l)
	if parsed.PID > 0 && alive { // a supervisor that is already gone has nothing to wake the wait with
		r.pids = append(r.pids, parsed.PID)
	}
	recorded := status.EffectiveState(parsed, l, alive, now).Recorded
	soon, silent := alive && parsed.State == "ready" && parsed.AnswersSoon(l, now), ""
	if alive && recorded == "ready" && parsed.Unanswered(l) {
		silent = unanswered(parsed)
		soon = *parsed.ControlDue && h.clock().Sub(r.began).Seconds() < status.ControlGraceS // a relaunch may be starting it again
	}
	var doc map[string]any
	_ = json.Unmarshal(sess.Raw, &doc)
	r.scale = status.TimeScaleN(parsed, recorded)
	if soon {
		r.serving = l.Serving
	}
	return &waitSession{doc: doc, raw: sess.Raw, state: recorded, alive: alive, soon: soon, silent: silent}, nil
}

// probe is one look at the condition (conditions.wait's probe).
func (r *waitRun) probe(ctx context.Context) *waitReport {
	h := r.h
	rep := &waitReport{}
	switch r.cond {
	case "file":
		return r.fileProbe(rep)
	case "run-done":
		return r.runDoneProbe(ctx, rep)
	case "cache-ready", "background-idle", "quiet":
		return r.background(ctx, rep)
	}
	s, err := r.session(ctx)
	if errors.Is(err, errNoRecord) {
		s, err = nil, nil
	}
	if err != nil {
		rep.refusal = cliFail("device-failed", "the device's session record could not be read; nothing was done", nil)
		return rep
	}
	if r.cond == "device-gone" {
		var pid any
		if s != nil && s.alive && s.doc["frames"] != nil && s.doc["frames"] != "" {
			got, serr := h.State.AppPID(ctx, r.as())
			if serr != nil {
				rep.refusal = stepRefusal(serr)
				return rep
			}
			if got != 0 {
				pid = got
				if got > 1 {
					r.pids = append(r.pids, got)
				}
			}
		}
		gone := s == nil || terminal(s.state) || !s.alive
		st := "none"
		if s != nil && s.state != "" {
			st = s.state
		}
		rep.seen.set("state", st)
		rep.seen.set("supervisor_alive", s != nil && s.alive)
		rep.seen.set("app_pid", pid)
		rep.done = gone && pid == nil
		return rep
	}
	stands := s != nil && s.alive && (s.state == "ready" || s.soon) // soon: the app is there, and what answers look and tap is on its way
	if !stands {
		r.endSeen = nil // somebody starts it again or it is down: the next look is the record's to ask for, not the restart's time
	}
	if s == nil || terminal(s.state) || !s.alive || unclaimedStandby(s.doc, s.alive) { // first-ui / ready on a device with nothing starting
		last := "none"
		if s != nil && s.state != "" {
			last = s.state
		}
		// `up &` and then `wait` sees the last session, or a spare, for as long as the `up` stages its app or waits in line
		if r.c != nil && r.c.UpUnderWay != nil && r.c.UpUnderWay(r.c.Device) {
			r.unstarted = h.clock()
			rep.seen.set("state", "an up is under way, no live session yet (last: "+last+")")
			return rep
		}
		if h.clock().Sub(r.unstarted).Seconds() < waitGraceS { // it may be about to ask, or has just ended
			rep.seen.set("state", "no live session yet (last: "+last+")")
			return rep
		}
		var raw []byte
		state, alive := "", false
		if s != nil {
			raw, state, alive = s.raw, s.state, s.alive
		}
		message, fields := logs.NoSession(raw, state, alive, r.device)
		extra := map[string]any{}
		for _, f := range fields {
			var v any
			_ = json.Unmarshal(f.Value, &v)
			extra[f.Key] = v
		}
		rep.stop = &waitStop{message: message, extra: extra}
		return rep
	}
	if stop := startFailed(s); stop != nil {
		rep.stop = stop
		return rep
	}
	if _, left := s.doc["relaunch_abandoned"].(map[string]any); left && s.state == "relaunching" { // nothing will make this one ready
		rep.stop = &waitStop{message: observe.RelaunchLeftText, extra: map[string]any{"why": "relaunch-abandoned"}, step: observe.RelaunchLeftStep()}
		return rep
	}
	firstUI := truthy(s.doc["first_ui"]) // the time of the first picture
	var upFor any
	if t, ok := s.doc["t_up"].(float64); ok && t != 0 {
		upFor = status.Round(float64(h.now().UnixNano())/1e9-t, 1)
	}
	rep.seen.set("state", s.state)
	rep.seen.set("first_ui", firstUI)
	rep.seen.set("up_for_s", upFor)
	if r.cond == "first-ui" && firstUI {
		rep.done = true
		return rep
	}
	if !stands || r.appGone(ctx, rep) { // an app that has ended answers nothing: that is said, not that its answer is missing
		return rep
	}
	if s.state != "ready" || r.cond == "ready" && s.soon {
		return rep
	}
	if r.cond == "ready" && s.silent == "" && r.h.DisplayHeld != nil && r.h.DisplayHeld(ctx, r.device) { // it may come back by itself: the wait goes on
		rep.seen.set("display", stalled)
		return rep
	}
	if r.cond == "ready" && s.silent != "" {
		rep.stop = &waitStop{message: s.silent, extra: map[string]any{"why": unansweredWhy}, step: unansweredNext(r.device)}
	}
	rep.done = true
	return rep
}

// startFailed is why the start of a session that is kept has failed, nil for any other: its app ended before the start was finished, or
// drew nothing in the time it had (it may still run then, and draw later: the answer says how to look). `up` answers both the same
// way; after `up --no-wait` this wait is who says it. A session with a relaunch on its record was made ready by that one.
func startFailed(s *waitSession) *waitStop {
	relaunches, _ := s.doc["relaunches"].([]any)
	if ui, known := s.doc["ui"].(bool); s.state != "ready" || !known || ui || len(relaunches) > 0 {
		return nil
	}
	if words := str(s.doc, "loader_next"); words != "" && !truthy(s.doc["app_exited_before_ui"]) { // the kit's own check refused this iOS: no picture will come
		return &waitStop{message: str(s.doc, "reason_ui"), extra: map[string]any{"why": "kit"}, step: nextstep.Words(words)}
	}
	stop := &waitStop{message: "no first screen in the time it had", extra: map[string]any{"why": "no-ui"}}
	if reason, _ := s.doc["reason_ui"].(string); reason != "" {
		stop.message = reason
	}
	if own := str(s.doc, "own_check"); own != "" { // Frostline's own check of its files ended it: no end of the app, whatever is known of its process
		stop.extra = map[string]any{"why": "own-check", "own_check": own}
		if picture := str(s.doc, "last_picture"); picture != "" {
			stop.extra["last_picture"] = picture
		}
		stop.step = nextstep.Frostline("doctor").Hint("take the device down if you started it, then start the app again; if it ends so again, doctor looks at the files")
		return stop
	}
	switch exit, ended := s.doc["app_exit"].(map[string]any); {
	case truthy(s.doc["touch_refused"]) && !ended: // it shows its picture and was refused its touches: only a new start helps
		stop.extra["why"], stop.step = "no-touch", nextstep.Frostline("relaunch").Hint("a new start of the app asks again")
	case truthy(s.doc["app_exited_before_ui"]):
		stop.extra["why"], stop.step = "app-exited", nextstep.Frostline("autopsy")
	case ended: // it drew nothing in its time and ended after that: the record's reason is still the first of the two
		stop.message += "; the app has ended since" + howEnded(exit)
		stop.extra["why"], stop.step = "app-exited", nextstep.Frostline("autopsy")
	default:
		stop.message += "; the app still runs"
		stop.step = nextstep.Frostline("look").Hint("what it shows now; autopsy says why it was late").Or(nextstep.Frostline("autopsy"))
	}
	for _, field := range []string{"app_exit", "last_picture"} {
		if v, ok := s.doc[field]; ok && v != nil {
			stop.extra[field] = v
		}
	}
	return stop
}

// howEnded is the signal or the exit status of a record's app_exit, in brackets as `up` writes it; "" when it knows neither.
func howEnded(exit map[string]any) string {
	if name := str(exit, "exit_signal"); name != "" {
		return " (" + name + ")"
	}
	if status, ok := exit["exit_status"].(float64); ok {
		return fmt.Sprintf(" (exit status %d)", int(status))
	}
	return ""
}

// appGone says that a ready session's app has ended: a session stays up after its app, and its record goes on saying ready. When nobody
// has started the app again within restartS, the report stops the wait: `frostline relaunch &` and then the wait is one step in a
// script, as `up &` is, and has as long for it.
func (r *waitRun) appGone(ctx context.Context, rep *waitReport) bool {
	if r.h.AppEnded == nil {
		return false
	}
	record, ended := r.h.AppEnded(ctx, r.device)
	if !ended {
		r.endSeen = nil
		return false
	}
	now := r.h.clock()
	if r.endSeen == nil {
		r.endSeen = &now
	}
	rep.seen.set("app_alive", false)
	if now.Sub(*r.endSeen).Seconds() >= r.restartS {
		end := observe.ReadAppEnd(record)
		extra := map[string]any{"why": "app-exited"}
		if len(record) != 0 {
			extra["app_exit"] = record
		}
		rep.stop = &waitStop{message: end.Text("the app ended") + ": its session is up, and there is no app in it to be ready", extra: extra,
			step: end.Next, class: "gone"} // its start was right (startFailed): it is no failed launch
	}
	return true
}

// untilRestart is what is left of the time an ended app has to be started again; a long time when the app runs.
func (r *waitRun) untilRestart() time.Duration {
	if r.endSeen == nil {
		return waitSafety
	}
	return max(time.Millisecond, time.Duration(r.restartS*float64(time.Second))-r.h.clock().Sub(*r.endSeen))
}

func stepRefusal(err error) *service.Failure {
	var f *ports.StopFailure
	if errors.As(err, &f) {
		return stepFailureOf(f)
	}
	return cliFail("device-failed", "the device runtime's records for wait could not be read", nil)
}

// readFailed is one failed read of the device runtime by a sampled condition: looked at again until reads have failed for
// readGraceS in a row, or the wait's own timeout ends it with the failure as the last thing seen. 12-16 .43 canary (lab 3): the
// session store answered nothing for ~14 s while the shared-cache build ended (two store reads refused after 10-11 s), and that
// one failed read ended a cache-ready wait with ok=False error=internal; the build was done 20 s later. Only a read nothing
// answered (internal, or no answer at all) is looked at again: any other class the runtime answered is final at once (12-17 .45
// canary: run-done on an unknown run answered not-found and waited out the grace, past the contract's 45 s).
func (r *waitRun) readFailed(rep *waitReport, err error) *waitReport {
	var f *ports.StopFailure
	if errors.As(err, &f) && f.Class != "internal" {
		rep.refusal = stepRefusal(err)
		return rep
	}
	now := r.h.clock()
	if r.readFail == nil {
		r.readFail = &now
	}
	if now.Sub(*r.readFail).Seconds() >= readGraceS {
		rep.refusal = stepRefusal(err)
		return rep
	}
	why := err.Error()
	if len(why) > 200 {
		why = strings.ToValidUTF8(why[:200], "")
	}
	rep.seen.set("runtime_read", "failed, looking again: "+why)
	return rep
}

// as is who the runtime's questions are asked as: the caller, on the device the wait reads.
func (r *waitRun) as() ports.RunAs { return r.h.asker(r.c) }

// runDoneProbe is a run, as the caller sees it: the runtime answers done or a stop.
func (r *waitRun) runDoneProbe(ctx context.Context, rep *waitReport) *waitReport {
	if f := r.c.ShutRun(r.arg, "the run --for run-done names"); f != nil { // it is a part of --for's text, which no check of the call's arguments reads
		rep.refusal = f
		return rep
	}
	got, err := r.h.State.RunDone(ctx, r.as(), r.arg)
	if err != nil {
		return r.readFailed(rep, err)
	}
	r.readFail = nil
	if got.Stop != nil {
		rep.stop = &waitStop{message: got.Stop.Message, extra: map[string]any{"why": got.Stop.Why}, step: nextstep.Frostline("run", "list")}
		if got.Run != "" {
			rep.stop.step = nextstep.Frostline("run", "show", got.Run)
		}
		return rep
	}
	rep.done = got.Done
	seen := make(map[string]any, len(got.Seen))
	for k, v := range got.Seen { // each value as the runtime printed it
		var x any
		decodeNumbers(v, &x)
		seen[k] = x
	}
	for _, k := range sortedKeys(seen) {
		rep.seen.set(k, seen[k])
	}
	return rep
}

func sortedKeys(m map[string]any) []string {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	for i := 1; i < len(keys); i++ { // a few keys: an insertion sort
		for j := i; j > 0 && keys[j] < keys[j-1]; j-- {
			keys[j], keys[j-1] = keys[j-1], keys[j]
		}
	}
	return keys
}

// background is the three conditions that read the background job and the shared cache.
func (r *waitRun) background(ctx context.Context, rep *waitReport) *waitReport {
	got, err := r.h.State.Background(ctx, r.as())
	if err != nil {
		return r.readFailed(rep, err)
	}
	r.readFail = nil
	var bg, sc map[string]any
	decodeNumbers(got.Job, &bg)
	decodeNumbers(got.Cache, &sc)
	if bg == nil {
		bg = map[string]any{}
	}
	if sc == nil {
		sc = map[string]any{}
	}
	job := "idle"
	if j, ok := bg["job"].(string); ok && j != "" {
		job = j
	}
	rep.seen.set("background", job)
	r.passProgress(rep, bg)
	rep.seen.set("eta_s", bg["eta_s"])
	rep.seen.set("shared_cache", sc["background"])
	rep.seen.set("last_launch", sc["last_launch"])
	for _, k := range []string{"eta_note", "since_s", "overdue_s", "holder_pid", "holder_alive", "holder_cpu_s", "waiting"} {
		if v, ok := bg[k]; ok {
			rep.seen.set(k, v)
		}
	}
	running, _ := bg["running"].(bool)
	if due := recordingDue(bg); due != "" { // nothing runs for it now, so the wait answers; whoever measures knows what may start, and when
		rep.seen.set("recording_due", due)
	}
	queued, _ := bg["queued"].(bool)
	if r.cond == "cache-ready" {
		ready := got.Ready
		if ready == nil {
			rep.stop = &waitStop{message: "this is the lab route: it has no shared-cache background build to wait for", extra: map[string]any{"why": "lab-route"}}
			return rep
		}
		failed := sc["background"] == "failed"
		if *ready && failed && !cacheBuildRunning(bg) && !queued {
			// the build published its generation and then failed (12-07 golden 4.38.33, lab 8): the key is admitted, but the passes
			// a finished build runs after it (load orders, the first-keyboard profile) did not; ok here hid that the build failed
			reason, _ := sc["reason"].(string)
			if reason == "" {
				reason = "the build recorded no reason"
			}
			rep.stop = cacheStop("shared-cache build failed: "+reason+" (the cache is admitted, but the build's load-order and "+
				"keyboard passes did not run)", "cache-failed", sc, cacheRetry())
			return rep
		}
		if *ready && !failed {
			rep.seen.set("admitted_key", sc["admitted_key"])
			rep.seen.set("background_running", running)
			rep.seen.set("background_queued", queued)
			rep.done = !cacheBuildRunning(bg) || r.buildPhoneTooLong()
			return rep
		}
		if !cacheBuildRunning(bg) && !queued {
			message, _ := sc["note"].(string)
			why := "cache-failed"
			if _, view := sc["uncached_views"]; view && !failed { // xct-dyld-cache: a launch view no build makes was refused its cache
				why = "view-uncached"
			} else if !failed {
				refused, isRefused := sc["refused"].(map[string]any)
				if givenUp, _ := refused["given_up"].(bool); !givenUp && r.startBuild(ctx, rep) {
					return rep
				}
				if isRefused { // built and published, and no launch takes it: the note says why
					why = "cache-refused"
				} else {
					message, why = "no shared-cache build is running or queued", "no-build"
				}
			}
			if message == "" {
				message = "shared-cache build failed"
			}
			rep.stop = cacheStop(message, why, sc, cacheRetry())
			if why == "cache-refused" && strings.Contains(saidNext(sc).Next, " wait ") { // it leads back here, and this wait's own build did not help
				rep.stop = &waitStop{message: message, extra: map[string]any{"why": why, "shared_cache": sc}, step: cacheReport()}
			}
			return rep
		}
	}
	if why := r.progr.stalled(bg, r.h.clock()); why != "" {
		rep.stop = &waitStop{message: why + ": waiting longer will not change it", extra: map[string]any{"why": "stalled", "background": bg},
			step: nextstep.Frostline("device", "list").Hint("it shows what runs on this box. A launch does not need the pass: an up works now. " +
				"A stuck pass ends with its process (PID " + pyS(bg["holder_pid"]) + "), which the administrator of the box can end")}
		return rep
	}
	switch r.cond {
	case "background-idle":
		rep.done = !running && !queued
	case "quiet":
		up := float64(got.DevicesUp)
		var busy []string
		if running {
			busy = append(busy, "background job: "+pyS(bg["job"]))
		}
		if queued {
			busy = append(busy, "a background job is queued: "+pyS(bg["job"]))
		}
		if up != 0 {
			busy = append(busy, fmt.Sprintf("%d device(s) up", int(up)))
		}
		done, held := r.quiet.update(len(busy) == 0, r.h.clock())
		rep.seen.set("devices_up", int(up))
		rep.seen.set("standbys", got.Standbys) // unclaimed warm-pool standbys: not devices up (#3015)
		rep.seen.set("quiet", len(busy) == 0)
		rep.seen.set("held_s", held)
		rep.seen.set("hold_s", r.quiet.holdS)
		if len(busy) > 0 {
			rep.seen.set("busy", strings.Join(busy, "; "))
		}
		rep.done = done
	}
	return rep
}

// place is where a load-order pass is: DONE of TOTAL apps looked at, SKIPPED of them already current, APP the one it is on, BEGAN
// when the pass started (frostline_core._bg_progress).
type place struct {
	app                         string
	done, total, skipped, began float64
}

// readPlace reads bg's progress; ok is false for none or a damaged one: numbers missing or out of range, or a start
// in the future.
func readPlace(bg map[string]any, now time.Time) (place, bool) {
	p, ok := bg["progress"].(map[string]any)
	if !ok {
		return place{}, false
	}
	var pl place
	var has [4]bool // JSON holds no NaN, and a number past float64 (1e999) is no number to fnum: has is false for it
	pl.done, has[0] = fnum(p, "done")
	pl.total, has[1] = fnum(p, "total")
	pl.began, has[2] = fnum(p, "began")
	if pl.skipped, has[3] = fnum(p, "skipped"); !has[3] {
		pl.skipped, has[3] = 0, true
	}
	pl.app = pyS(p["app"])
	nowS := float64(now.UnixNano()) / 1e9
	if !has[0] || !has[1] || !has[2] || pl.skipped < 0 || pl.skipped > pl.done || pl.done > pl.total || pl.total > placeMaxApps ||
		pl.began > nowS+60 {
		return place{}, false
	}
	return pl, true
}

// passProgress (bg-idle, 12-18) names where a load-order pass is, before the rest so a timeout's words carry it, and puts its eta
// from the pass's own pace into bg. MEASURED lab 8 on 0.1.0 (restore + install): the pass records every recently launched app,
// about 43 s each, and each 600 s background-idle wait timed out saying only "eta_s=None".
func (r *waitRun) passProgress(rep *waitReport, bg map[string]any) {
	pl, ok := readPlace(bg, r.h.now())
	if !ok {
		return
	}
	text := fmt.Sprintf("%d of %d apps done", int(pl.done), int(pl.total))
	if pl.skipped > 0 {
		text += fmt.Sprintf(" (%d already current)", int(pl.skipped))
	}
	rep.seen.set("progress", text+"; now "+pl.app)
	recorded := pl.done - pl.skipped // an app already current takes no time: the pace is the recorded ones'
	if recorded < 1 {
		bg["eta_s"], bg["eta_note"] = nil, "no app of this pass recorded yet: one takes about a minute"
		return
	}
	each := max(0, float64(r.h.now().UnixNano())/1e9-pl.began) / recorded
	bg["eta_s"] = status.Round(each*(pl.total-pl.done), 1)
	bg["eta_note"] = fmt.Sprintf("about %d s an app so far; at most %d to go", int(each), int(pl.total-pl.done))
}

// recordingDue says which hidden load-order recordings are due and when (frostline_core._bg_due), "" for none.
func recordingDue(bg map[string]any) string {
	due := obj(bg, "due")
	at, ok := fnum(due, "at")
	if !ok || at < 0 || at > 1<<40 {
		return ""
	}
	in, _ := fnum(due, "in_s")
	names, _ := due["apps"].([]any)
	what := make([]string, 0, dueNamesMax+1)
	for i, n := range names {
		if i == dueNamesMax {
			what = append(what, fmt.Sprintf("%d more", len(names)-i))
			break
		}
		what = append(what, pyS(n))
	}
	return fmt.Sprintf("%s (in %d s) unless a device is used before: %s", time.Unix(int64(at), 0).UTC().Format(time.RFC3339), int(in), strings.Join(what, ", "))
}

// startBuild starts the shared-cache build a cache-ready wait finds neither admitted, running, queued nor failed, once per wait, and
// says whether to look again: until the job it started has ended (its worker counts as running from its start, _bg_starting). The
// documented order is to wait for the cache, then launch; on a box whose first launch did not run (aws-graviton3, .39: the
// installer's failed) nothing had started the build, and the wait answered no-build until the next `up`.
func (r *waitRun) startBuild(ctx context.Context, rep *waitReport) bool {
	if r.build == nil {
		if r.h.Jobs == nil {
			return false
		}
		started, err := r.h.Jobs.Start(ctx, r.as(), ports.JobCacheBuild)
		if err != nil {
			return false
		}
		r.build = started.Exited
		rep.seen.set("build_started", true)
		return true
	}
	select {
	case <-r.build:
		return false
	default:
		return true
	}
}

// buildPhoneS is how long a cache-ready wait gives the build that made the cache to end. The cache is there as soon as the build's own phone
// has published it, some seconds before that phone has shown its app and is down again (7 s on 8 CPUs): the start that the wait is for would
// run beside it. A build that stands still there does not hold up a cache that launches can take.
const buildPhoneS = 60

func (r *waitRun) buildPhoneTooLong() bool {
	now := r.h.clock()
	if r.admitted == nil {
		r.admitted = &now
	}
	return now.Sub(*r.admitted).Seconds() >= buildPhoneS
}

// cacheBuildRunning is frostline_core._cache_build_running.
func cacheBuildRunning(bg map[string]any) bool {
	if v, ok := bg["build_running"].(bool); ok {
		return v
	}
	running, _ := bg["running"].(bool)
	job, _ := bg["job"].(string)
	return running && strings.HasPrefix(job, "shared-cache")
}

// stopped answers a wait whose condition can no longer come true.
func (h *Wait) stopped(c *service.Request, started time.Time, cond, arg string, hasArg bool, stop *waitStop, waited float64) service.Reply {
	why, _ := stop.extra["why"].(string)
	class := "error"
	switch why {
	case "never-started", "down", "minutes", "app-ended", "launch-failed", "ended", "standby", "supervisor-gone", "relaunch-abandoned":
		class = "no-session"
	case "app-exited", "no-ui", "kit", "own-check", "no-touch":
		class = "launch-failed" // as `up` answers it
	case "stalled":
		class = "stalled"
	case unansweredWhy:
		class = "launch-failed"
	}
	if stop.class != "" {
		class = stop.class
	}
	fields := map[string]json.RawMessage{}
	put := func(k string, v any) {
		if b, err := json.Marshal(v); err == nil {
			fields[k] = b
		}
	}
	for k, v := range stop.extra {
		put(k, v)
	}
	put("for", cond)
	put("waited_s", status.Round(waited, 2))
	if hasArg {
		put("arg", arg)
	}
	return h.refuseWait(c, started, class, stop.message, stop.step, fields)
}

// timedOut answers a wait that ran out of time.
func (h *Wait) timedOut(c *service.Request, started time.Time, cond, arg string, hasArg bool, timeout, waited float64, seen *seenRow) service.Reply {
	what := cond
	if hasArg {
		what += " " + arg
	}
	message := what + " did not happen within " + pyG(timeout) + " s (wall time); last seen: " + seen.brief()
	fields := map[string]json.RawMessage{}
	put := func(k string, v any) {
		if b, err := json.Marshal(v); err == nil {
			fields[k] = b
		}
	}
	put("for", cond)
	put("waited_s", status.Round(waited, 2))
	put("timeout_s", timeout)
	put("seen", seen.object())
	if hasArg {
		put("arg", arg)
	}
	return h.refuseWait(c, started, "timeout", message, waitLate(cond, arg), fields)
}

// refuseWait is frostline_core's Fail for `wait`: a class the error gate does not know (a stalled job, a condition that cannot
// come true) is answered as `internal` with the class it was, and exits 1.
func (h *Wait) refuseWait(c *service.Request, started time.Time, class, message string, next nextstep.Step, fields map[string]json.RawMessage) service.Reply {
	if class == "error" || class == "stalled" {
		if b, err := json.Marshal(class); err == nil {
			fields["original_error"] = b
		}
		internal := failWithRaw("internal", message, fields).WithStep(next)
		if class == "error" {
			internal.Default(nextstep.Frostline("autopsy"))
		}
		internal.Class = service.ClassFailed // a stalled job answers as internal and exits 1
		internal.Name = "internal"
		return h.refuseLaunch(c, "wait", started, internal)
	}
	return h.refuseLaunch(c, "wait", started, failWithRaw(class, message, fields).WithStep(next))
}

// waitLines is frostline_human.render for a wait: the shared cache's admission has its own line, the rest the generic one.
func waitLines(m status.Marks, o map[string]any) []string {
	if o["for"] == "cache-ready" {
		lines := []string{m.OK + " Shared cache is admitted after " + pyG(num(o, "waited_s")) + " s"}
		seen := obj(o, "seen")
		if running, _ := seen["background_running"].(bool); running || seen["background_queued"] == true {
			lines = append(lines, "  Background  "+pyS(seen["background"]))
		}
		return lines
	}
	parts := []string{}
	for _, k := range []string{"for", "waited_s", "seen", "arg"} {
		v, ok := o[k]
		if !ok {
			continue
		}
		if _, isMap := v.(map[string]any); isMap {
			continue
		}
		if len(parts) >= 4 {
			break
		}
		parts = append(parts, k+" "+pyS(v))
	}
	text := "wait"
	if len(parts) > 0 {
		text += " · " + strings.Join(parts, ", ")
	}
	lines := []string{m.OK + " " + text}
	if due, _ := obj(o, "seen")["recording_due"].(string); due != "" {
		lines = append(lines, "  A load-order recording is due "+due)
	}
	return lines
}

// waitSeconds is --timeout of a host condition: a plain number of wall seconds (the app-time spellings are the screen forms').
func waitSeconds(v *schema.NumberOrText) (float64, bool) {
	if v.Number == nil {
		return 0, false
	}
	return *v.Number, true
}

// Native is wait, ready to register: it changes nothing and a repeat waits again. A call that reads the screen has the screen
// forms' usage checks before the device is asked.
func (h *Wait) Native() service.Native {
	n := service.Native{Name: "wait", Handle: h.Handle, Repeat: service.ReadOnly}
	if h.Screen.Is != nil && h.Screen.Handle != nil && h.Screen.Usage != nil {
		n.Usage = h.Screen.Usage
	}
	return n
}

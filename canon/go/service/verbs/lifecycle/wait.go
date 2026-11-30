package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"os"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/logs"
	"frostline/domain/observe"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
)

// The words and the clock of `wait` (frostline_wait.py): a poll every quarter second, every second after forty polls, and the
// seconds a `wait` beside an `up` gives the launch to publish its session.
// maxWaitS bounds --timeout: a day is longer than any wait means and keeps the poll interval arithmetic in range.
const maxWaitS = 86400.0

const (
	waitDefaultTimeoutS = 300.0
	waitPeriod          = 250 * time.Millisecond
	waitSlowPolls       = 40
	waitGraceS          = 8.0
	// waitStepPeriod is how often a condition that asks the device runtime (a file, a run, the shared cache) is polled: each ask
	// is a process.
	waitStepPeriod = time.Second
	stallQuietS    = 120.0 // a job that is overdue and used no CPU for this long is reported as stalled
	stallMinOverS  = 300.0
	cacheRetry     = "frostline setup   (retry the shared cache build), then frostline wait --for cache-ready"
)

var waitConditions = []string{"first-ui", "ready", "device-gone", "cache-ready", "background-idle", "quiet", "run-done", "file"} //nolint:gochecknoglobals // a constant table

var waitAliases = map[string]string{"home": "ready", "up": "ready", "down": "device-gone", "gone": "device-gone", "cache": "cache-ready", //nolint:gochecknoglobals // a constant table
	"idle": "background-idle", "job": "run-done", "run": "run-done", "first-frame": "first-ui"}

var waitAliasNames = []string{"home", "up", "down", "gone", "cache", "idle", "job", "run", "first-frame"} //nolint:gochecknoglobals // a constant table

var waitNext = map[string]string{ //nolint:gochecknoglobals // a constant table
	"first-ui":        "frostline status   (the boot stage reached); frostline doctor --last if it never draws",
	"ready":           "frostline status   (the boot stage reached); frostline screenshot shows what is drawn",
	"device-gone":     "frostline down   (if nobody stopped it); frostline devices shows what is still up",
	"cache-ready":     "frostline status   (shared_cache and background); the build can take 30 minutes after an install or update",
	"background-idle": "frostline status   (which background job runs and its eta)",
	"quiet":           "frostline status   (which background job runs and its eta); frostline ps   (which devices are up)",
	"run-done":        "frostline run show %s   (its state now); frostline down ends a live session",
	"file":            "ls -la %s   (who writes it?)",
}

// Wait serves `frostline wait --for CONDITION` (frostline_commands/conditions.wait): block until something is true, answer what
// was seen, fail on a timeout with the last thing seen and what to run next. The session's own conditions are read from the
// core's records; the ones that ask the device runtime (a file as the caller, a run, the shared cache and the background job)
// ask `_host-step`.
type Wait struct {
	Sleep func(ctx context.Context, d time.Duration) bool
	Clock func() time.Time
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
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-t.C:
		return true
	case <-ctx.Done():
		return false
	}
}

// waitUsage is a refusal of how `wait` was called.
func (h *Wait) waitUsage(c *service.Request, started time.Time, message, next string) service.Reply {
	f := &ports.StopFailure{Class: "usage", Message: message}
	if next != "" {
		f.Fields = map[string]json.RawMessage{"next": rawString(next)}
	}
	return h.refuseLaunch(c, "wait", started, f)
}

func rawString(s string) json.RawMessage {
	b, _ := json.Marshal(s)
	return b
}

// parseWait is frostline_wait.parse: the condition and its argument.
func parseWait(words []string) (cond, arg string, hasArg bool, err string) {
	if len(words) == 0 {
		return "", "", false, "wait --for needs a condition: " + strings.Join(waitConditions, ", ")
	}
	cond = words[0]
	if len(words) > 1 {
		arg, hasArg = words[1], true
	}
	if before, after, found := strings.Cut(cond, ":"); found && !hasArg {
		cond, arg, hasArg = before, after, true
	}
	if to, ok := waitAliases[cond]; ok {
		cond = to
	}
	if !contains(waitConditions, cond) {
		hint := ""
		if near := observe.CloseMatches(cond, append(append([]string{}, waitConditions...), waitAliasNames...), 1, 0.6); len(near) > 0 {
			hint = " (did you mean " + near[0] + "?)"
		}
		return "", "", false, "no condition " + pyRepr(cond) + hint + "; conditions: " + strings.Join(waitConditions, ", ")
	}
	needs := map[string]string{"run-done": "NAME", "file": "PATH"}
	if name, ok := needs[cond]; ok && (!hasArg || arg == "") {
		return "", "", false, "wait --for " + cond + " needs " + name + ": frostline wait --for " + cond + " " + name
	}
	if _, ok := needs[cond]; !ok && hasArg && arg != "" {
		return "", "", false, "wait --for " + cond + " takes no argument (got " + pyRepr(arg) + ")"
	}
	if len(words) > 2 {
		return "", "", false, "wait --for takes one condition (got " + strings.Join(words, " ") + ")"
	}
	return cond, arg, hasArg && arg != "", ""
}

func contains(list []string, s string) bool {
	for _, x := range list {
		if x == s {
			return true
		}
	}
	return false
}

// pyRepr is repr() of a str.
func pyRepr(s string) string {
	if strings.Contains(s, "'") && !strings.Contains(s, `"`) {
		return `"` + s + `"`
	}
	return "'" + strings.ReplaceAll(strings.ReplaceAll(s, `\`, `\\`), "'", `\'`) + "'"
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

// waitStop is a condition that can no longer come true (frostline_wait.Stop): its words and what it adds to the answer.
type waitStop struct {
	extra   map[string]any
	message string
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
	cpu         *float64
	tCPU, tGone *time.Time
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
	started time.Time
	h       *Wait
	c       *service.Request
	progr   progress
	arg     string
	cond    string
	quiet   quietHold
	device  string
	w       who
	scale   int
}

// waitReport is what one poll saw.
type waitReport struct {
	stop    *waitStop
	refusal *ports.StopFailure
	denial  *authz.Denial
	seen    seenRow
	done    bool
}

// Handle answers one wait call.
func (h *Wait) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	var words []string
	timeout, holdArg := waitDefaultTimeoutS, (*float64)(nil)
	if args, ok := typedArgs[schema.WaitArgs](c.Args); ok {
		words = args.Cond
		if args.Timeout != nil {
			timeout = *args.Timeout
		}
		holdArg = args.Hold
	}
	cond, arg, hasArg, perr := parseWait(words)
	if perr != "" {
		return h.waitUsage(c, started, perr, "frostline wait --help"), nil
	}
	timeout = min(timeout, maxWaitS)
	if math.IsNaN(timeout) || math.IsInf(timeout, 0) || timeout < 0 {
		return h.waitUsage(c, started, "--timeout must be a finite number of seconds, 0 or greater", ""), nil
	}
	if holdArg != nil && (cond != "quiet" || math.IsNaN(*holdArg) || math.IsInf(*holdArg, 0) || *holdArg < 0) {
		return h.waitUsage(c, started, "--hold S (seconds, 0 or more) goes with --for quiet", "frostline wait --for quiet --hold 180"), nil
	}
	run := &waitRun{h: h, c: c, w: h.who(c), cond: cond, arg: arg, started: started, scale: 1}
	if holdArg != nil {
		run.quiet.holdS = *holdArg
	}
	run.device = h.deviceOf(c, run.w)
	loopStart := h.clock()
	polls := 0
	var seen seenRow
	for {
		polls++
		rep := run.probe(ctx, loopStart)
		if rep.refusal != nil {
			return h.refuseLaunch(c, "wait", started, rep.refusal), nil //nolint:nilerr // the refusal is the answer
		}
		if rep.denial != nil {
			return h.refuseLaunch(c, "wait", started, denialFailure(rep.denial)), nil //nolint:nilerr // the denial is the answer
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
		if cond == "file" || cond == "run-done" || cond == "cache-ready" || cond == "background-idle" || cond == "quiet" {
			period = max(period, waitStepPeriod)
		}
		if !h.sleep(ctx, min(period, time.Duration((timeout-waited)*float64(time.Second)))) {
			return service.Reply{}, failure(wire.CodeDeadline, "the wait was cut short by its call's deadline")
		}
	}
}

// deviceOf is the device a wait reads: the one named, else the caller's own default on a team box, else the solo session.
func (h *Wait) deviceOf(c *service.Request, w who) string {
	if d := string(c.Device); d != "" {
		return d
	}
	if w.Team && w.Account != "" {
		return authz.DefaultDevice(w.Account, h.Facts)
	}
	return ""
}

// denialFailure is the read gate's refusal as `require_read` raised it.
func denialFailure(d *authz.Denial) *ports.StopFailure {
	next := d.Next
	if next == "" && !d.NotStarted {
		next = "write under /tmp, e.g. frostline wait /tmp/out"
	}
	f := &ports.StopFailure{Class: d.Class(), Message: d.Message}
	if next != "" {
		f.Fields = map[string]json.RawMessage{"next": rawString(next)}
	}
	return f
}

// session is the selected device's record as read_session gives it, with the read gate applied: its state as a caller sees it, whether its
// supervisor lives, and the record. A device with no record answers nil.
type waitSession struct {
	doc   map[string]any
	state string
	raw   []byte
	alive bool
}

func (r *waitRun) session(ctx context.Context) (*waitSession, *authz.Denial, error) {
	h := r.h
	if h.StatusHost == nil {
		return nil, nil, errors.New("no status host")
	}
	device, account := r.device, ""
	if r.w.Team && r.w.Account != "" {
		account = r.w.Account
	}
	key := device
	if key == "" {
		key = "solo"
	}
	sess, err := h.StatusHost.Session(ctx, key, account)
	subject := authz.StatusSubject{Device: key}
	switch {
	case err == nil:
		subject.HasSession, subject.RunOwner = true, sess.Owner
	case errors.Is(err, ports.ErrStatusOwner):
		subject.HasSession = true
	case errors.Is(err, os.ErrNotExist):
	default:
		return nil, nil, fmt.Errorf("read session: %w", err)
	}
	if d := authz.ReadDenial(authz.Caller{Account: r.w.Account, Team: r.c.Team}, subject, r.c.RunOwnerOnly, h.Facts); d != nil {
		return nil, d, nil
	}
	if !subject.HasSession || err != nil {
		return nil, nil, nil //nolint:nilerr // another member's run was refused above; an absent one has no record
	}
	parsed, perr := status.ParseSession(sess.Raw)
	if perr != nil {
		return nil, nil, fmt.Errorf("read session: %w", perr)
	}
	now := float64(h.now().UnixNano()) / 1e9
	l := h.StatusHost.Liveness(parsed.PID, parsed.ID)
	alive := status.SupervisorAlive(parsed, l, now)
	recorded, _ := status.EffectiveState(parsed, l, alive, now)
	var doc map[string]any
	_ = json.Unmarshal(sess.Raw, &doc)
	r.scale = status.TimeScaleN(parsed, recorded)
	return &waitSession{doc: doc, raw: sess.Raw, state: recorded, alive: alive}, nil, nil
}

// probe is one look at the condition (conditions.wait's probe).
func (r *waitRun) probe(ctx context.Context, loopStart time.Time) *waitReport {
	h := r.h
	rep := &waitReport{}
	switch r.cond {
	case "file":
		return r.stepProbe(ctx, rep, "file")
	case "run-done":
		return r.stepProbe(ctx, rep, "run-done")
	case "cache-ready", "background-idle", "quiet":
		return r.background(ctx, rep)
	}
	s, denial, err := r.session(ctx)
	if err != nil {
		rep.refusal = &ports.StopFailure{Class: "device-failed", Message: "the device's session record could not be read; nothing was done"}
		return rep
	}
	if denial != nil {
		rep.denial = denial
		return rep
	}
	if r.cond == "device-gone" {
		var pid any
		if s != nil && s.alive && s.doc["frames"] != nil && s.doc["frames"] != "" {
			got, serr := r.step(ctx, "app-pid")
			if serr != nil {
				rep.refusal = stepRefusal(serr)
				return rep
			}
			_ = json.Unmarshal(got["app_pid"], &pid)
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
	if s == nil || terminal(s.state) || !s.alive { // first-ui / ready on a device with nothing starting
		last := "none"
		if s != nil && s.state != "" {
			last = s.state
		}
		if h.clock().Sub(loopStart).Seconds() < waitGraceS { // `up &` then `wait` saw the previous, ended session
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
	firstUI, _ := s.doc["first_ui"].(bool)
	var upFor any
	if t, ok := s.doc["t_up"].(float64); ok && t != 0 {
		upFor = status.Round(float64(h.now().UnixNano())/1e9-t, 1)
	}
	rep.seen.set("state", s.state)
	rep.seen.set("first_ui", firstUI)
	rep.seen.set("up_for_s", upFor)
	if r.cond == "first-ui" {
		rep.done = firstUI || s.state == "ready"
	} else {
		rep.done = s.state == "ready"
	}
	return rep
}

func stepRefusal(err error) *ports.StopFailure {
	var f *ports.StopFailure
	if errors.As(err, &f) {
		return f
	}
	return &ports.StopFailure{Class: "device-failed", Message: "the device runtime's records for wait could not be read"}
}

func (r *waitRun) step(ctx context.Context, phase string, flags ...string) (map[string]json.RawMessage, error) {
	return r.h.step(ctx, r.c, phase, flags...)
}

// stepProbe is a file or a run, as the caller sees it: the device runtime answers done or a stop.
func (r *waitRun) stepProbe(ctx context.Context, rep *waitReport, phase string) *waitReport {
	got, err := r.step(ctx, phase, "--arg="+r.arg)
	if err != nil {
		rep.refusal = stepRefusal(err)
		return rep
	}
	if raw, ok := got["stop"]; ok {
		var extra map[string]any
		_ = json.Unmarshal(raw, &extra)
		if extra == nil {
			extra = map[string]any{}
		}
		message, _ := extra["message"].(string)
		delete(extra, "message")
		if name, ok := got["run"]; ok {
			var run string
			_ = json.Unmarshal(name, &run)
			extra["next"] = "frostline run show " + run
		} else if why, _ := extra["why"].(string); why == "denied" {
			extra["next"] = "frostline wait --for file PATH   (PATH inside one of your own devices)"
		}
		rep.stop = &waitStop{message: message, extra: extra}
		return rep
	}
	_ = json.Unmarshal(got["done"], &rep.done)
	var seen map[string]any
	decodeNumbers(got["seen"], &seen)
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
	got, err := r.step(ctx, "background")
	if err != nil {
		rep.refusal = stepRefusal(err)
		return rep
	}
	var bg, sc map[string]any
	decodeNumbers(got["background"], &bg)
	decodeNumbers(got["shared_cache"], &sc)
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
	rep.seen.set("eta_s", bg["eta_s"])
	rep.seen.set("shared_cache", sc["background"])
	rep.seen.set("last_launch", sc["last_launch"])
	for _, k := range []string{"since_s", "overdue_s", "holder_pid", "holder_alive", "holder_cpu_s"} {
		if v, ok := bg[k]; ok {
			rep.seen.set(k, v)
		}
	}
	running, _ := bg["running"].(bool)
	queued, _ := bg["queued"].(bool)
	if r.cond == "cache-ready" {
		var ready *bool
		_ = json.Unmarshal(got["ready"], &ready)
		if ready == nil {
			rep.stop = &waitStop{message: "this is the lab route: it has no shared-cache background build to wait for", extra: map[string]any{"why": "lab-route"}}
			return rep
		}
		if *ready {
			rep.seen.set("admitted_key", sc["admitted_key"])
			rep.seen.set("background_running", running)
			rep.seen.set("background_queued", queued)
			rep.done = true
			return rep
		}
		if !cacheBuildRunning(bg) && !queued {
			failed := sc["background"] == "failed"
			message, _ := sc["note"].(string)
			why := "cache-failed"
			if !failed {
				message, why = "no shared-cache build is running or queued", "no-build"
			}
			if message == "" {
				message = "shared-cache build failed"
			}
			next, _ := sc["next"].(string)
			if next == "" {
				next = cacheRetry
			}
			rep.stop = &waitStop{message: message, extra: map[string]any{"why": why, "shared_cache": sc, "next": next}}
			return rep
		}
	}
	if why := r.progr.stalled(bg, r.h.clock()); why != "" {
		holderPID := pyS(bg["holder_pid"])
		rep.stop = &waitStop{message: why + ": waiting longer will not change it", extra: map[string]any{"why": "stalled", "background": bg,
			"next": "frostline ps   (what runs on this box); a launch does not need the pass: frostline up works now. A stuck pass ends with its process: kill " + holderPID + " as the service user"}}
		return rep
	}
	switch r.cond {
	case "background-idle":
		rep.done = !running && !queued
	case "quiet":
		var up float64
		_ = json.Unmarshal(got["devices_up"], &up)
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
	case "never-started", "down", "minutes", "launch-failed", "ended", "supervisor-gone":
		class = "no-session"
	case "stalled":
		class = "stalled"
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
	return h.refuseWait(c, started, class, stop.message, fields)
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
	next := waitNext[cond]
	next = strings.Replace(next, "%s", arg, 1)
	put("next", next)
	if hasArg {
		put("arg", arg)
	}
	return h.refuseWait(c, started, "timeout", message, fields)
}

// refuseWait is frostline_core's Fail for `wait`: a class the error gate does not know (a stalled job, a condition that cannot
// come true) is answered as `internal` with the class it was, and exits 1.
func (h *Wait) refuseWait(c *service.Request, started time.Time, class, message string, fields map[string]json.RawMessage) service.Reply {
	if class == "error" || class == "stalled" {
		if b, err := json.Marshal(class); err == nil {
			fields["original_error"] = b
		}
		if _, ok := fields["next"]; !ok && class == "error" {
			fields["next"] = rawString("frostline doctor --last")
		}
		rep := h.refuseLaunch(c, "wait", started, &ports.StopFailure{Class: "internal", Message: message, Fields: fields})
		rep.Code = 1
		return rep
	}
	return h.refuseLaunch(c, "wait", started, &ports.StopFailure{Class: class, Message: message, Fields: fields})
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
	return []string{m.OK + " " + text}
}

// Native is wait, ready to register: it changes nothing and a repeat waits again.
func (h *Wait) Native() service.Native {
	return service.Native{Name: "wait", Handle: h.Handle, Repeat: service.ReadOnly, Gate: service.LateRead}
}

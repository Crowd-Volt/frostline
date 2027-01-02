//go:build linux

package run

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"os"
	"strconv"
	"strings"
	"time"

	"frostline/codemode"
	"frostline/codemode/brokercmd"
	"frostline/codemode/runjson"
	"frostline/codemode/runpolicy"
	"frostline/codemode/typecheck"
	"frostline/domain/lazyre"
	"frostline/domain/nextstep"
	"frostline/internal/metrolog"
)

// ErrCancelled is the cause a run's context ends with when a signal stops the `frostline run` it is (coderun's Shell): the run tears
// down as at its deadline and says it was cancelled (frostline_run.RunTerminated).
var ErrCancelled = errors.New("the run was cancelled")

// cancelled is the signal that ended ctx (ErrCancelled), or nil.
func cancelled(ctx context.Context) error {
	if cause := context.Cause(ctx); errors.Is(cause, ErrCancelled) {
		return cause
	}
	return nil
}

// MaxScriptBytes bounds a script (frostline_run.MAX_SCRIPT_BYTES).
const MaxScriptBytes = 64 << 10

// Request is one script to run (frostline_run.run_script's arguments).
type Request struct {
	Token         runjson.Object // the delegated authority the run acts under, nil for the account's own
	Script        string
	Lang          string // js or ts
	Check         string // the name of the saved check that the script is; "": a free script
	Device        string
	Lent          string // FROSTLINE_RUN_LENT_LOCK: the nonce of a parent run that lends this device (fl.each)
	Timeout       float64
	Wait          float64
	OutTokens     int
	MaxCalls      int // 0: MaxCalls; fl.each's child gets its share of the parent's
	CaptureImages bool
	Each          bool // a run of fl.each's child
}

// Outcome is what the broker says of a run once its worker has ended.
type Outcome struct {
	FirstFailed runjson.Object // the failure that ended the run, with its fields for the reply
	Trace       []json.RawMessage
	Images      []json.RawMessage
	Calls       int
	LimitHit    bool
}

// Env is what a run needs from its caller: the account's state, its kit, the warm worker and the inner calls.
type Env struct {
	Take       func(ctx context.Context, prelude string) (*Worker, error) // a worker started with prelude (codemode.KitPrelude)
	DevicesUp  func() int
	RunSession func(ctx context.Context, runID string) (runjson.Object, bool) // the core's copy of a run's session record
	Console    func(ctx context.Context, device string) metrolog.Source       // BrokerOptions.Console
	Printed    func(ctx context.Context, device string) []metrolog.Own        // BrokerOptions.Printed
	Places     func(ctx context.Context, device string, log []byte) []byte    // BrokerOptions.Places
	Project    ProjectCall                                                    // BrokerOptions.Project
	Exec       *Exec
	Checked    *Checked
	State      string // StateDir
	Kit        string
	Front      string // the kit's front binary (fl.each runs `_each` through it)
	Session    string // the agent session the run acts for (FROSTLINE_SESSION when valid)
	Policy     string // the code-mode policy file (PolicyFile)
	Journal    bool
}

var unsafeKind = lazyre.New(`[^A-Za-z0-9_-]`)

// Run runs one script and returns frostline run's JSON result (frostline_run.run_script).
func Run(ctx context.Context, env *Env, req *Request) (result runjson.Object) {
	lang := req.Lang
	if lang == "" {
		lang = "js"
	}
	plain := func(message string) map[string]any {
		return map[string]any{"ok": false, "cmd": "run", "error": "usage", "message": message}
	}
	switch {
	case lang != "js" && lang != "ts":
		return plain("language must be js or ts")
	case strings.TrimSpace(req.Script) == "":
		return plain("script must be non-empty JavaScript or TypeScript text")
	case len(req.Script) > MaxScriptBytes:
		return plain(fmt.Sprintf("script exceeds %d bytes", MaxScriptBytes))
	case !(req.Timeout >= 0.5 && req.Timeout <= MaxTimeoutS):
		return plain("timeout must be between 0.5 and " + runjson.G(MaxTimeoutS) + " s")
	case !(req.Wait >= 0 && req.Wait <= MaxTimeoutS):
		return plain("wait must be between 0 and " + runjson.G(MaxTimeoutS) + " s")
	}
	outCap, ok := OutputBudget(req.OutTokens)
	if !ok {
		return plain(fmt.Sprintf("out_tokens must be between %d and %d", MinOutTokens, MaxOutTokens))
	}
	failure := func(kind, message string, fields map[string]any) map[string]any {
		if stopped := cancelled(ctx); stopped != nil { // a signal, whatever failed after it
			kind, message = "cancelled", stopped.Error()
		}
		return CapResult(withSandboxNext(merged(map[string]any{"ok": false, "cmd": "run", "error": kind, "message": message}, fields)), outCap)
	}
	if allowed, why := Policy(env.Policy); !allowed {
		return failure("disabled", why, nil)
	}
	if err := runpolicy.RequireIdentity(req.Token); err != nil {
		return failure("permission", refusalMessage(err), nil)
	}
	var id [6]byte
	_, _ = rand.Read(id[:])
	runID := "r-" + hex.EncodeToString(id[:])
	maxCalls := MaxCalls
	if req.MaxCalls > 0 {
		maxCalls = min(maxCalls, req.MaxCalls)
	}
	env.Exec.Timeout = req.Timeout // the admission's own calls (the devices up) run within the run's time
	env.Exec.Start(time.Now().Add(time.Duration(req.Timeout*float64(time.Second))), runID)
	locks, busy := Acquire(ctx, &Admission{State: env.State, Device: req.Device, RunID: runID, Session: env.Session, Lent: req.Lent,
		Wait: time.Duration(req.Wait * float64(time.Second)), DevicesUp: env.DevicesUp})
	if locks == nil {
		return CapResult(BusyResult(req.Device, busy, env.Session), outCap)
	}
	defer locks.Release()
	broker, err := NewBroker(&BrokerOptions{Caller: env.Exec, RunSession: env.RunSession, Console: env.Console, Printed: env.Printed, Places: env.Places, Project: env.Project, Token: req.Token, RunID: runID, Device: req.Device, State: env.State,
		Session: env.Session, Front: env.Front, Kit: env.Kit, Check: req.Check, Timeout: req.Timeout, MaxCalls: maxCalls, Journal: env.Journal,
		CaptureImages: req.CaptureImages, Each: req.Each, Environ: env.Exec.Inherited()})
	if err != nil {
		return failure("permission", refusalMessage(err), nil)
	}
	defer func() { // a panic here fails the run, not the process: the worker is killed and the run's locks released (defers)
		if recovered := recover(); recovered != nil {
			broker.Teardown(context.WithoutCancel(ctx))
			result = failure("internal", panicked(recovered), map[string]any{"run_id": runID})
		}
	}()
	refused, typed, checkMS := check(ctx, env, broker, req, lang)
	if req.Lang != "" {
		lang = req.Lang // the check found types in it
	}
	if refused != nil {
		if env.Journal {
			row := map[string]any{"ts": nowSeconds(), "kind": "run", "run_id": runID, "device": nullable(req.Device), "calls": 0,
				"ok": false, "error": "type", "typecheck": "refused"}
			if checkMS != nil {
				row["typecheck_ms"] = checkMS
			}
			AppendJournal(env.State, row)
		}
		fields := merged(refused, map[string]any{"run_id": runID, "calls": 0})
		delete(fields, "error")
		delete(fields, "message")
		return failure(stringOf(refused["error"], "type"), stringOf(refused["message"], "the script did not type-check"), fields)
	}
	started := time.Now()
	deadline := started.Add(time.Duration(req.Timeout * float64(time.Second)))
	env.Exec.Start(deadline, runID)
	broker.opts.Deadline = deadline
	runCtx, cancel := context.WithDeadline(ctx, deadline)
	defer cancel()
	prelude, err := codemode.KitPrelude(env.Kit)
	if err != nil {
		return failure("sandbox-unavailable", err.Error(), nil)
	}
	marked := broker.startMark(runCtx)
	worker, err := env.Take(runCtx, prelude)
	if err != nil {
		return failure("sandbox-unavailable", err.Error(), nil)
	}
	defer worker.Kill()
	if err = worker.Contained(runCtx); err != nil {
		return failure("sandbox-unavailable", err.Error(), way(map[string]any{"phase": "systemd-user-scope"},
			nextstep.Words("run it from a login with an active systemd user manager and delegated cgroup controllers")))
	}
	wall := int(time.Until(deadline).Milliseconds())
	if wall < 1 {
		return failure("timeout", "the run used up its "+timeoutAdviceS(req.Timeout)+" during startup", nil)
	}
	boot := &Boot{Script: codemode.GuestBody(req.Script), OriginMS: started.UnixMilli(), Lang: lang, WallMS: wall,
		Output: launchOutput} // the error that a script dies of stands behind all it printed: finish cuts the script's own output
	<-marked
	pumped := make(chan Pumped, 1)
	go func() { pumped <- Pump(runCtx, worker, boot, broker) }()
	timedOut := Wait(runCtx, worker)
	var ended Pumped
	grace, stopGrace := context.WithTimeout(context.WithoutCancel(ctx), pumpGrace(timedOut))
	select {
	case ended = <-pumped:
	case <-grace.Done():
	}
	stopGrace()
	broker.Teardown(ctx)
	status, stdout, truncated, stderr := worker.Result()
	return finish(ctx, env, broker, &finished{runID: runID, req: req, started: started, status: status, stdout: stdout, truncated: truncated,
		stderr: stderr, timedOut: timedOut, ended: ended, typed: typed, checkMS: checkMS, outCap: outCap, maxCalls: maxCalls, cancelled: cancelled(ctx)})
}

// pumpGrace is how long the run waits for an inner call still in flight after its worker ended (the teardown must know a take
// it started).
func pumpGrace(timedOut bool) time.Duration {
	if timedOut {
		return 5 * time.Second
	}
	return 2 * time.Second
}

func nowSeconds() float64 { return float64(time.Now().UnixNano()) / 1e9 }

func refusalMessage(err error) string {
	if refused, ok := err.(*runpolicy.Refused); ok { //nolint:errorlint // the package's own type
		return refused.Message
	}
	return err.Error()
}

var namesDevices = lazyre.New(`\bon\s*\(|\bd\s*\??\.\s*all\s*\(`)

// check is the type check of the whole script before its first call (frostline_run.type_check): the refused run's fields, or
// what the run's reply gains, and for a check this run made (not a cached answer) how long each stage of it took, for the journal.
// A check that cannot be made never blocks the run. req.Lang becomes the language that the check found the script to be in.
func check(ctx context.Context, env *Env, broker *Broker, req *Request, lang string) (refused, reply, stages map[string]any) {
	request := &typecheck.Request{Script: req.Script, Lang: lang, Device: req.Device}
	if namesDevices.MatchString(req.Script) {
		if names := broker.deviceNames(ctx); names != nil {
			request.Devices = &names
		}
	}
	answer, fresh, err := env.Checked.Ask(ctx, request)
	if err != nil {
		return nil, map[string]any{"typecheck": "unavailable", "typecheck_reason": "the broker could not ask: " + err.Error()}, nil
	}
	decoded, ok := runjson.DecodeObject(answer)
	if !ok {
		return nil, map[string]any{"typecheck": "unavailable", "typecheck_reason": "the broker could not ask: ValueError"}, nil
	}
	if found, isText := decoded["lang"].(string); isText && found != "" {
		req.Lang = found
	}
	if fresh {
		stages, _ = decoded["stages_ms"].(map[string]any)
	}
	if found, isObject := decoded["refused"].(map[string]any); isObject && len(found) > 0 {
		return found, nil, stages
	}
	typed, _ := decoded["reply"].(map[string]any)
	return nil, typed, stages
}

// NewCheck is the check a run's Checked caches: the type check in this process, the compiler in its own jail, whose front starts
// with ENVIRON (nil: this process's).
func NewCheck(kit string, environ []string) func(context.Context, *typecheck.Request) ([]byte, error) {
	return func(ctx context.Context, request *typecheck.Request) ([]byte, error) {
		self, err := os.Executable()
		if err != nil {
			return nil, err
		}
		return brokercmd.Check(ctx, request, kit, &typecheck.Pinned{Folder: brokercmd.CompilerFolder(kit), Self: self, Jail: brokercmd.JailCommand,
			Env: environ})
	}
}

// NewWarmCheck is NewCheck for a session that runs many scripts: its compiler stays running between checks
// (typecheck.Warm). prepare starts it ahead of the session's first new script; stop ends it.
func NewWarmCheck(kit string, environ []string) (check func(context.Context, *typecheck.Request) ([]byte, error),
	prepare func(context.Context), stop func()) {
	self, selfErr := os.Executable()
	warm := newWarm(kit, self, environ)
	check = func(ctx context.Context, request *typecheck.Request) ([]byte, error) {
		if selfErr != nil {
			return nil, selfErr
		}
		return brokercmd.Check(ctx, request, kit, warm)
	}
	prepare = func(ctx context.Context) {
		if selfErr != nil {
			return
		}
		bounded, cancel := context.WithTimeout(ctx, 10*time.Second)
		defer cancel()
		_ = brokercmd.Prepare(bounded, kit, warm) // a checker that did not start is the first check's to start; it says why
	}
	return check, prepare, func() { _ = warm.Close() } // a checker that did not end cleanly is killed with its process group regardless
}

// newWarm is one session's own warm checker: never shared with another session, whose checks would then find it busy and whose
// end would end it. It holds one of the account's warm seats while it runs.
var newWarm = func(kit, self string, environ []string) *typecheck.Warm { //nolint:gochecknoglobals // a test counts the checkers made
	return &typecheck.Warm{Cold: &typecheck.Pinned{Folder: brokercmd.CompilerFolder(kit), Self: self, Jail: brokercmd.JailCommand, Env: environ},
		Seat: brokercmd.WarmSeat(os.Getenv("XDG_RUNTIME_DIR"))}
}

// finished is how a run's worker ended, for its reply.
type finished struct {
	started   time.Time
	cancelled error // the run's context was ended by a signal (ErrCancelled), not its deadline
	req       *Request
	typed     map[string]any
	checkMS   map[string]any // the check's stages_ms when this run made it
	ended     Pumped
	runID     string
	stdout    []byte
	stderr    []byte
	status    int
	outCap    int
	maxCalls  int
	truncated bool
	timedOut  bool
}

// finish is the run's reply: its output, its calls and how it ended (the end of frostline_run.run_script).
func finish(ctx context.Context, env *Env, broker *Broker, f *finished) map[string]any {
	wall := runjson.Round1(float64(time.Since(f.started)) / 1e6)
	printed := strings.ToValidUTF8(string(f.stdout), "")
	text, died := printed, ""
	if f.status != 0 {
		text, died = lastWords(printed)
	}
	if len(text) > f.outCap {
		text, f.truncated = strings.ToValidUTF8(text[:f.outCap], ""), true
	}
	outcome := broker.Outcome()
	if f.status != 0 && !f.ranOut() && !outcome.LimitHit {
		broker.AdoptUncaught(ctx)
		outcome = broker.Outcome()
	}
	kind, message := ending(f, outcome, printed)
	if said := thrown(died); kind == "script-error" && said != "" {
		message = said // it stands nowhere else: the script's output has it no longer
	}
	ok := kind == ""
	trace := make([]any, len(outcome.Trace))
	for i, row := range outcome.Trace {
		trace[i], _ = runjson.Decode(row)
	}
	result := map[string]any{"ok": ok, "cmd": "run", "run_id": f.runID, "stdout": text, "truncated": f.truncated,
		"calls": outcome.Calls, "trace": trace, "wall_ms": wall}
	if f.req.Each && len(broker.begunOn([]string{f.req.Device})) != 0 {
		result["check_begun"] = true // for the run that called fl.each: its later starts there are no first ones
	}
	if ok {
		result["message"] = stepsText(max(len(trace), min(outcome.Calls, 1)), wall)
	} else {
		result["error"] = unsafeKind.ReplaceAllString(clipRunes(kind, 40), "-")
		result["message"] = message
		result = withSandboxNext(result)
		if uncaught := broker.Uncaught(); kind == "script-error" && uncaught != nil && uncaught["kind"] == "usage" {
			result["error"] = "usage"
			_, accepted, _ := strings.Cut(message, ". Accepted: ")
			accepted, _, _ = strings.Cut(accepted, " at <run>")
			if surface, err := codemode.Load(codemode.KitCapabilities(env.Kit)); err == nil {
				for _, entry := range surface.Entries() {
					if entry.Signature == accepted {
						result["accepted"] = accepted
						break
					}
				}
			}
		}
		for field, said := range broker.jsError(ctx, outcome.FirstFailed) { // the app's own error is often why
			result[field] = said
		}
		if first := outcome.FirstFailed; first != nil {
			f.failedCall(result, first, broker.Uncaught(), died, broker.stepOf(first))
		} else if kind == "script-error" {
			var refused map[string]any
			if result["error"] == "usage" {
				refused = broker.refusedCall(message)
			}
			f.scriptFailed(result, message, died, len(trace), refused, broker.stepOf(refused))
		}
	}
	if unmet := broker.fakesUnmet(ctx); len(unmet) > 0 {
		result["fakes_unmet"] = unmet
	}
	if reasons := broker.ImageReasons(); len(reasons) > 1 || len(reasons) == 1 && reasons[0]["reason"] != result["image_reason"] {
		list := make([]any, len(reasons))
		for i, r := range reasons {
			list[i] = r
		}
		result["image_reasons"] = list
	}
	if paths := broker.ImagePaths(); len(paths) > 0 {
		list := make([]any, len(paths))
		for i, path := range paths {
			list[i] = path
		}
		result["image_paths"] = list
	}
	for k, v := range f.typed {
		result[k] = v
	}
	result = CapResult(result, f.outCap)
	if env.Journal {
		row := map[string]any{"ts": nowSeconds(), "kind": "run", "run_id": f.runID, "device": nullable(f.req.Device), "calls": outcome.Calls,
			"wall_ms": wall, "ok": ok, "truncated": result["truncated"]}
		if kind != "" {
			row["error"] = kind
		}
		copyKeys(row, result, "typecheck", "typecheck_reason")
		if f.checkMS != nil {
			row["typecheck_ms"] = f.checkMS
		}
		AppendJournal(env.State, row)
	}
	if len(outcome.Images) > 0 {
		images := make([]any, len(outcome.Images))
		for i, image := range outcome.Images {
			images[i], _ = runjson.Decode(image)
		}
		result["_images"] = images
	}
	return result
}

// failedCall tells of the call that ended the run: result["message"] begins with it.
func (f *finished) failedCall(result, first, uncaught map[string]any, died string, step int64) {
	call, _ := first["call"].(map[string]any)
	failure, _ := runjson.Int(first["id"])
	if step == 0 { // a call that was never made, past the run's limit
		step = failure
	}
	call = merged(call, map[string]any{"step": step})
	// The line is known when the script died of this very call; of one that it caught, or that ended the run by itself, it is not.
	var lines []int
	if id, reported := runjson.Int(uncaught["failure_id"]); reported && id == failure {
		lines = scriptLines(died, f.req.Script)
	}
	if len(lines) != 0 {
		call["line"] = lines[0]
	}
	result["failed_call"] = call
	copyKeys(result, first, append(wayKeys(), "image_reason", "image_attached", "image_error", "argument", "accepted", "did_you_mean", "first_unmet", "screen")...)
	rows, _ := first["rows"].([]any)
	screen, unmet := result["screen"].(map[string]any)
	switch {
	case f.req.Each: // the parent run hands both on, in the child's error
		copyKeys(result, first, "rows")
	case unmet: // what the call added to the screen stands among its labels
		result["screen"] = pick(screen, "labels")
	case len(rows) != 0:
		result["screen"] = screenOf(rows)
	}
	if has(first, "teardown") {
		result["teardown"], result["remaining_resources"] = first["teardown"], first["remaining_resources"]
	}
	if !f.req.Each {
		besideTheStep(result)
	}
	screenWay(result, first)
	upDied(result)
	kind, message := runjson.Text(result["error"]), runjson.Text(result["message"])
	if kind != "call-limit" && kind != "timeout" || runjson.Truthy(call["ms"]) {
		result["message"] = failedStep(call, kind, message, step, lines)
	}
}

// scriptFailed tells of an error of the script's own: its line stands first. A call that was refused for its arguments is one too, a
// TypeError, and then refused is that call's failure: its step says more than the line.
func (f *finished) scriptFailed(result map[string]any, message, died string, calls int, refused map[string]any, step int64) {
	lines := scriptLines(died, f.req.Script)
	if found := messageAt.FindStringSubmatchIndex(message); found != nil {
		if line, err := strconv.Atoi(message[found[2]:found[3]]); err == nil && len(lines) == 0 {
			lines = []int{line}
		}
		message = message[:found[0]]
	}
	if accepted := runjson.Text(result["accepted"]); accepted != "" { // it has a field of its own
		message = strings.Replace(message, ". Accepted: "+accepted, "", 1)
		result["message"] = message
	}
	if len(lines) != 0 {
		result["line"] = lines[0]
	}
	if refused != nil {
		call, _ := refused["call"].(map[string]any)
		call = merged(call, map[string]any{"step": step})
		if len(lines) != 0 {
			call["line"] = lines[0]
		}
		result["failed_call"] = call
		result["message"] = failedStep(call, "usage", strings.TrimPrefix(message, "TypeError: "), step, lines)
		return
	}
	if len(lines) == 0 {
		return
	}
	at, after := strconv.Itoa(lines[0]), ""
	if len(lines) > 1 {
		at += " (" + strings.TrimPrefix(calledFrom(lines), ", ") + ")"
	}
	if calls > 0 {
		after = fmt.Sprintf(" after step %d", calls)
	}
	result["message"] = "Line " + at + " failed" + after + ": " + message
}

// ranOut says the run ended at its deadline: the wait killed it, the worker said so (124), or a kill came once it was over.
func (f *finished) ranOut() bool {
	killed := f.status == -9 || f.status == 128+9
	deadline := f.started.Add(time.Duration(f.req.Timeout * float64(time.Second)))
	return f.timedOut || f.status == 124 || killed && !time.Now().Before(deadline)
}

// ending is how a run's worker ended, in frostline_run.run_script's order (error kind and message): "" when it ended well.
func ending(f *finished, outcome Outcome, text string) (string, string) {
	said := strings.TrimSpace(strings.ToValidUTF8(string(f.stderr), "�"))
	switch {
	case f.ended.Internal != "":
		return "internal", f.ended.Internal
	case f.cancelled != nil:
		return "cancelled", f.cancelled.Error()
	case f.ranOut():
		return "timeout", "script ran past its " + timeoutAdviceS(f.req.Timeout)
	case outcome.LimitHit:
		return "call-limit", fmt.Sprintf("exceeded %d inner calls in one run; split the script into runs", f.maxCalls)
	case f.status == 0 && !f.ended.Protocol && f.ended.Bridge == nil && outcome.FirstFailed == nil:
		return "", ""
	case f.status == -9 || f.status == -24 || f.status == 128+9 || f.status == 128+24:
		return "cpu-limit", fmt.Sprintf("script killed by resource limit (CPU %ds or memory, exit %d)", CPUSeconds, f.status)
	case outcome.FirstFailed != nil:
		kind := stringOf(outcome.FirstFailed["error"], "device-error")
		return kind, stringOf(outcome.FirstFailed["message"], kind)
	case f.status == 2 || f.status == 125 || f.status == 126 || f.status == 127:
		return "sandbox-unavailable", firstOf(said, "worker startup failed")
	case f.ended.Bridge != nil:
		return "bridge-error", f.ended.Bridge.Error()
	case f.ended.Protocol:
		return "protocol-error", "invalid broker frame"
	case f.status == 3:
		return "bridge-error", firstOf(said, "goru worker exited 3")
	}
	return "script-error", firstOf(ScriptErrorMessage(text), said, "goru worker exited "+strconv.Itoa(f.status))
}

func stringOf(v any, fallback string) string {
	if s, ok := v.(string); ok && s != "" {
		return s
	}
	return fallback
}

// ParseOutTokens is --out-tokens as an integer budget, false when it is none.
func ParseOutTokens(text string) (int, bool) {
	n, err := strconv.Atoi(strings.TrimSpace(text))
	if err != nil {
		f, ferr := strconv.ParseFloat(strings.TrimSpace(text), 64)
		if ferr != nil || f != math.Trunc(f) {
			return 0, false
		}
		n = int(f)
	}
	_, ok := OutputBudget(n)
	return n, ok
}

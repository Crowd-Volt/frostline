//go:build linux

package run

import (
	"context"
	"encoding/json"
	"fmt"
	"math"
	"reflect"
	"slices"
	"sort"
	"strings"
	"sync"
	"time"

	"frostline/codemode/pictures"
	"frostline/codemode/runjson"
	"frostline/codemode/runpolicy"
	"frostline/codemode/runverbs"
	"frostline/domain/lazyre"
	"frostline/internal/metrolog"
	"frostline/internal/sampler"
)

// jsonValue is a decoded JSON value (runjson): nil, bool, json.Number, string, []any or runjson.Object.
type jsonValue = any

// Broker limits (frostline_run.py).
const (
	MaxCalls          = 2000
	maxContainsProbes = 64 // net probe calls with contains in one run: each answers one bit of a page
	expectTimeoutS    = 10.0
	DefaultTimeoutS   = 300.0
	MaxTimeoutS       = 600.0
	DefaultOutTokens  = 3000
	MaxOutTokens      = 20000
	MinOutTokens      = 256
	maxTraceRows      = 30
	groupMax          = 16
	groupSlots        = 4
	MaxCallS          = 300
	MaxCallReplyBytes = 4 * maxReply
	maxRunImages      = 3
	maxRunImageBytes  = 512 * 1024
	nativeImageBytes  = 15 << 18
	runLogLines       = 100
	runLogBytes       = 16 * 1024
	autopsyBytes      = 128 * 1024
	CleanupBudgetS    = 20
	maxAfterFailure   = 50
	maxKeptFailures   = 64
	clockMinInterval  = 500 * time.Microsecond
	noImageChannel    = "no-image-channel"
	imagesSpent       = "one execute carries three pictures and their places are taken: look again in the next execute for this one"
	imageInFile       = "one execute carries three pictures: this one is in the file image_path"
	custodyProbeS     = 15.0
	waitForS          = 300.0
	waitForSpareS     = 5.0
)

// CallOptions bound one inner call: its own wall limit (0: the run's), its stdin, and whether it is the teardown's (which has
// its own budget past the run's deadline).
type CallOptions struct {
	Input      []byte
	Env        []string // NAME=VALUE, said over the run's environment
	MaxSeconds float64
	Cleanup    bool
}

// Caller runs one inner CLI call as the run's account and answers its JSON reply, or a failure object of the caller's own
// (frostline_client_main._exec_cli): never an error.
type Caller interface {
	Call(ctx context.Context, argv []string, opts CallOptions) jsonValue
}

// BrokerOptions are a broker's run (frostline_run.Broker's keyword arguments).
type BrokerOptions struct {
	Deadline   time.Time
	Caller     Caller
	Token      runjson.Object
	Devices    func() []runjson.Object
	RunSession func(ctx context.Context, runID string) (runjson.Object, bool) // the core's copy of a run's session record; nil: none
	RunID      string
	Device     string
	State      string // the run's state folder (StateDir)
	Session    string // the agent session the run acts for
	Front      string // the kit's front, for _each
	Kit        string // the kit folder, for search()
	Check      string // the name of the saved check that runs; "": a free script
	// Console is the file with what a device's app prints with console.log (rn.Env.Console), without a path for none; nil: not asked.
	Console func(ctx context.Context, device string) metrolog.Source
	// Printed is what a device's app itself says that it printed of errors (rn.Env.OwnErrors); nil: not asked.
	Printed func(ctx context.Context, device string) []metrolog.Own
	// Places puts the project's own files and lines into the errors of a device's script log (rn.Env.NameLines); nil: nobody knows them.
	Places  func(ctx context.Context, device string, log []byte) []byte
	Project ProjectCall // opens the project of d.up({project}); nil: this run opens none
	// Environ is the run's environment, which `_each` starts with (its session and markers), never this process's.
	Environ       []string
	Timeout       float64
	MaxCalls      int
	Journal       bool
	CaptureImages bool
	Each          bool // a run of fl.each's child: it may not fan out again
}

// call is what one guest envelope acts on: the device a d.on(NAME) or group member names, its log cursor, and a member's pin
// refusal (frostline_run.Broker._local).
type call struct {
	outside error
	device  string
	member  string
	cursor  string
}

// Broker answers one run's device calls (frostline_run.Broker): a typed allowlist over the account's own CLI.
type Broker struct {
	started      time.Time
	clockSlot    time.Time
	stamped      time.Time
	memberStops  map[string]runjson.Object
	memberLocks  map[string]*Locks
	memberCalls  map[string]int
	failures     map[int]runjson.Object
	faked        map[string]bool // the devices for which this run made a fake that may still be unmet (fakesUnmet)
	unmetBefore  []string        // what fakesUnmet would say of devices that the script has taken down since
	firstFailure runjson.Object
	uncaught     runjson.Object
	logCursors   map[string]string
	consoleAt    map[string]int64 // how far the console of each device was read (withConsole)
	marked       map[string]bool
	marks        map[string]*metrolog.Mark // where a packager's log ended before the script's first step on a phone that it serves (markConsole)
	begun        map[string]bool           // the devices on which a saved check has started an app itself (began)
	anew         map[string]bool           // the phones on which the script itself opened a project (opened)
	lastPresent  *pictures.Presented
	activeTake   *take
	each         *eachRun
	lastRows     []jsonValue
	trace        []runjson.Object
	images       []json.RawMessage
	reasons      []runjson.Object
	imagePaths   []string // where the run's pictures lie as files (keepPicture)
	opts         BrokerOptions
	afterAction  pictures.Action
	appMS        float64
	timeScale    int
	calls        int
	looks        int // the calls among them that the run made itself, to show the screen of its failure (diagnose)
	probes       int
	afterFailure int
	takeSeq      int
	mu           sync.Mutex
	limitHit     bool
	hangup       bool
	closed       bool
	scoped       bool
}

// area is where the run's paths resolve: the caller area ROOT and the run's own agent session, whose out/ is its own. The session
// is the run's (opts.Session), never the process environment's: `frostline mcp` runs every run of its session in one process
// whose environment names another session or none.
func (b *Broker) area(root string) runverbs.Area {
	return runverbs.Area{Root: root, Session: b.opts.Session}
}

// piped says whether the run is a piped session's (serve's FROSTLINE_SERVE_PIPE, in the run's environment).
func (b *Broker) piped() bool {
	return slices.ContainsFunc(b.opts.Environ, func(entry string) bool {
		key, value, _ := strings.Cut(entry, "=")
		return key == runpolicy.PipeEnv && value != ""
	})
}

// NewBroker starts a run's broker. A delegated authority without its name and id never gets one (require_identity).
func NewBroker(opts *BrokerOptions) (*Broker, error) {
	if err := runpolicy.RequireIdentity(opts.Token); err != nil {
		return nil, err
	}
	if opts.MaxCalls <= 0 {
		opts.MaxCalls = MaxCalls
	}
	if opts.Timeout <= 0 {
		opts.Timeout = DefaultTimeoutS
	}
	now := time.Now()
	return &Broker{opts: *opts, started: now, stamped: now, timeScale: 1,
		memberStops: map[string]map[string]any{}, memberLocks: map[string]*Locks{}, memberCalls: map[string]int{},
		failures: map[int]map[string]any{}, logCursors: map[string]string{}, consoleAt: map[string]int64{}, marked: map[string]bool{}, marks: map[string]*metrolog.Mark{}, anew: map[string]bool{},
		scoped: opts.Token != nil && !runpolicy.IsAdmin(opts.Token)}, nil
}

// Teardown stops what the run started on the device (a take still open, a running fl.each) and closes the broker; idempotent.
func (b *Broker) Teardown(ctx context.Context) {
	b.mu.Lock()
	b.closed = true
	var held []*Locks
	for name, locks := range b.memberLocks {
		if b.memberCalls[name] == 0 {
			held = append(held, locks)
			delete(b.memberLocks, name)
		}
	}
	take := b.activeTake
	b.mu.Unlock()
	for _, locks := range held {
		locks.Release()
	}
	if take != nil {
		b.takeFinish(context.WithoutCancel(ctx), false, nil) // the stop has its own cleanup budget past the run's end
	}
	b.stopEach()
}

// Outcome is what the run's reply says of its calls.
func (b *Broker) Outcome() Outcome {
	b.mu.Lock()
	defer b.mu.Unlock()
	trace := make([]json.RawMessage, len(b.trace))
	for i, entry := range b.trace {
		trace[i] = runjson.Encode(entry)
	}
	return Outcome{Trace: trace, FirstFailed: b.firstFailure, Images: b.images, Calls: b.calls - b.looks, LimitHit: b.limitHit}
}

// ImageReasons are the notes on attached pictures that were shrunk or carry a reason.
func (b *Broker) ImageReasons() []runjson.Object {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.reasons
}

// stepOf is which row of the trace is a failure's call, from 1: a run is charged for more calls than its script made (a recording's ends,
// the phones that a group asks for, the calls of fl.each), so the number of the call is not the number of the step. 0 when it is no row.
func (b *Broker) stepOf(failure runjson.Object) int64 {
	call, _ := failure["call"].(map[string]any)
	b.mu.Lock()
	defer b.mu.Unlock()
	return int64(slices.IndexFunc(b.trace, func(row map[string]any) bool {
		return call != nil && reflect.ValueOf(row).Pointer() == reflect.ValueOf(call).Pointer()
	}) + 1)
}

// refusedCall is the failure of the last call when the script died of its words (message has them): a call refused for its arguments is
// the script's own TypeError, which carries no failure's number.
func (b *Broker) refusedCall(message string) runjson.Object {
	b.mu.Lock()
	defer b.mu.Unlock()
	last := b.failures[b.calls]
	if said := runjson.Text(last["message"]); said == "" || !strings.Contains(message, said) {
		return nil
	}
	return last
}

// Uncaught is the prelude's report of how the script ended, nil when it sent none.
func (b *Broker) Uncaught() runjson.Object {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.uncaught
}

// deviceOf is the device a call acts on: the one d.on(NAME) named, else the run's.
func (b *Broker) deviceOf(c *call) string {
	if c != nil && c.device != "" {
		return c.device
	}
	return b.opts.Device
}

// devicePtr is a device name as runpolicy and runverbs take it: nil for none (Python's None).
func devicePtr(name string) *string {
	if name == "" {
		return nil
	}
	return &name
}

// policyRuns is how the run policy reads the account's runs for a scoped call (runpolicy.Runs): through the run's own inner
// calls, as the caller (frostline_run_policy.run_cli started the CLI the same way).
type policyRuns struct{ b *Broker }

// runCallS bounds one of the policy's own run reads (run_cli's timeout).
const runCallS = 60

func (r policyRuns) CLI(ctx context.Context, cmd []string) (int, []byte, error) {
	if len(cmd) > 0 && cmd[0] == "frostline" {
		cmd = cmd[1:]
	}
	reply := r.b.opts.Caller.Call(ctx, cmd, CallOptions{MaxSeconds: runCallS})
	code := 1
	if object, ok := reply.(map[string]any); ok && runjson.Truthy(object["ok"]) {
		code = 0
	}
	return code, append(runjson.Encode(reply), '\n'), nil
}

func (r policyRuns) RunSession(ctx context.Context, runID string) (runjson.Object, bool) {
	if r.b.opts.RunSession == nil {
		return nil, false
	}
	return r.b.opts.RunSession(ctx, runID)
}

// runCLI runs one inner call on the call's device (Broker._run_cli).
func (b *Broker) runCLI(ctx context.Context, c *call, argv []string, opts CallOptions) any {
	if len(argv) > 0 && argv[0] == "look" {
		argv = append(append([]string(nil), argv...), "--broker-frame")
	}
	words := []string{"--json"}
	device := b.deviceOf(c)
	if device != "" {
		words = append(words, "--device", device)
	}
	verb := ""
	if len(argv) > 0 {
		verb = argv[0]
	}
	said := b.begins(verb, device)
	opts.Env = append(opts.Env, said...)
	result := b.opts.Caller.Call(ctx, append(words, argv...), opts)
	b.began(said, device, result)
	b.learnScale(c, verb, result)
	return result
}

// learnScale reads the device's --time-scale N from a verb's own reply; a session verb that says none means real time again.
func (b *Broker) learnScale(c *call, verb string, raw any) {
	reply, ok := raw.(map[string]any)
	if (c != nil && c.device != "") || !ok {
		return
	}
	if _, has := reply["cmd"]; !has {
		return
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	if scale, isInt := runjson.Int(reply["time_scale"]); isInt && scale >= 1 && scale <= 1000 {
		b.timeScale = int(scale)
	} else if runjson.Truthy(reply["ok"]) && (verb == "up" || verb == "relaunch" || verb == "status" || verb == "down") {
		b.timeScale = 1
	}
}

var logCursorName = lazyre.New(`^events-[1-9][0-9]{0,5}$`)

// Handle answers one guest envelope, stamped with the run's elapsed app time (Broker.handle).
func (b *Broker) Handle(ctx context.Context, raw json.RawMessage) (reply jsonValue, hangup bool) {
	req, err := runjson.Decode(raw)
	if err != nil {
		req = nil
	}
	answer := b.HandleValue(ctx, req)
	b.mu.Lock()
	defer b.mu.Unlock()
	return answer, b.hangup
}

// HandleValue is Handle of a decoded envelope.
func (b *Broker) HandleValue(ctx context.Context, req jsonValue) runjson.Object {
	t0 := time.Now()
	b.mu.Lock()
	before := b.timeScale
	b.mu.Unlock()
	c := &call{}
	req, refused := b.bound(req, c)
	b.markConsole(ctx, b.deviceOf(c))
	req = logCursor(req, c)
	var reply map[string]any
	if refused != nil {
		reply = refused
	} else {
		reply = b.handle(ctx, req, c)
	}
	if reply == nil {
		return nil
	}
	if !runjson.Truthy(reply["ok"]) || !pages(req) { // only a successful page's `next` is an offset or cursor
		b.cleanNext(reply)
	}
	now := time.Now()
	b.mu.Lock()
	b.appMS += float64(max(0, t0.Sub(b.stamped)))/1e6/float64(before) + float64(now.Sub(t0))/1e6/float64(b.timeScale)
	b.stamped = now
	elapsed, scale := b.appMS, b.timeScale
	b.mu.Unlock()
	reply["run_elapsed_ms"] = runjson.Round1(elapsed)
	reply["call_ms"] = runjson.Round1(float64(now.Sub(t0)) / 1e6 / float64(scale))
	if scale > 1 {
		if _, has := reply["time_scale"]; !has {
			reply["time_scale"] = scale
		}
	}
	return reply
}

// bound takes a d.on(NAME) call's device off its envelope; that name alone is checked.
func (b *Broker) bound(req any, c *call) (any, map[string]any) {
	envelope, ok := req.(map[string]any)
	if !ok || envelope["op"] != "device" {
		return req, nil
	}
	args, ok := envelope["args"].(map[string]any)
	if !ok {
		return req, nil
	}
	raw, has := args["device"]
	if !has {
		return req, nil
	}
	name, isText := raw.(string)
	if !isText || name == "" || DeviceNameProblem(name) != "" {
		why := "a string"
		if isText {
			why = DeviceNameProblem(name)
			if why == "" {
				why = "not empty"
			}
		}
		return req, map[string]any{"ok": false, "error": "usage", "message": "d.on takes a device name: " + why}
	}
	rest := make(map[string]any, len(args))
	for k, v := range args {
		if k != "device" {
			rest[k] = v
		}
	}
	out := map[string]any{}
	for k, v := range envelope {
		out[k] = v
	}
	out["args"] = rest
	if name != b.opts.Device {
		c.device = name
	}
	return out, nil
}

// logCursor takes a d.when("log") handler's cursor (events-N) off its logs read.
func logCursor(req any, c *call) any {
	envelope, ok := req.(map[string]any)
	if !ok || envelope["op"] != "device" {
		return req
	}
	args, ok := envelope["args"].(map[string]any)
	if !ok || args["path"] != "logs" {
		return req
	}
	cursor := fmt.Sprint(args["cursor"])
	if _, isText := args["cursor"].(string); !isText || !logCursorName.MatchString(cursor) {
		return req
	}
	rest := map[string]any{}
	for k, v := range args {
		if k != "cursor" {
			rest[k] = v
		}
	}
	out := map[string]any{}
	for k, v := range envelope {
		out[k] = v
	}
	out["args"] = rest
	c.cursor = cursor
	return out
}

// pages says whether a call's `next` pages through results (a search offset, an artifact cursor).
func pages(req any) bool {
	envelope, ok := req.(map[string]any)
	if !ok {
		return false
	}
	if envelope["op"] == "search" || envelope["op"] == "artifacts" {
		return true
	}
	args, ok := envelope["args"].(map[string]any)
	return envelope["op"] == "device" && ok && (args["path"] == "artifacts.list" || args["path"] == "test.artifacts")
}

// budget is what is left of the run, for a guest that paces itself.
func (b *Broker) budget() map[string]any {
	b.mu.Lock()
	left := map[string]any{"calls_left": max(0, b.opts.MaxCalls-b.calls)}
	scale := max(1, b.timeScale)
	b.mu.Unlock()
	if !b.opts.Deadline.IsZero() {
		left["run_left_ms"] = runjson.Round1(math.Max(0, float64(time.Until(b.opts.Deadline))/1e6) / float64(scale))
	}
	return left
}

// paceClock gives each clock reading the next slot, clockMinInterval after the last, and waits for it outside the lock.
func (b *Broker) paceClock(ctx context.Context) {
	b.mu.Lock()
	now := time.Now()
	slot := now
	if b.clockSlot.After(now) {
		slot = b.clockSlot
	}
	b.clockSlot = slot.Add(clockMinInterval)
	b.mu.Unlock()
	if wait := time.Until(slot); wait > 0 {
		_ = sampler.Pause(ctx, wait) // a run that ends meanwhile reads its clock at once
	}
}

// stopped is what every call after a run-ending failure is told.
func (b *Broker) stopped() map[string]any {
	first := b.firstFailure
	if first == nil {
		first = map[string]any{}
	}
	c, _ := first["call"].(map[string]any)
	verb := runjson.Text(c["verb"])
	if verb == "" {
		verb = "a call"
	}
	why := pyStr(first["message"])
	if !runjson.Truthy(first["message"]) {
		why = pyStr(first["error"])
		if !runjson.Truthy(first["error"]) {
			why = "a failure"
		}
	}
	why = clipRunes(why, 300)
	return map[string]any{"ok": false, "error": "run-stopped", "cause": first["error"],
		"message": fmt.Sprintf("the run was stopped by %s (%s): %s. A failure that leaves the device unverified, or a budget or "+
			"security stop, ends the run; no later call runs.", verb, pyStr(first["error"]), why)}
}

// record keeps a failure: it ends the run (first_failure), stops a group member alone, or waits to be caught.
func (b *Broker) record(c *call, seq int, failure map[string]any, terminal bool) {
	failure["id"] = seq
	if c != nil && c.device != "" { // for the run's own answer: which phone's screen and which app's error belong to it
		failure["on"] = c.device
	}
	b.cleanNext(failure)
	b.mu.Lock()
	defer b.mu.Unlock()
	errorKind := runjson.Text(failure["error"])
	late := !b.opts.Deadline.IsZero() && !time.Now().Before(b.opts.Deadline)
	switch {
	case terminal && c != nil && c.member != "" && errorKind != "call-limit" && errorKind != "run-stopped" && errorKind != "budget" && !late:
		if _, has := b.memberStops[c.member]; !has {
			b.memberStops[c.member] = failure
		}
	case terminal:
		if b.firstFailure == nil {
			b.firstFailure = failure
		}
	default:
		b.failures[seq] = failure
		if len(b.failures) > maxKeptFailures {
			keys := make([]int, 0, len(b.failures))
			for k := range b.failures {
				keys = append(keys, k)
			}
			sort.Ints(keys)
			for _, old := range keys[:len(keys)-maxKeptFailures] {
				delete(b.failures, old)
			}
		}
	}
}

// reject answers a failed call (Broker._reject). terminal nil asks ends_run.
func (b *Broker) reject(c *call, op any, seq int, t0 time.Time, message, kind string, terminal *bool, fromVerb bool, extra map[string]any) map[string]any {
	if kind == "" {
		kind = "usage"
	}
	verb := clipBytes(opName(op), 40)
	entry := map[string]any{"verb": verb, "target": "", "ms": msSince(t0), "settled": nil, "ok": false}
	b.mu.Lock()
	b.trace = append(b.trace, entry)
	b.mu.Unlock()
	ends := false
	if terminal != nil {
		ends = *terminal
	} else {
		probe := map[string]any{"error": kind}
		for k, v := range extra {
			probe[k] = v
		}
		ends = EndsRun(verb, probe, fromVerb)
	}
	failure := map[string]any{"call": entry, "error": kind, "message": message}
	for k, v := range extra {
		failure[k] = v
	}
	b.record(c, seq, failure, ends)
	if b.opts.Journal {
		b.journal(map[string]any{"kind": "run_call", "run_id": b.opts.RunID, "seq": seq, "device": nullable(b.deviceOf(c)),
			"verb": verb, "target": "", "ms": entry["ms"], "settled": nil, "ok": false, "error": kind})
	}
	reply := map[string]any{"ok": false, "error": kind, "message": message, "failure_id": seq}
	for k, v := range extra {
		reply[k] = v
	}
	return reply
}

func boolp(v bool) *bool { return &v }

// opName is the verb a failed call is traced under: the op, or the Python type name of a non-string one.
func opName(op any) string {
	switch v := op.(type) {
	case string:
		return v
	case nil:
		return "NoneType"
	case bool:
		return "bool"
	case json.Number:
		if _, isInt := runjson.Int(v); isInt {
			return "int"
		}
		return "float"
	case []any:
		return "list"
	case map[string]any:
		return "dict"
	}
	return "object"
}

// AdoptUncaught makes the run fail with the FrostlineError its script died of, when the prelude reported one this broker raised.
func (b *Broker) AdoptUncaught(ctx context.Context) bool {
	b.mu.Lock()
	report := b.uncaught
	if b.firstFailure != nil || report == nil || report["kind"] != "frostline" {
		b.mu.Unlock()
		return false
	}
	id, _ := runjson.Int(report["failure_id"])
	failure := b.failures[int(id)]
	if failure == nil {
		b.mu.Unlock()
		return false
	}
	b.firstFailure = failure
	b.mu.Unlock()
	c, _ := failure["call"].(map[string]any)
	b.diagnose(ctx, &call{device: runjson.Text(failure["on"])}, pyStr(c["verb"]), map[string]any{})
	return true
}

// uncaughtReport keeps the prelude's one report of how the script ended (not a call: not charged, not stopped).
func (b *Broker) uncaughtReport(req map[string]any) map[string]any {
	args, ok := req["args"].(map[string]any)
	valid := ok && len(args) == 2
	if valid {
		_, hasID := args["failure_id"]
		kind, isKind := args["kind"].(string)
		id := args["failure_id"]
		_, idInt := runjson.Int(id)
		valid = hasID && isKind && (kind == "frostline" || kind == "usage" || kind == "other") && (id == nil || idInt) &&
			((kind == "frostline") == (id != nil))
	}
	if !valid || len(req) != 2 {
		return map[string]any{"ok": false, "error": "usage", "message": "uncaught takes failure_id and kind"}
	}
	b.mu.Lock()
	b.uncaught = map[string]any{"failure_id": args["failure_id"], "kind": args["kind"]}
	b.mu.Unlock()
	return map[string]any{"ok": true}
}

// journal appends one row to the caller's usage journal.
func (b *Broker) journal(row map[string]any) {
	row["ts"] = float64(time.Now().UnixNano()) / 1e9
	AppendJournal(b.opts.State, row)
}

func nullable(s string) any {
	if s == "" {
		return nil
	}
	return s
}

func msSince(t0 time.Time) json.Number { return runjson.Round1(float64(time.Since(t0)) / 1e6) }

// pyStr is Python's str() of a decoded JSON value, for messages.
func pyStr(v any) string {
	switch x := v.(type) {
	case nil:
		return "None"
	case string:
		return x
	case bool:
		if x {
			return "True"
		}
		return "False"
	case json.Number:
		return string(x)
	}
	return string(runjson.Encode(v))
}

func clipRunes(s string, n int) string {
	runes := []rune(s)
	if len(runes) <= n {
		return s
	}
	return string(runes[:n])
}

func clipBytes(s string, n int) string { return clipRunes(s, n) }

// joinKeys lists keys sorted by their text.
func joinKeys(m map[string]any) []string {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	return keys
}

var _ = strings.TrimSpace

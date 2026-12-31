//go:build linux

// Package coderun is `frostline run`: a Code Mode script (or a Maestro flow check) run as the calling account, from the front
// and from `frostline mcp`'s execute (frostline_client_main.run_as_caller). The script runs in a contained goru worker; its
// inner d.* calls run in this process through the front's own routing (codemode/run).
package coderun

import (
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/signal"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"

	"frostline/api/wire"
	"frostline/cli/each"
	"frostline/cli/local"
	"frostline/codemode"
	"frostline/codemode/run"
	"frostline/codemode/runjson"
	"frostline/codemode/runpolicy"
	"frostline/codemode/typecheck"
	"frostline/domain/nextstep"
	"frostline/internal/metrolog"
	"frostline/session"
)

// Runner runs scripts for one caller: the account's kit and front, and, in `frostline mcp`, the session's warm worker and type
// check cache.
type Runner struct {
	Front   run.Front
	Devices func(ctx context.Context, exec *run.Exec) int
	Console func(ctx context.Context, device string) metrolog.Source    // run.Env.Console
	Printed func(ctx context.Context, device string) []metrolog.Own     // run.Env.Printed
	Places  func(ctx context.Context, device string, log []byte) []byte // run.Env.Places
	// Projects opens the project of d.up({project}); nil: a run here opens none.
	Projects *Projects
	pool     *run.Pool
	checked  *run.Checked
	// prepareCheck starts the session's warm type checker and stopCheck ends it; nil without one.
	prepareCheck func(context.Context)
	stopCheck    func()
	Kit          string
	Self         string   // the front binary (fl.each runs `_each` through it)
	Environ      []string // the caller's environment
	UID          int
}

// NewRunner is a runner for kit. warm keeps a contained worker and the type checker ready for the next run (one each per MCP
// session).
func NewRunner(kit, self string, front Front, environ []string, uid int, warm bool) *Runner {
	r := &Runner{Front: front, Environ: environ, Kit: kit, Self: self, UID: uid, Devices: DevicesUp}
	if !warm {
		r.checked = run.NewChecked(run.NewCheck(kit, withoutKeys(environ, runOnly())))
	} else {
		var check func(context.Context, *typecheck.Request) ([]byte, error)
		check, r.prepareCheck, r.stopCheck = run.NewWarmCheck(kit, withoutKeys(environ, runOnly()))
		r.checked = run.NewChecked(check)
		r.pool = run.NewPool(Goru(kit))
		if prelude, err := codemode.KitPrelude(kit); err == nil { // else the first run says why it cannot start
			r.pool.Fill(prelude)
		}
	}
	return r
}

// Goru is the kit's pinned worker.
func Goru(kit string) string { return filepath.Join(kit, "stack", "tools", "frostline-goru") }

// Warm starts an MCP session's warm type checker in the background, with the session's context, so its first new script does
// not wait for the compiler; the session's warm worker started with the runner. It returns Close, which ends both.
func (r *Runner) Warm(ctx context.Context) (closer func()) {
	if r.prepareCheck != nil {
		go r.prepareCheck(context.WithoutCancel(ctx)) // Close ends the checker, not the context: a check may outlive one call
	}
	return r.Close
}

// Close kills the warm worker and the warm type checker.
func (r *Runner) Close() {
	if r.pool != nil {
		r.pool.Close()
	}
	if r.stopCheck != nil {
		r.stopCheck()
	}
}

// Lookup reads the caller's environment.
func (r *Runner) Lookup(key string) (string, bool) { return LookupIn(r.Environ)(key) }

func (r *Runner) getenv(key string) string {
	value, _ := r.Lookup(key)
	return value
}

// options are `frostline run`'s words.
type options struct {
	source    *string
	lang      *string
	file      string
	timeout   string
	outTokens string
	wait      string
	stdin     bool
	images    bool
}

const usageRun = "run takes a check file (.ts, .js or a .yaml flow) or stdin (-)"

// parse reads `frostline run`'s words as run_as_caller does: an unknown word ends it with a usage refusal.
func parse(words []string, jsonOut bool) (*options, string) {
	o := &options{timeout: runjson.G(run.DefaultTimeoutS), outTokens: strconv.Itoa(run.DefaultOutTokens), wait: "0"}
	valued := map[string]*string{"--timeout": &o.timeout, "--out-tokens": &o.outTokens, "--wait": &o.wait}
	for k := 0; k < len(words); k++ {
		word := words[k]
		name, value, joined := strings.Cut(word, "=")
		if target, ok := valued[name]; ok && (joined || k+1 < len(words)) {
			if !joined {
				k++
				value = words[k]
			}
			*target = value
			continue
		}
		switch {
		case word == "-" && !o.stdin:
			o.stdin = true
		case word == "--mcp-images" && jsonOut:
			o.images = true
		case name == "--lang" && (joined || k+1 < len(words)):
			if !joined {
				k++
				value = words[k]
			}
			o.lang = &value
		case name == "--source" && joined:
			o.source = &value
		case !strings.HasPrefix(word, "-") && o.file == "":
			o.file = word
		default:
			return nil, usageRun
		}
	}
	if o.lang != nil && *o.lang != "js" && *o.lang != "ts" && *o.lang != "flow" {
		return nil, "--lang is js, ts or flow"
	}
	if o.source != nil && (*o.source == "" || len([]rune(*o.source)) > 120 || strings.ContainsAny(*o.source, "/\x00")) {
		return nil, "--source is the check file's name"
	}
	return o, ""
}

// printer prints one result of `frostline run`: JSON on stdout for a JSON caller, the human form otherwise.
type printer struct{ c *Call }

func (p printer) result(out map[string]any) {
	if p.c.JSON {
		_, _ = fmt.Fprintln(p.c.Stdout, string(run.EncodeAnswer(out)))
	} else {
		_, _ = fmt.Fprintln(p.c.Stdout, run.FormatHuman(out))
		for _, line := range saidIn(out).Lines() {
			_, _ = fmt.Fprintln(p.c.Stdout, run.DisplaySafe(line))
		}
	}
}

// refusal prints a run refused before it started: the human form and its next step on stderr, the record on stdout for JSON.
func (p printer) refusal(out map[string]any) {
	_, _ = fmt.Fprintln(p.c.Stderr, run.FormatHuman(out))
	for _, line := range saidIn(out).Lines() {
		_, _ = fmt.Fprintln(p.c.Stderr, line)
	}
	if p.c.JSON {
		_, _ = fmt.Fprintln(p.c.Stdout, string(run.EncodeAnswer(out)))
	}
}

// saidIn is the next step in an answer.
func saidIn(out map[string]any) nextstep.Said {
	said := nextstep.Said{Next: runjson.Text(out["next"]), Hint: runjson.Text(out["hint"])}
	switch or := out["or"].(type) {
	case []string:
		said.Or = or
	case []any:
		for _, one := range or {
			said.Or = append(said.Or, runjson.Text(one))
		}
	}
	return said
}

// Shell is `frostline run` from a shell, on DEVICE ("" for none): SIGINT, SIGTERM and SIGHUP end the run's context, so the run
// tears down as at its deadline (an open take stopped, fl.each's lends ended, its locks released) before the process goes, as
// frostline_run.run_script's handlers did. `frostline mcp` runs its executes through Run, under its own handling.
func (r *Runner) Shell(ctx context.Context, c *Call, device string) int {
	if device != "" {
		c.Device = &device
	}
	ctx, cancel := context.WithCancelCause(ctx)
	defer cancel(nil)
	signals := make(chan os.Signal, 1)
	signal.Notify(signals, os.Interrupt, syscall.SIGTERM, syscall.SIGHUP)
	defer signal.Stop(signals)
	go func() {
		select {
		case sig := <-signals:
			number, _ := sig.(syscall.Signal)
			cancel(fmt.Errorf("%w by signal %d", run.ErrCancelled, int(number)))
		case <-ctx.Done():
		}
	}()
	return r.Run(ctx, c)
}

// Run is `frostline run`: it prints the run's result and answers the exit status (0 ok, 5 timeout, 2 type or usage, else 1).
func (r *Runner) Run(ctx context.Context, c *Call) (code int) {
	show := printer{c}
	defer func() { // a panic fails this run, not the process: `frostline mcp` and its session's other runs live on
		if recovered := recover(); recovered != nil {
			limit, _ := run.OutputBudget(run.DefaultOutTokens)
			show.result(run.CapResult(map[string]any{"ok": false, "cmd": "run", "kind": "script", "error": "internal",
				"message": fmt.Sprint("the run failed inside frostline: ", recovered)}, limit))
			code = 1
		}
	}()
	o, problem := parse(c.Words, c.JSON)
	outTokens := run.DefaultOutTokens
	if o != nil {
		outTokens, _ = run.ParseOutTokens(o.outTokens)
	}
	fail := func(kind, message string, next nextstep.Step) int {
		limit, ok := run.OutputBudget(outTokens)
		if !ok {
			limit = run.DefaultOutTokens
		}
		refused := map[string]any{"ok": false, "cmd": "run", "error": kind, "message": message, "exit": 2}
		said := next.Said("") // the steps here are about no phone
		for key, text := range map[string]string{"next": said.Next, "hint": said.Hint} {
			if text != "" {
				refused[key] = text
			}
		}
		show.refusal(run.CapResult(refused, limit))
		return 2
	}
	help := nextstep.Help("run")
	if o == nil {
		return fail("usage", problem, help)
	}
	if r.UID == 0 { // Code Mode and the other caller-side workflows run as the account itself
		return fail("usage", "run this workflow as your own account without sudo", help)
	}
	var script string
	lang, source := "js", o.source
	if o.lang != nil {
		lang = *o.lang
	}
	switch {
	case o.file != "":
		if o.stdin || o.lang != nil || o.source != nil {
			return fail("usage", "a check file sets its own kind and name: give only the file", help)
		}
		surface, err := codemode.Load(codemode.KitCapabilities(r.Kit))
		if err != nil {
			return fail("cli", "the kit's Code Mode surface cannot be read: "+err.Error(), help)
		}
		text, kind, name, failure := codemode.ReadOwnCheckFile(surface, o.file)
		if failure != nil { // the typed record (error, path, where, next), exit 2
			record, _ := runjson.DecodeObject([]byte(failure.JSON(codemode.JSONStyle{Compact: true})))
			record["cmd"] = "run"
			show.refusal(record)
			return 2
		}
		script, lang, source = text, kind, &name
	case o.stdin:
		data, _ := io.ReadAll(io.LimitReader(c.Stdin, run.MaxScriptBytes+1))
		script = string(data)
	default:
		return fail("usage", "provide - for stdin or a .js or .ts file", help)
	}
	seconds, err := strconv.ParseFloat(strings.TrimSpace(o.timeout), 64)
	if err != nil {
		seconds = 0
	}
	device := c.Device
	var token runjson.Object
	pinned := false
	if raw, given := r.Lookup(runpolicy.MCPAuthEnv); given {
		if token, err = runpolicy.MCPRunAuth(raw, r.UID); err == nil {
			device, err = runpolicy.DeviceFor(token, device)
		}
		if err != nil {
			return fail("permission", refusalText(err), help)
		}
		pinned = runjson.Truthy(token["devices"]) // pinned, as serve pins it: every inner call, a flow's too, keeps the pin
	}
	exec := &run.Exec{Front: r.Front, Base: r.Environ, Env: r.callEnv(pinned), Hidden: runOnly()}
	if lang == "flow" {
		return r.flow(ctx, c, exec, &flowCheck{text: script, source: source, device: device, token: token, seconds: seconds, outTokens: outTokens}, fail)
	}
	wait, err := strconv.ParseFloat(strings.TrimSpace(o.wait), 64)
	if err != nil {
		wait = -1
	}
	state, err := run.StateDir()
	if err != nil {
		return fail("sandbox-unavailable", "the run's state folder cannot be made: "+err.Error(), help)
	}
	sessionID := ""
	if id, given := r.Lookup(session.Env); given && session.Valid(id) {
		sessionID = id
	}
	env := &run.Env{Exec: exec, State: state, Kit: r.Kit, Front: r.Self, Session: sessionID, Policy: run.PolicyFile, Checked: r.checked,
		Journal: true, DevicesUp: func() int { return r.Devices(ctx, exec) }, Take: r.take, RunSession: runSession, Console: r.Console, Printed: r.Printed, Places: r.Places}
	if r.Projects != nil && token == nil {
		env.Project = func(ctx context.Context, device, folder string, words, says []string) runjson.Object {
			return r.Projects.open(ctx, r.Self, device, folder, words, says)
		}
	}
	maxCalls := 0
	if share, given := r.Lookup(each.CallsEnv); given {
		maxCalls, _ = strconv.Atoi(share)
	}
	lent, _ := r.Lookup(each.LentEnv)
	_, eachChild := r.Lookup(each.ChildEnv)
	runDevice := ""
	if device != nil {
		runDevice = *device
	}
	check := ""
	if source != nil {
		check = *source
	}
	out := run.Run(ctx, env, &run.Request{Script: script, Lang: lang, Check: check, Device: runDevice, Timeout: seconds, Wait: wait,
		OutTokens: outTokens, MaxCalls: maxCalls, CaptureImages: o.images, Token: token, Lent: lent, Each: eachChild})
	out["kind"] = "script"
	if check != "" {
		out["source"] = check
	}
	show.result(out)
	switch {
	case runjson.Truthy(out["ok"]):
		return 0
	case out["error"] == "timeout":
		return 5
	case out["error"] == "type":
		return 2
	}
	return 1
}

func refusalText(err error) string {
	var refused *runpolicy.Refused
	if errors.As(err, &refused) {
		return refused.Message
	}
	return err.Error()
}

// runSessionLimit bounds one read of the session store.
const runSessionLimit = 30 * time.Second

// runSession is the run's own copy of its session record, which the core keeps in its store (frostline_sessions.run_session:
// `_session run-get RUN`): false when there is none or the store does not answer. A scoped call's run reads use it to learn
// which device a run was made on.
func runSession(ctx context.Context, runID string) (runjson.Object, bool) {
	body, err := json.Marshal(map[string]string{"action": "run-get", "device": runID})
	if err != nil {
		return nil, false
	}
	ctx, cancel := context.WithTimeout(ctx, runSessionLimit)
	defer cancel()
	call := &wire.Call{V: wire.Version, ID: wire.CallID(rand.Text()), Verb: "_session", Args: body, Reply: wire.ReplyTyped,
		Output: wire.OutputJSON, Cwd: "/", Env: map[string]string{}, FDs: []wire.FDSpec{}}
	client := local.Client{Socket: local.CoreSocketPath()}
	exit, err := client.Call(ctx, call, nil, local.Streams{Stdin: strings.NewReader(""), Stdout: io.Discard, Stderr: io.Discard}, nil, nil)
	if err != nil || exit.Error != nil || exit.Code != 0 {
		return nil, false
	}
	var got struct {
		Doc json.RawMessage `json:"doc"`
	}
	if json.Unmarshal(exit.Result, &got) != nil {
		return nil, false
	}
	return runjson.DecodeObject(got.Doc)
}

// take is the run's worker, started with prelude: the session's warm one, or one started for this run.
func (r *Runner) take(ctx context.Context, prelude string) (*run.Worker, error) {
	if r.pool != nil {
		return r.pool.Take(ctx, prelude)
	}
	return run.Start(Goru(r.Kit), prelude)
}

// runOnly are the run's own variables: its delegated authority, and fl.each's lent lock and call share. The run reads them; no
// inner call, process it starts or type check gets them (frostline_run.py popped them from its environment).
func runOnly() []string { return []string{runpolicy.MCPAuthEnv, each.LentEnv, each.CallsEnv} }

// withoutKeys is environ without the entries named keys.
func withoutKeys(environ, keys []string) []string {
	return slices.DeleteFunc(slices.Clone(environ), func(entry string) bool {
		name, _, _ := strings.Cut(entry, "=")
		return slices.Contains(keys, name)
	})
}

// callEnv is what every inner call reads of its run besides the run id: JSON output, the caller, and the token's pin. The
// delegated authority itself is the run's alone (Exec.Hidden), never an inner call's.
func (r *Runner) callEnv(pinned bool) map[string]string {
	caller := r.getenv("USER")
	if caller == "" {
		caller = r.getenv("LOGNAME")
	}
	env := map[string]string{"FROSTLINE_OUTPUT": "json", "FROSTLINE_CALLER": caller}
	if pinned {
		env["FROSTLINE_PINNED"] = "1"
	}
	return env
}

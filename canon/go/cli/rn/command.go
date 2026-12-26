package rn

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/netip"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"

	"frostline/domain/nextstep"
)

// ErrUsage is a command line the verb does not accept.
var ErrUsage = errors.New("usage")

// maxMinutes is the longest a device session may be asked to run.
const maxMinutes = 1440

// reloadSettle is how long a second reload waits after the first: a reload right after one reached home crashed the app; 30 s
// apart passed 3 of 3.
const reloadSettle = 20 * time.Second

// globalFlag is a switch the front takes anywhere on a command line (--json already set Env.JSON): every rn subcommand
// answers JSON and takes it, before or after its own words. A value of an option is never one (`--app-arg --json`).
func globalFlag(arg string) bool {
	switch arg {
	case "--json", "--verbose", "--quiet", "-v", "-q":
		return true
	}
	return false
}

// noArguments is the usage check of a subcommand that takes no words or options of its own.
func noArguments(verb string, args []string) error {
	if slices.ContainsFunc(args, func(arg string) bool { return !globalFlag(arg) }) {
		return fmt.Errorf("%w: rn %s takes no arguments", ErrUsage, verb)
	}
	return nil
}

type verbFlags struct {
	values map[string][]string // option -> values, for options that take one
	on     map[string]bool     // switches that were given
	words  []string
}

func parseWords(args []string, values, switches []string) (*verbFlags, error) {
	out := &verbFlags{values: map[string][]string{}, on: map[string]bool{}}
	takes, flips := map[string]bool{}, map[string]bool{}
	for _, name := range values {
		takes[name] = true
	}
	for _, name := range switches {
		flips[name] = true
	}
	for i := 0; i < len(args); i++ {
		arg := args[i]
		if globalFlag(arg) {
			continue
		}
		name, inline, hasInline := strings.Cut(arg, "=")
		if !strings.HasPrefix(arg, "--") {
			out.words = append(out.words, arg)
			continue
		}
		if flips[name] && !hasInline {
			out.on[name] = true
			continue
		}
		if !takes[name] {
			return nil, fmt.Errorf("%w: unknown option %.40s", ErrUsage, name)
		}
		if !hasInline {
			if i+1 >= len(args) {
				return nil, fmt.Errorf("%w: %s needs a value", ErrUsage, name)
			}
			i++
			inline = args[i]
		}
		out.values[name] = append(out.values[name], inline)
	}
	return out, nil
}

func (v *verbFlags) one(name string) (string, bool) {
	list := v.values[name]
	if len(list) == 0 {
		return "", false
	}
	return list[len(list)-1], true
}

func (v *verbFlags) number(name string, low, high int) (int, bool, error) {
	text, found := v.one(name)
	if !found {
		return 0, false, nil
	}
	n, err := strconv.Atoi(text)
	if err != nil || n < low || n > high {
		return 0, false, fmt.Errorf("%w: %s takes a whole number from %d to %d", ErrUsage, name, low, high)
	}
	return n, true, nil
}

// StepAdapter is the hidden step the project reload adapter runs: `frostline _rn-adapter`.
const StepAdapter = "_rn-adapter"

// Subcommands are the rn verbs a person may name.
const Subcommands = "up, down, status, reload, devmenu, push, stamp"

// Run answers `frostline rn ARGS` and returns the exit code. A usage mistake is returned as an error wrapping ErrUsage with
// nothing printed: the front prints it in its own style.
func Run(ctx context.Context, e *Env, args []string) (int, error) {
	given := args
	for len(args) > 0 && globalFlag(args[0]) {
		args = args[1:]
	}
	if len(args) == 0 {
		return 0, fmt.Errorf("%w: frostline rn needs a subcommand: "+Subcommands, ErrUsage)
	}
	verb, rest := args[0], args[1:]
	asked := func(word string) bool { return slices.Contains(given, word) }
	if e.forPeople() && verb != StepAdapter && !asked("--json") && !asked("--keeper") { // a keeper answers the rn up that started it
		shown := *e
		people := &peopleOutput{out: e.IO.Stdout, notes: e.IO.Stderr, verb: verb}
		shown.IO.Stdout, e = people, &shown
		defer people.flush()
	}
	switch verb {
	case "up":
		return e.runUp(ctx, rest)
	case "push":
		return e.runPush(ctx, rest)
	case "stamp":
		return e.runStamp(ctx, rest)
	case "down":
		if err := noArguments(verb, rest); err != nil {
			return 0, err
		}
		return e.runDown(ctx), nil
	case "status":
		if err := noArguments(verb, rest); err != nil {
			return 0, err
		}
		return e.runControl(ctx, "status"), nil
	case "reload":
		return e.runReload(ctx, rest)
	case "devmenu":
		if err := noArguments(verb, rest); err != nil {
			return 0, err
		}
		return e.runControl(ctx, "devmenu"), nil
	case StepAdapter:
		if !e.Step {
			break
		}
		if err := noArguments(verb, rest); err != nil {
			return 0, err
		}
		return e.runAdapter(ctx), nil
	}
	return 0, fmt.Errorf("%w: unknown rn subcommand %.40s (%s)", ErrUsage, verb, Subcommands)
}

func (e *Env) runControl(ctx context.Context, verb string) int {
	dir, err := e.stateDirectory()
	if err != nil {
		return failure(e.IO.Stdout, err)
	}
	within := 10 * time.Second
	if verb == "reload" {
		within = reloadControlWait
	}
	reply, err := e.controlWithin(ctx, dir, verb, within)
	if errors.Is(err, errNoSession) && verb == "status" {
		answer := map[string]any{"ok": false, "error": "rn", "message": err.Error()}
		if last := lastRun(dir); last != nil {
			answer["last_run"] = last // what the last launch left: its logs and how it ended
		}
		printJSON(e.IO.Stdout, answer)
		return 1
	}
	if err != nil {
		return failure(e.IO.Stdout, err)
	}
	printJSON(e.IO.Stdout, reply)
	return exitFor(reply)
}

func exitFor(answer map[string]any) int {
	if ok(answer) {
		return 0
	}
	return 1
}

func (e *Env) runReload(ctx context.Context, args []string) (int, error) {
	flags, err := parseWords(args, []string{"--expect", "--settle"}, nil)
	if err != nil || len(flags.words) > 0 {
		return 0, errors.Join(ErrUsage, err)
	}
	expect, hasExpect := flags.one("--expect")
	settle, hasSettle := flags.one("--settle")
	if !hasExpect && !hasSettle {
		return e.runControl(ctx, "reload"), nil
	}
	wait := reloadSettle
	if hasSettle {
		seconds, perr := strconv.ParseFloat(settle, 64)
		if perr != nil || seconds < 0 {
			return 0, fmt.Errorf("%w: --settle takes seconds", ErrUsage)
		}
		wait = time.Duration(seconds * float64(time.Second))
	}
	dir, err := e.stateDirectory()
	if err != nil {
		return failure(e.IO.Stdout, err), nil
	}
	result, err := e.reloadWithProof(ctx, dir, expect, wait, 120*time.Second)
	if err != nil {
		return failure(e.IO.Stdout, err), nil
	}
	printJSON(e.IO.Stdout, result)
	return reloadExit(result), nil
}

// reloadExit is rn reload --expect's exit code: exitFor's, and exitNotReloaded for a reload that fetched nothing while the label
// was on screen before and after.
func reloadExit(result map[string]any) int {
	if text(result, "error") == notReloaded {
		return exitNotReloaded
	}
	return exitFor(result)
}

// reloadWithProof reloads through the front and proves it: a fresh bundle request after the reload, its successful response,
// then the expected label on screen (when one is given).
func (e *Env) reloadWithProof(ctx context.Context, dir, expect string, settle, timeout time.Duration) (map[string]any, error) {
	lastFile := filepath.Join(dir, "last-reload")
	var last float64
	if data, err := readPrivateText(lastFile); err == nil {
		last, _ = strconv.ParseFloat(strings.TrimSpace(data), 64)
	}
	waited := max(0, settle-time.Duration((float64(time.Now().UnixNano())/1e9-last)*float64(time.Second)))
	select {
	case <-time.After(waited):
	case <-ctx.Done():
		return nil, ctx.Err()
	}
	// An edit that Fast Refresh already applied puts the label on screen before any reload, and some apps fetch no new bundle
	// after one (MEASURED 2026-12-19, an flb-built Expo SDK 58 debug build: 2 reloads sent, no fetch in 120 s). The reload is still
	// sent, but then the bundle wait is short. A label on screen does not prove the edit (it may predate it), so no fetch is
	// still a failure, with its own exit code.
	onScreen := expect != "" && e.labelOnScreen(ctx, expect, 1)
	bundleWait := timeout
	if onScreen {
		bundleWait = min(timeout, reloadOnScreenWait)
	}
	t0 := float64(time.Now().UnixNano()) / 1e9
	sent, err := e.controlWithin(ctx, dir, "reload", reloadControlWait)
	if err != nil {
		return nil, err
	}
	if !ok(sent) {
		code := text(sent, "error")
		if code == "" {
			code = "not-ready"
		}
		return e.withNext(map[string]any{"ok": false, "error": code, "reload_sent": sent["reload_sent"],
			"message": "the app has no open connection to Metro, so the reload was not sent"}, nil,
			nextstep.Frostline("look").Hint("is the app still running, or does it show an error? A release build never connects to Metro: "+
				"rn push puts this project's JavaScript into it")), nil
	}
	deadline := time.Now().Add(timeout)
	// The keeper answers when the app's bundle request after t0 has ended: it waits on the bundle record's own changes.
	status, serr := e.awaitBundle(ctx, dir, t0, bundleWait)
	if serr == nil && text(status, "error") == "timeout" && bundleWait < timeout && e.bundleInFlight(ctx, dir, t0) {
		// SEC-3510 F2: a fetch that began after the reload is still running: wait for it up to the full bound.
		status, serr = e.awaitBundle(ctx, dir, t0, timeout-bundleWait)
		bundleWait = timeout
	}
	if serr != nil {
		return nil, serr
	}
	if !ok(status) {
		if text(status, "error") == "usage" { // a keeper that predates the wait verb
			return nil, errors.New("this RN session was started by an older frostline and cannot be waited on: frostline rn down, then frostline rn up")
		}
		if text(status, "error") != "timeout" {
			return nil, fmt.Errorf("the session refused the bundle wait: %s", text(status, "error"))
		}
		if onScreen && e.labelOnScreen(ctx, expect, 5) {
			if werr := writePrivateText(lastFile, strconv.FormatFloat(float64(time.Now().UnixNano())/1e9, 'f', 6, 64)); werr != nil {
				return nil, werr
			}
			return e.withNext(map[string]any{"ok": false, "error": notReloaded, "reload_sent": sent["reload_sent"], "reloaded": false,
				"label_on_screen": true, "message": fmt.Sprintf("no new bundle within %d s of the reload; %q was already on screen "+
					"before it", int(bundleWait.Seconds()), expect)}, nil,
				nextstep.Words("if --expect names text your edit added, Fast Refresh already applied it (exit 3 means only this); "+
					"if the label was there before the edit, nothing reloaded: check Metro (CI unset)")), nil
		}
		return e.withNext(map[string]any{"ok": false, "reload_sent": sent["reload_sent"], "reloaded": false,
			"message": fmt.Sprintf("the app did not load a fresh bundle within %d s", int(bundleWait.Seconds()))}, nil,
			nextstep.Frostline("rn", "reload").Hint("check Metro's output first; if Metro runs with CI set (CI runners set it), it does not watch your "+
				"files: unset CI and restart Metro")), nil
	}
	app, _ := status["app"].(map[string]any)
	bundle, _ := app["bundle"].(map[string]any)
	started, _ := bundle["started"].(float64)
	seconds, _ := bundle["seconds"].(float64)
	state, _ := bundle["state"].(string)
	out := map[string]any{"reload_sent": sent["reload_sent"], "reloaded": true, "settle_wait_s": round(waited.Seconds(), 1), "bundle_request_s": round(started-t0, 3), "bundle": state}
	if state != "loaded" {
		reason, _ := bundle["error"].(string)
		if reason == "" {
			reason = state
		}
		out["ok"], out["message"] = false, "the reloaded bundle failed: "+reason
		return out, nil
	}
	out["bundle_ok_s"] = round(started+seconds-t0, 3)
	if expect != "" {
		left := max(5, int(time.Until(deadline).Seconds()))
		seen, serr := e.CLI.JSON(ctx, []string{"wait", expect, "--timeout", strconv.Itoa(left)}, 180*time.Second)
		if serr != nil || !ok(seen) {
			out["ok"], out["message"] = false, fmt.Sprintf("the expected label %q is not on screen after the reload", expect)
			return out, nil //nolint:nilerr // the reload's answer says what failed; this is not the call's own error
		}
		out["ready_s"] = round(float64(time.Now().UnixNano())/1e9-t0, 3)
	}
	if werr := writePrivateText(lastFile, strconv.FormatFloat(float64(time.Now().UnixNano())/1e9, 'f', 6, 64)); werr != nil {
		return nil, werr
	}
	out["ok"] = true
	return out, nil
}

// reloadOnScreenWait is how long a reload waits for a new bundle when the --expect label was already on screen before it.
var reloadOnScreenWait = 15 * time.Second

// reloadControlWait bounds the control 'reload' call: the front's POST /reload (10 s answer) and then its message-socket
// fallback (3 s answer), each after its own dial.
const reloadControlWait = 45 * time.Second

// notReloaded is the error of a reload --expect that fetched no new bundle while the label was on screen before and after;
// rn reload exits exitNotReloaded for it.
const (
	notReloaded     = "not-reloaded"
	exitNotReloaded = 3
)

// awaitBundle asks the session for the app's bundle request that began at or after t0 and has ended, for up to wait.
func (e *Env) awaitBundle(ctx context.Context, dir string, t0 float64, wait time.Duration) (map[string]any, error) {
	return e.controlWithin(ctx, dir, fmt.Sprintf("bundle %.6f %d", t0, int(wait.Seconds())), wait+10*time.Second)
}

// bundleInFlight is whether the app's latest bundle request began at or after t0 and is still loading.
func (e *Env) bundleInFlight(ctx context.Context, dir string, t0 float64) bool {
	status, err := e.control(ctx, dir, "status")
	if err != nil {
		return false
	}
	app, _ := status["app"].(map[string]any)
	bundle, _ := app["bundle"].(map[string]any)
	started, _ := bundle["started"].(float64)
	return started >= t0 && text(bundle, "state") == "loading"
}

// labelOnScreen is the box's wait for LABEL, given SECONDS to appear.
func (e *Env) labelOnScreen(ctx context.Context, label string, seconds int) bool {
	seen, err := e.CLI.JSON(ctx, []string{"wait", label, "--timeout", strconv.Itoa(seconds)}, time.Duration(seconds+30)*time.Second)
	return err == nil && ok(seen)
}

func round(value float64, places int) float64 {
	scale := 1.0
	for range places {
		scale *= 10
	}
	return float64(int64(value*scale+0.5)) / scale
}

// runDown ends the device's session, which ends the forwards the RN session holds, and waits for its keeper to let go.
func (e *Env) runDown(ctx context.Context) int {
	dir, err := e.stateDirectory()
	if err != nil {
		return failure(e.IO.Stdout, err)
	}
	result, err := e.CLI.JSON(ctx, []string{"down", "--no-refill"}, 120*time.Second) // no spare: rn up could not use it (freeDevice)
	if err != nil {
		return failure(e.IO.Stdout, err)
	}
	s := &session{env: e, dir: dir}
	lock, lerr := s.lockSession(ctx)
	if lerr == nil {
		_ = lock.Close()
		result["rn_session"] = "ended"
		endLeftMetros(context.WithoutCancel(ctx), filepath.Dir(dir))
	} else {
		result["rn_session"] = "still-ending"
	}
	printJSON(e.IO.Stdout, result)
	return exitFor(result)
}

// RunningMetroFlag is the hidden option of the MCP server's rn tool: rn up then opens a project only from a Metro that runs, and
// starts no program of the project (its Metro, Expo's tools, which run the project's own files).
const RunningMetroFlag = "--running-metro"

func (e *Env) runUp(ctx context.Context, args []string) (int, error) {
	flags, err := parseWords(args, []string{"--port", "--host", "--minutes", "--wait-for", "--app-arg", "--up-option", "--forward", "--prewarm-limit", "--config-path", "--metro-project"}, []string{"--attach", "--keeper", RunningMetroFlag})
	if err != nil {
		return 0, err
	}
	if len(flags.words) > 1 {
		return 0, fmt.Errorf("%w: rn up takes one app name", ErrUsage)
	}
	o := &Options{Attach: flags.on["--attach"], Keeper: flags.on["--keeper"], RunningMetro: flags.on[RunningMetroFlag], AppArgs: flags.values["--app-arg"], UpOptions: flags.values["--up-option"]}
	if len(flags.words) == 1 {
		o.App = flags.words[0]
	}
	port, hasPort, err := flags.number("--port", 1, 65535)
	if err != nil {
		return 0, err
	}
	if o.Minutes, _, err = flags.number("--minutes", 1, maxMinutes); err != nil {
		return 0, err
	}
	if o.Minutes == 0 {
		o.Minutes = 60
	}
	o.Host = loopbackHost
	if host, found := flags.one("--host"); found {
		o.Host = host
	}
	if addr, perr := netip.ParseAddr(o.Host); perr != nil || !addr.Is4() || !addr.IsLoopback() {
		return failure(e.IO.Stdout, errors.New("the packager host must be an IPv4 loopback address")), nil //nolint:nilerr // the failure is the answer
	}
	o.WaitFor, _ = flags.one("--wait-for")
	o.ConfigPath, _ = flags.one("--config-path")
	if limit, found := flags.one("--prewarm-limit"); found {
		seconds, perr := strconv.ParseFloat(limit, 64)
		if perr != nil {
			return 0, fmt.Errorf("%w: --prewarm-limit takes seconds", ErrUsage)
		}
		o.PrewarmLimit = time.Duration(seconds * float64(time.Second))
	}
	if hasPort {
		o.Port = port
	}
	if o.Forward, err = ForwardPorts(flags.values["--forward"]); err != nil {
		return failure(e.IO.Stdout, err), nil
	}
	forwardGiven := len(flags.values["--forward"]) > 0
	if !o.Keeper { // a keeper is started with everything already resolved
		if err = e.resolveUp(o, hasPort, forwardGiven); err != nil {
			return e.refuse(e.IO.Stdout, o, err), nil
		}
	} else {
		o.Project, _ = flags.one("--metro-project")
		if o.Port == 0 {
			o.Port = 8081
		}
	}
	if err = ValidUpOptions(o.UpOptions); err != nil {
		return failure(e.IO.Stdout, err), nil
	}
	dir, err := e.stateDirectory()
	if err != nil {
		return failure(e.IO.Stdout, err), nil
	}
	if !o.Keeper {
		if o.fetched, err = e.openExpo(ctx, o, dir); err != nil {
			return e.refuse(e.IO.Stdout, o, err), nil
		}
	}
	return e.runSession(ctx, o, dir), nil
}

// resolveUp fills what the command line left out from .frostline.yaml, then from the built-in defaults.
func (e *Env) resolveUp(o *Options, hasPort, forwardGiven bool) error {
	cfg, path, err := ReadConfig(e.Cwd)
	if err != nil {
		return err
	}
	o.ConfigPath = path
	if o.App == "" {
		o.App = cfg.App
	}
	if !hasPort {
		o.Port = 8081
		if cfg.Has.Metro {
			o.Port = cfg.Metro
		}
	}
	project, err := e.expoFor(o.App)
	if err != nil {
		return err
	}
	o.expo = project
	if o.App == "" && project == nil {
		return fmt.Errorf("name the app: frostline rn up APP (frostline app list lists them), or set app: in %s", ConfigName)
	}
	if !forwardGiven {
		o.Forward = cfg.Forward
	}
	if o.WaitFor == "" {
		o.WaitFor = cfg.Ready
	}
	seen := map[int]bool{o.Port: true}
	for _, port := range o.Forward {
		switch {
		case port == o.Port:
			return fmt.Errorf("port %d is the Metro port, which is always forwarded: take it out of the forward ports", port)
		case seen[port]:
			return errors.New("a forward port is listed twice")
		}
		seen[port] = true
	}
	if len(o.Forward) > MaxBackends {
		return fmt.Errorf("at most %d forward ports besides Metro", MaxBackends)
	}
	return nil
}

// runSession starts the session: in this process (--attach, and a keeper), or detached with this process answering.
func (e *Env) runSession(ctx context.Context, o *Options, dir string) int {
	answer := func(result map[string]any, _ bool) {
		printJSON(e.IO.Stdout, result)
		if o.Attach && !o.Keeper {
			e.humanSummary(result)
		}
	}
	if o.Keeper {
		kctx, cancel := context.WithCancel(ctx)
		defer cancel()
		answered := make(chan struct{})
		once := false
		go func() { // a caller that dies before it has the answer (SIGKILL, a closed terminal) leaves no session behind
			_, _ = io.Copy(io.Discard, e.IO.Stdin)
			select {
			case <-answered:
			default:
				cancel()
			}
		}()
		return e.launch(kctx, o, dir, func(result map[string]any, ready bool) {
			if !once {
				once = true
				close(answered)
			}
			printJSON(e.IO.Stdout, result)
			_ = ready
		})
	}
	if live, err := e.control(ctx, dir, "status"); err == nil && ok(live) {
		result := e.adopt(ctx, o, live)
		printJSON(e.IO.Stdout, result)
		e.humanSummary(result)
		return exitFor(result)
	}
	if o.Attach {
		return e.launch(ctx, o, dir, answer)
	}
	result, _, code := e.spawnSession(ctx, o, dir, upDeadline)
	if o.fetched != nil {
		result["expo_go"] = o.fetched
	}
	if o.warning != "" && (ok(result) || kept(result)) {
		warn(result, o.warning)
	}
	printJSON(e.IO.Stdout, result)
	e.humanSummary(result)
	return code
}

// kept says whether a launch answer that is not ok left its session running: the app is up and only its --wait-for label
// did not show.
func kept(result map[string]any) bool {
	k, _ := result["session_kept"].(bool)
	return k
}

// adopt is `rn up` over a session that already runs on this device. As a second `up` of the running app answers already, the
// same app on the same Metro port and forward ports is that session again: it is checked for --wait-for, never relaunched. A
// session of another app, project or port is refused with the way out, and so is one whose Metro has ended: no edit would show.
func (e *Env) adopt(ctx context.Context, o *Options, live map[string]any) map[string]any {
	app, _ := live["rn_app"].(string)
	port, _ := live["metro_port"].(float64)
	if app != o.App || int(port) != o.Port || !samePorts(live["forward_ports"], o.Forward) {
		what := "an RN session of another frostline"
		if app != "" {
			what = fmt.Sprintf("an RN session of %s (Metro port %d)", app, int(port))
		}
		return e.withNext(map[string]any{"ok": false, "error": "busy", "message": what + " is already active on this device"}, o,
			elsewhere(ctx, o).Hint("the same app, Metro port and forward ports would use the running session"))
	}
	if shown := text(live, "project"); o.Project != "" && !sameFolder(shown, o.Project) {
		if shown == "" {
			shown = "another project"
		}
		return e.withNext(map[string]any{"ok": false, "error": "busy", "message": "this device shows " + shown + ", not " + o.Project}, o, elsewhere(ctx, o))
	}
	shown, _ := live["app"].(map[string]any)
	if trouble := e.trouble(ctx, o, text(live, "project"), text(live, "metro_log"), shown, false); trouble != nil {
		trouble["ok"] = false
		return trouble
	}
	result := map[string]any{"ok": true, "already": true, "session": live["session"], "keeper_pid": live["keeper_pid"],
		"forwards": live["forwards"]}
	if log := text(live, "metro_log"); log != "" {
		result["metro_log"] = log
	}
	if rows, _ := live["forwards"].([]any); len(rows) > 0 {
		if first, _ := rows[0].(map[string]any); first != nil {
			result["metro_url"] = "http://" + text(first, "device")
		}
	}
	if o.ConfigPath != "" {
		result["config"] = o.ConfigPath
	}
	if o.WaitFor != "" {
		ready, err := e.CLI.JSON(ctx, []string{"wait", o.WaitFor, "--timeout", "60"}, 90*time.Second)
		if err != nil {
			ready = map[string]any{"ok": false, "message": err.Error()}
		}
		result["app_ready"], result["ok"] = ready, ok(ready)
		if !ok(ready) {
			result["error"], result["session_kept"] = "not-ready", true
			result["message"] = fmt.Sprintf("the app is up, but %q did not show within 60 s", o.WaitFor)
			e.withNext(result, o, otherLabel(o, ready))
		}
	}
	return result
}

// elsewhere is the next step where this device has another session. That one may be somebody's work: it is looked at first, and a second device
// shows this app beside it.
func elsewhere(ctx context.Context, o *Options) nextstep.Step {
	second := append([]string{"--device", "second"}, upWords(o, freePortAfter(ctx, o))...)
	return nextstep.Frostline("rn", "status").Or(nextstep.Frostline(second...)).
		Hint("when that session is yours, end it with rn down and run this again; the other command starts a second device beside it")
}

// otherLabel is the next step where the app is up and the label of --wait-for did not show: ready is what the wait answered.
func otherLabel(o *Options, ready map[string]any) nextstep.Step {
	next := nextstep.Frostline("look").Hint("the device and its forwards stay up: run this again with a label that is there, it uses this session")
	if near, _ := ready["near_matches"].([]any); len(near) > 0 {
		if label, isText := near[0].(string); isText {
			with := *o
			with.WaitFor = label
			next = nextstep.Frostline(upWords(&with, o.Port)...).
				Hint("the device and its forwards stay up, and this uses the same session; app_ready.near_matches has the other labels that are close")
		}
	}
	return next.Hint("rn down ends the session, if it is yours") // it may have run before this call
}

// samePorts says whether a session's forward ports (a JSON list) are exactly these, in any order.
func samePorts(raw any, ports []int) bool {
	list, _ := raw.([]any)
	if len(list) != len(ports) {
		return false
	}
	want := map[int]bool{}
	for _, p := range ports {
		want[p] = true
	}
	for _, v := range list {
		n, isNumber := v.(float64)
		if !isNumber || !want[int(n)] {
			return false
		}
		delete(want, int(n))
	}
	return len(want) == 0
}

// keeperArgs is the `rn up` argument list that starts a keeper with everything resolved.
func keeperArgs(o *Options) []string {
	args := []string{"rn", "up", o.App, "--port", strconv.Itoa(o.Port), "--host", o.Host, "--minutes", strconv.Itoa(o.Minutes), "--keeper"}
	if o.WaitFor != "" {
		args = append(args, "--wait-for", o.WaitFor)
	}
	for _, port := range o.Forward {
		args = append(args, "--forward", strconv.Itoa(port))
	}
	for _, arg := range o.AppArgs {
		args = append(args, "--app-arg="+arg)
	}
	for _, opt := range o.UpOptions {
		args = append(args, "--up-option="+opt)
	}
	if o.PrewarmLimit > 0 {
		args = append(args, "--prewarm-limit", strconv.FormatFloat(o.PrewarmLimit.Seconds(), 'f', -1, 64))
	}
	if o.ConfigPath != "" {
		args = append(args, "--config-path", o.ConfigPath)
	}
	if o.Project != "" {
		args = append(args, "--metro-project", o.Project)
	}
	if o.RunningMetro {
		args = append(args, RunningMetroFlag)
	}
	return args
}

// spawnSession runs the session as a process of its own and answers (launch result, keeper pid or 0, exit code). A ready
// keeper holds the forwards until the device goes down. One that did not get ready has ended, forwards included, before this
// returns.
func (e *Env) spawnSession(ctx context.Context, o *Options, dir string, limit time.Duration) (map[string]any, int, int) {
	keeperLog, err := os.OpenFile(filepath.Join(dir, "keeper.log"), os.O_WRONLY|os.O_CREATE|os.O_APPEND|syscall.O_NOFOLLOW, 0o600) // #nosec G304 -- inside the private state folder
	if err != nil {
		return map[string]any{"ok": false, "error": "rn", "message": err.Error()}, 0, 1
	}
	defer func() { _ = keeperLog.Close() }()
	outR, outW, err := os.Pipe()
	if err != nil {
		return map[string]any{"ok": false, "error": "rn", "message": err.Error()}, 0, 1
	}
	inR, inW, err := os.Pipe()
	if err != nil {
		_, _ = outR.Close(), outW.Close()
		return map[string]any{"ok": false, "error": "rn", "message": err.Error()}, 0, 1
	}
	cmd := e.CLI.Command(context.WithoutCancel(ctx), keeperArgs(o)...)
	cmd.Stdin, cmd.Stdout, cmd.Stderr = inR, outW, keeperLog
	cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
	startErr := cmd.Start()
	_, _ = inR.Close(), outW.Close()
	if startErr != nil {
		_, _ = outR.Close(), inW.Close()
		return map[string]any{"ok": false, "error": "rn", "message": startErr.Error()}, 0, 1
	}
	defer func() { _, _ = outR.Close(), inW.Close() }()
	lines := make(chan []byte, 1)
	go func() {
		var line []byte
		buf := make([]byte, 1)
		for len(line) == 0 || line[len(line)-1] != '\n' {
			if n, rerr := outR.Read(buf); n > 0 {
				line = append(line, buf[:n]...)
			} else if rerr != nil {
				break
			}
		}
		lines <- line
	}()
	reaped := make(chan struct{})
	var status syscall.WaitStatus
	go func() { _ = cmd.Wait(); status, _ = cmd.ProcessState.Sys().(syscall.WaitStatus); close(reaped) }()
	var line []byte
	select {
	case line = <-lines:
	case <-time.After(limit):
	case <-ctx.Done():
		_ = cmd.Process.Signal(syscall.SIGTERM)
		endSession(cmd, reaped)
		return map[string]any{"ok": false, "error": "rn", "message": "interrupted while the RN session started"}, 0, 130
	}
	var result map[string]any
	if json.Unmarshal(line, &result) == nil && result != nil && (ok(result) || kept(result)) {
		code := exitFor(result)
		select {
		case <-reaped:
			return result, 0, code
		default:
			return result, cmd.Process.Pid, code
		}
	}
	if result == nil {
		_ = cmd.Process.Signal(syscall.SIGTERM)
		result = e.withNext(map[string]any{"ok": false, "error": "rn", "message": "the RN session did not report a launch result"}, o,
			nextstep.Frostline("status").Hint("why is in "+filepath.Join(dir, "keeper.log")+"; a device that this launch left up ends with down"))
	}
	endSession(cmd, reaped)
	code := status.ExitStatus()
	if code <= 0 {
		code = 1
	}
	return result, 0, code
}

// endSession waits for a session that is ending (its forwards close first); one that does not is killed.
func endSession(cmd *exec.Cmd, reaped <-chan struct{}) {
	select {
	case <-reaped:
	case <-time.After(reapWait):
		_ = cmd.Process.Kill() // its forward agents see their input close
		<-reaped
	}
}

// runAdapter is `rn adapter`, the `reload: {kind: rn}` project adapter: one JSON request on stdin. up starts
// the RN session as a process of its own (it holds the device forward until the device goes down) and answers its launch
// result; reload reloads with proof. config: {service: NAME (the packager service), port: N, ready: LABEL, settle_s: S}.
func (e *Env) runAdapter(ctx context.Context) int {
	var request adapterRequest
	data, err := io.ReadAll(io.LimitReader(e.IO.Stdin, 1<<20))
	if err == nil {
		err = json.Unmarshal(data, &request)
	}
	if err != nil {
		return failure(e.IO.Stdout, err)
	}
	result, err := e.adapt(ctx, &request)
	if err != nil {
		return failure(e.IO.Stdout, err)
	}
	printJSON(e.IO.Stdout, result)
	return exitFor(result)
}

type adapterRequest struct {
	Config   map[string]any `json:"config"`
	Services map[string]struct {
		Port int `json:"port"`
	} `json:"services"`
	Action  string   `json:"action"`
	Expect  string   `json:"expect_visible"`
	App     string   `json:"app"`
	Launch  []string `json:"launch"`
	Minutes int      `json:"minutes"`
}

// validate refuses an `up` request whose app or minutes cannot go into a keeper's command line: the app is a positional
// word there, so one that starts with "-" would be read as an option.
func (r *adapterRequest) validate() error {
	if !configAppRx.MatchString(r.App) {
		return errors.New("app must be an app name: a letter or digit, then up to 63 letters, digits, dots, spaces, underscores or hyphens")
	}
	if r.Minutes < 0 || r.Minutes > maxMinutes {
		return fmt.Errorf("minutes must be 1 to %d", maxMinutes)
	}
	return nil
}

func (e *Env) adapt(ctx context.Context, request *adapterRequest) (map[string]any, error) {
	expect := request.Expect
	if ready, present := request.Config["ready"]; expect == "" && present {
		label, isString := ready.(string)
		if !isString {
			return nil, errors.New("config ready must be a label")
		}
		expect = label
	}
	dir, err := e.stateDirectory()
	if err != nil {
		return nil, err
	}
	switch request.Action {
	case "reload":
		settle := reloadSettle.Seconds()
		if raw, present := request.Config["settle_s"]; present {
			value, isNumber := raw.(float64)
			if !isNumber || value < 0 || value > 300 {
				return nil, errors.New("config settle_s must be 0 to 300 seconds")
			}
			settle = value
		}
		return e.reloadWithProof(ctx, dir, expect, time.Duration(settle*float64(time.Second)), 120*time.Second)
	case "up":
		if err := request.validate(); err != nil {
			return nil, err
		}
	default:
		return nil, errors.New("unknown adapter action")
	}
	port := 8081
	if service, _ := request.Config["service"].(string); service != "" {
		port = request.Services[service].Port
		if port < 1 || port > 65535 {
			return nil, fmt.Errorf("the packager service %s has no ready port", service)
		}
	} else if raw, present := request.Config["port"]; present {
		value, isNumber := raw.(float64)
		if !isNumber || value < 1 || value > 65535 || value != float64(int(value)) {
			return nil, errors.New("config port must be 1 to 65535")
		}
		port = int(value)
	}
	o := &Options{App: request.App, Port: port, Host: "127.0.0.1", Minutes: request.Minutes, WaitFor: expect, PrewarmLimit: AdapterPrewarm, Keeper: true}
	if o.Minutes == 0 {
		o.Minutes = 60
	}
	for _, word := range request.Launch {
		if value, found := strings.CutPrefix(word, "--app-arg="); found {
			o.AppArgs = append(o.AppArgs, value)
		} else {
			o.UpOptions = append(o.UpOptions, word)
		}
	}
	if verr := ValidUpOptions(o.UpOptions); verr != nil {
		return nil, verr
	}
	result, pid, _ := e.spawnSession(ctx, o, dir, adapterDeadine)
	if pid > 0 {
		result["session_pid"] = pid
	} else {
		result["session_pid"] = nil
	}
	return result, nil
}

// IsStep is the hidden step of the rn front: the project reload adapter.
func IsStep(command string) bool { return command == StepAdapter }

// First is the first word, or "" for none.
func First(words []string) string {
	if len(words) == 0 {
		return ""
	}
	return words[0]
}

// Adapter reports words that are the hidden adapter step.
func Adapter(words []string) bool { return First(words) == StepAdapter }

// Args splits a front's words into rn's own arguments and whether they are a hidden step, whose words are all rn's.
func Args(words []string) ([]string, bool) {
	if len(words) == 0 {
		return nil, false
	}
	if words[0] == "rn" {
		return words[1:], false
	}
	return words, true
}

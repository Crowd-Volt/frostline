// Command frostline is the caller-side front for the box service.
package main

import (
	"bytes"
	"cmp"
	"context"
	"crypto/rand"
	"errors"
	"fmt"
	"io"
	"os"
	"os/signal"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"unsafe"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/cli/agentshell"
	"frostline/cli/answer"
	"frostline/cli/argparse"
	"frostline/cli/callerio"
	"frostline/cli/coderun"
	"frostline/cli/compare"
	"frostline/cli/each"
	"frostline/cli/frontargs"
	"frostline/cli/frontdocs"
	"frostline/cli/local"
	"frostline/cli/lookcall"
	"frostline/cli/newer"
	"frostline/cli/recordanalyze"
	"frostline/cli/refusal"
	"frostline/cli/remote"
	"frostline/cli/rn"
	"frostline/cli/serve"
	"frostline/cli/servebox"
	"frostline/cli/team"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/render"
	"frostline/schema"
	"frostline/session"
)

type frontend struct {
	stdin         io.Reader
	stdout        io.Writer
	stderr        io.Writer
	remote        remoteCaller
	shell         *agentshell.Session // the agent session whose own shell this command runs in, nil for a person's
	lookupEnv     func(string) (string, bool)
	uid           func() int
	getenv        func(string) string
	exec          func(string, []string, []string) int
	legacy        func(string, []string) int
	extension     func(*extensionCall) (int, bool)
	confDir       func() (string, error)
	dial          func(remote.Resolved) (remoteCaller, error)
	selfBuild     func() (https.Build, error)
	serveRun      func(context.Context, *serve.Options) error
	remoteContext *remote.Resolved // the context a remote call runs in
	updateSmoke   remote.Smoke     // nil: start the downloaded build once (tests replace it)
	home          func() (string, error)
	compareInvoke compare.Invoker
	client        local.Client
	executable    string
	boxFront      string // tests name another than installedWrapper
	device        string // the phone the call named (--device, FROSTLINE_DEVICE), which its next steps name too
	contextName   string // --context of this call, for the calls a workflow of the front makes
	updater       string
	admin         servebox.Admin // the admin's files (tests name others)
	arbiter       team.Asker     // the team arbiter (tests set it)
	rawArgv       []string       // the argv as asked; a self-update re-runs it
	tty           wire.TTY
}

func main() {
	stdoutTTY, width := terminal(os.Stdout)
	stderrTTY, _ := terminal(os.Stderr)
	app := frontend{stdin: os.Stdin, stdout: os.Stdout, stderr: os.Stderr, getenv: os.Getenv, lookupEnv: os.LookupEnv, uid: os.Getuid, updater: "/usr/local/lib/frostline/frostline_update.py", exec: execute, legacy: executeLegacyCaller,
		client: local.DefaultClient(), tty: wire.TTY{Stdout: stdoutTTY, Stderr: stderrTTY, Cols: width}}
	code := app.run(context.Background(), os.Args[1:])
	remote.EndSteps(app.stdout, app.stderr)
	os.Exit(code)
}

func (app *frontend) run(ctx context.Context, argv []string) int {
	_ = callerio.SettleWorkingDirectory()
	if code, handled := session.Command(ctx, argv, app.getenv, app.stdout, app.self()); handled {
		return code
	}
	if len(argv) == 2 && argv[0] == forwardDaemonCommand {
		return app.forwardDaemon(ctx, argv[1])
	}
	if code, handled := app.unitCommand(ctx, argv); handled {
		return code
	}
	if code, handled := coderun.Hidden(ctx, argv, app.stdout, app.stderr, configuredKit()); handled {
		return code
	}
	if code, handled := each.Front(ctx, argv, app.stdin, app.stdout, app.tty.Stdout, app.getenv); handled {
		return code
	}
	if code, handled := app.reviewJob(ctx, argv); handled {
		return code
	}
	dispatchOnly := len(argv) >= 2 && argv[0] == "_dispatch" && argv[1] == "--"
	if dispatchOnly {
		argv = argv[2:]
	}
	raw := argv
	argv, solo := argparse.TakeSolo(argv)
	argv, contextName, contextOK := takeContext(argv)
	_, explicitDevice := callerio.TakeDevice(argv, "")
	argv, device := callerio.TakeDevice(argv, app.getenv("FROSTLINE_DEVICE"))
	if solo {
		// --solo names the box's single session: a --device with it is refused, FROSTLINE_DEVICE ignored.
		if explicitDevice != "" {
			_, _ = fmt.Fprintln(app.stderr, "frostline: --solo names the box's single session; drop --device")
			return 2
		}
		device = ""
	}
	app.device = string(device)
	tty := app.tty
	columns, _ := strconv.Atoi(app.getenv("COLUMNS"))
	if columns > 0 && columns <= 1000 {
		tty.Cols = columns
	}
	opts := argparse.Terminal(tty.Cols, tty.Stdout, app.getenv)
	opts.Device = app.device
	session := app.getenv("FROSTLINE_SESSION")
	if session != "" && !namedDevice(session, 14) {
		_, _ = fmt.Fprintln(app.stderr, "frostline:", invalidSession)
		return 2
	}
	tokens, jsonMode := callerTokens(argv, opts.JSON)
	command := ""
	if len(tokens) > 0 {
		command = tokens[0]
	}
	if route, served := callerio.SoloServedByFront(tokens); solo && served {
		// Front-served routes have no single-session meaning: refuse, not drop --solo.
		return app.refuse(command, jsonMode, render.ClientUsage,
			"--solo is not supported for "+route, nextstep.Help(command), 2)
	}
	if device == "" && session != "" && command != "mcp" && !solo {
		device = sessionDevice(session)
	}
	if !contextOK {
		return app.refuse(command, jsonMode, render.ClientUsage, "--context needs a context name", nextstep.Frostline("context", "ls"), 2)
	}
	switch {
	case dispatchOnly && contextName != "":
		// _dispatch always runs on this machine, so a context cannot be honoured: refuse it.
		return app.refuse(command, jsonMode, render.ClientUsage, "_dispatch runs on this machine; --context is not accepted", nextstep.Step{}, 2)
	case !dispatchOnly && !app.contextsAllowed() && (contextName != "" || app.getenv("FROSTLINE_CONTEXT") != ""):
		return app.refuse(command, jsonMode, render.ClientPermission, contextsRefused, nextstep.Words("run Frostline from your own account"), 2)
	}
	app.stdout, app.stderr = app.namingContext(contextName, dispatchOnly || command == "mcp")
	kit := configuredKit()
	catalog, err := schema.Commands()
	if err != nil {
		return writeFailure(app.stderr, err)
	}
	color := tty.Stderr && app.getenv("NO_COLOR") == ""
	licence, code, handled := argparse.AnswerVersion(&catalog, command, argv, opts, app.stdout, app.stderr, color)
	if handled {
		return code
	}
	view, helpJSON := render.VersionView{JSON: opts.AskedJSON(argv), Licence: licence}, frontdocs.JSONAsked(argv)
	if refused := frontdocs.HelpRefusal(&catalog, tokens, opts); refused != nil && !dispatchOnly {
		return refused.Print(app.stdout, app.stderr, jsonMode, color)
	}
	if !dispatchOnly {
		if slices.Equal(tokens, []string{"help", "team"}) {
			return app.answered("help", helpJSON, frontdocs.HelpTeam(app.stdout, helpJSON))
		}
		// version and help via a context: this machine and the box.
		if code, handled := app.routeContextInfo(ctx, tokens, contextName, view, opts, helpJSON); handled {
			return code
		}
	}
	if command == "version" || command == "--version" {
		if problem := deviceProblem(device, command); problem != "" {
			return app.refuse(command, jsonMode, render.ClientUsage, problem, nextstep.Help(command), 2)
		}
		if err = render.Version(ctx, app.stdout, local.InstalledKit(kit), view); err != nil {
			return writeFailure(app.stderr, err)
		}
		return 0
	}
	if !dispatchOnly {
		if code, handled := app.routeContexts(ctx, tokens, jsonMode); handled {
			return code
		}
		if code, handled := app.routeUpdate(ctx, tokens, contextName, jsonMode); handled {
			return code
		}
	}
	if help, asked := team.StrangerHelp(&app.admin, app.uid, command, tokens); asked && !dispatchOnly && app.remote == nil {
		code, _ := argparse.Answer(&catalog, help, opts, app.stdout, app.stderr, color)
		return code
	}
	if page := frontdocs.Help(&catalog, tokens, device, helpJSON, opts, shippedRows(&catalog, kit)); page != "" && !dispatchOnly {
		return app.printResult(false, nil, page)
	}
	if command == "" || command == "-h" || command == "--help" || command == "--help-all" {
		return app.legacy(kit, raw)
	}
	if len(argv) > 0 && argv[0] == "_dispatch" {
		return writeFailure(app.stderr, errInternalUsage)
	}
	known := func(path string) bool { _, ok := catalog.Verbs[path]; return ok }
	if kind, text, next, renamed := refusal.Command(tokens, known); text != "" && !dispatchOnly {
		if renamed != nil {
			return renamed.Write(app.stdout, app.stderr, command, app.device, jsonMode)
		}
		return app.refuse(command, jsonMode, kind, text, next, 2)
	}
	if len(tokens) > 0 && command == "up" && exposesAppURL(tokens[1:]) {
		return app.refuse(command, jsonMode, render.ClientUsage, "pass URLs with userinfo, a query or a fragment via --secrets and --secret-arg", nextstep.Help("up"), 2)
	}
	if key, _, _ := strings.Cut(command, "="); key == "--dev-overlay" {
		return app.refuse("up", jsonMode, render.ClientPermission, "--dev-overlay is not offered by the installed command", nextstep.Step{}, 2)
	}
	origin := callOrigin(app.lookupEnv)
	if !dispatchOnly {
		if code, handled := app.routeReview(ctx, tokens, jsonMode, contextName); handled {
			return code
		}
		app.shell = agentshell.Of(ctx, &agentshell.Command{Name: command, Origin: origin, Getenv: app.getenv, Client: &app.client,
			Remote: func() bool { return app.remote != nil || app.contextChosen(contextName) }})
		if device == "" && !solo {
			device = app.shell.Device(tokens)
		}
		short := app.shell.Reads() && !opts.AskedJSON(argv) && !argparse.AskedVerbose(argv)
		if shown := answer.For(app.stdout, tokens, device, short); shown != nil && jsonMode {
			app.stdout = shown
			defer func() { shown.Flush(); app.stdout = shown.Out }()
		}
		app.contextName = contextName
		if code, handled := app.routeAt(ctx, tokens, jsonMode, contextName, string(device)); handled {
			return code
		}
		if code, handled := app.routeCompare(ctx, tokens, jsonMode, contextName, string(device)); handled {
			return code
		}
		if code, handled := app.routeAgentDevice(ctx, tokens, jsonMode, contextName, explicitDevice); handled {
			return code
		}
		if code, handled := app.routeView(ctx, tokens, jsonMode, contextName, string(device)); handled {
			return code
		}
		if code, handled := app.routeDeviceHub(ctx, tokens, jsonMode, contextName, explicitDevice); handled {
			return code
		}
		if code, handled := app.routeSimctl(ctx, tokens, raw); handled {
			return code
		}
		if code, handled := app.routeAppium(ctx, tokens, jsonMode, contextName, string(device)); handled {
			return code
		}
		refuse := func(kind render.ClientErrorKind, message string, next nextstep.Step, code int) int {
			return app.refuse("record analyze", jsonMode, kind, message, next, code)
		}
		failed := func(err error) int { return writeFailure(app.stderr, err) }
		if code, handled := recordanalyze.Route(tokens, app.stdout, jsonMode, refuse, failed); handled {
			return code
		}
	}
	if len(tokens) > 2 && tokens[0] == "_enroll" && tokens[1] == "mint" && restrictedOrigin(app.lookupEnv) {
		return app.refuse("_enroll", jsonMode, render.ClientPermission, "invites require a direct shell as your Unix account", nextstep.Words("ask an administrator at a direct shell"), 2)
	}
	if forwardMutation(tokens) && restrictedOrigin(app.lookupEnv) {
		return app.refuse("net forward", jsonMode, render.ClientPermission,
			"forward changes require a direct shell as your Unix account", nextstep.Frostline("net", "status"), 2)
	}
	if !dispatchOnly {
		caller, rc, rerr := app.resolveRemote(contextName)
		if rerr != nil {
			return app.remoteFailure(command, jsonMode, rerr)
		}
		if caller != nil {
			if refusal := remoteRefusal(command, catalog.RouteVerb(tokens)); refusal != "" && !argparse.Mistyped(&catalog, command) {
				return app.refuse(command, jsonMode, render.ClientUsage, refusal, rc.InShell(command), 2)
			}
			app.remote = caller
			app.remoteContext, app.rawArgv = &rc, raw
			if device == "" && !solo {
				device = wire.DeviceID(rc.Device)
			}
			if command == "rn" {
				_, words, _, extJSON := extensionCommand(argv)
				return app.rnCommand(ctx, words, &rc, device, jsonMode || extJSON)
			}
			if rn.IsStep(command) {
				return app.rnCommand(ctx, tokens, &rc, device, jsonMode)
			}
			if len(tokens) > 1 && command == "net" && tokens[1] == "forward" {
				if code, handled := app.forwardThroughContext(ctx, tokens, &rc, device, jsonMode); handled {
					return code
				}
			}
			if command == "mcp" {
				return app.contextMCP(ctx, tokens, &rc, device, explicitDevice, jsonMode)
			}
		}
	}
	if !dispatchOnly && app.remote == nil && rn.IsStep(command) {
		if device == "" {
			device = wire.DeviceID(app.getenv("FROSTLINE_DEVICE"))
		}
		return app.rnCommand(ctx, tokens, nil, device, jsonMode)
	}
	if !dispatchOnly && app.remote == nil && command == "net" && len(tokens) > 1 && tokens[1] == "forward" && !helpRequested(tokens[2:]) {
		return app.forwardOnBox(ctx, tokens, device, jsonMode)
	}
	if !dispatchOnly && app.remote == nil && command == "rn" {
		_, words, _, extJSON := extensionCommand(argv) // --device is out of argv, wherever it stood
		return app.rnCommand(ctx, words, nil, device, jsonMode || extJSON)
	}
	if !dispatchOnly && app.remote == nil {
		name, extensionArgs, extensionDevice, extensionJSON := extensionCommand(raw)
		if len(extensionArgs) > 0 && name != "" && !catalog.Owns(name) { // a reserved name: Resolve finds none
			if extensionDevice == "" {
				extensionDevice = wire.DeviceID(app.getenv("FROSTLINE_DEVICE"))
			}
			call := extensionCall{kit: kit, argv: extensionArgs, device: extensionDevice, json: opts.JSON || extensionJSON,
				lookup: app.lookupEnv, stdout: app.stdout, stderr: app.stderr}
			if code, handled := app.runExtension(&call); handled {
				return code
			}
		}
	}
	if problem := deviceProblem(device, catalog.RouteVerb(tokens)); problem != "" {
		return app.refuse(command, jsonMode, render.ClientUsage, problem, nextstep.Help(command), 2)
	}
	if message, next, refused := team.StrangerRefusal(&app.admin, app.uid, command, tokens); refused && app.remote == nil {
		return app.refuse(command, jsonMode, render.ClientPermission, message, next, 1)
	}
	if !dispatchOnly && app.remote == nil {
		if code, handled := app.routeCaller(ctx, kit, raw, argv, device, opts.JSON); handled {
			return code
		}
	}
	if !dispatchOnly && app.remote == nil {
		if code, handled := app.routeMCP(ctx, tokens, device, kit, jsonMode); handled {
			return code
		}
	}
	if status, known := schema.CoreRoute(catalog.RouteVerb(tokens)); app.remote == nil && status != schema.RoutePublic && (known || catalog.Owns(command)) {
		if page := frontdocs.VerbHelp(&catalog, argv, opts); page != "" {
			return app.printResult(false, nil, page)
		}
		return app.legacy(kit, raw)
	}
	parsed, err := argparse.Parse(&catalog, argv, opts)
	if err != nil {
		var usage *argparse.UsageError
		if errors.As(err, &usage) {
			return usage.Print(app.stdout, app.stderr, parsed.JSON, color)
		}
		return writeFailure(app.stderr, err)
	}
	if parsed.Help != "" {
		if _, writeErr := fmt.Fprint(app.stdout, parsed.Help); writeErr != nil {
			return writeFailure(app.stderr, writeErr)
		}
		return 0
	}

	return app.callCore(ctx, &catalog, parsed, callTarget{device: device, solo: solo}, tty, origin, dispatchOnly)
}

// callTarget is where a call goes: a device, or the box's single session (--solo).
type callTarget struct {
	device wire.DeviceID
	solo   bool
}

func (app *frontend) callCore(ctx context.Context, catalog *schema.Catalog, parsed argparse.Result, target callTarget, tty wire.TTY, origin wire.Origin, dispatchOnly bool) int {
	device := target.device
	cwd := callerio.SettleWorkingDirectory()
	var err error
	verb := parsed.Verb // a path verb is called as its path (`state clear`); the others as their first word
	if _, isPath := catalog.Verbs[parsed.Verb]; !isPath || !catalog.Callable(parsed.Verb) {
		verb, _, _ = strings.Cut(parsed.Verb, " ")
	}
	grammar := catalog.Parser(parsed.Verb)
	home, _ := os.UserHomeDir()
	if run := frontargs.For(catalog, parsed); run != nil {
		return run(ctx, parsed.Args, &frontargs.Front{Stdout: app.stdout, Stderr: app.stderr, Home: home, JSON: parsed.JSON, Device: app.device,
			Look: func(ctx context.Context, args schema.RawArgs, stdout, stderr io.Writer) int {
				sub := *app // the same call, device and context; only what it writes is kept
				sub.stdout, sub.stderr = stdout, stderr
				return sub.callCore(ctx, catalog, argparse.Result{Verb: parsed.Verb, Args: args, JSON: true}, target, tty, origin, false)
			},
			Root: app.uid != nil && app.uid() == 0, Call: app.testCall,
			Refuse: func(kind, message string, next nextstep.Said, code int) int {
				return writeCommandError(app.stdout, app.stderr, verb, parsed.JSON, render.ClientErrorKind(kind), message, next, code)
			}})
	}
	var shot *screenshotReply
	if verb == "look" && !dispatchOnly {
		shot = lookOutResult(parsed.Args, home)
		if shot != nil {
			if kind, message := screenshotDestination(shot.path); kind != "" {
				closed, _ := screenshotDestination(observe.Picture)
				lookcall.NotSaved(app.stdout, app.stderr, parsed.JSON, kind, message, lookcall.Elsewhere(closed == "").Said(app.device), 2)
				return 2
			}
		}
	}
	var flowEnv map[string]string
	if parsed.Verb == "test flow" {
		flowEnv, err = callerio.FlowEnv(ctx, parsed.Args, home, app.stdin)
		if err != nil {
			return app.refuse(verb, parsed.JSON, render.ClientUsage, err.Error(), nextstep.Help("test flow"), 2)
		}
	}
	var launchSecrets map[string]string
	if verb == "up" {
		launchSecrets, err = callerio.LaunchSecrets(ctx, parsed.Args, home, app.stdin)
		if err != nil {
			return app.refuse(verb, parsed.JSON, render.ClientUsage, err.Error(), nextstep.Help("up"), 2)
		}
	}
	deviceKey, err := callerio.DeviceKey(ctx, verb, parsed.Args, home, app.getenv, app.stderr)
	if err != nil {
		return app.refuse(verb, parsed.JSON, render.ClientUsage, err.Error(), nextstep.Help("up"), 2)
	}
	var transfer *callerio.Transfer
	if app.remote != nil {
		transfer, err = callerio.PrepareRemote(ctx, grammar, parsed.Args, home)
	} else {
		transfer, err = callerio.Prepare(callerio.WithStdin(ctx, app.stdin), grammar, parsed.Args, home, false)
	}
	if err != nil {
		return app.refuse(verb, parsed.JSON, render.ClientUsage, err.Error(), nextstep.Help(verb), 2)
	}
	defer transfer.Close()
	args, err := schema.EncodeArgs(parsed.Verb, parsed.Args)
	if err != nil {
		return writeFailure(app.stderr, err)
	}
	mode := wire.OutputHuman
	if parsed.JSON {
		mode = wire.OutputJSON
	}
	callCwd := cwd
	if app.remote != nil {
		callCwd = "/" // a laptop path means nothing on the box: every path argument is a slot
	}
	call := &wire.Call{
		V: wire.Version, ID: wire.CallID(rand.Text()), Verb: wire.VerbName(verb), Args: args,
		Device: device, Solo: target.solo, Reply: wire.ReplyText, Output: mode, TTY: tty, Cwd: callCwd,
		Env: callerio.KeptEnv(ctx, catalog.EnvKeep), FlowEnv: flowEnv, LaunchSecrets: launchSecrets, Origin: origin, RunOwnerOnly: callerio.RequireRunCustody(app.lookupEnv),
		Pinned: callerio.PinnedAuthority(app.lookupEnv), FDs: transfer.Specs,
		Session: app.shell.SessionID(app.getenv(session.Env)), DeviceKey: deviceKey,
	}
	interrupts := make(chan os.Signal, 2)
	signal.Notify(interrupts, os.Interrupt)
	defer signal.Stop(interrupts)
	streams := local.Streams{Stdout: app.stdout, Stderr: app.stderr}
	if shot != nil {
		call.Output = wire.OutputJSON
		streams.Stdout = &shot.output
	}
	var carried *bytes.Buffer // `net status` through a context: the box's reply, with what this machine carries added to it
	if app.remote != nil && parsed.Verb == "net status" && shot == nil {
		carried = new(bytes.Buffer)
		streams.Stdout = carried
	}
	var named *bytes.Buffer // `logs --js`: the box's reply, with the project's own lines and Metro's
	if verb == "logs" && rn.OfScript(parsed.Args) && parsed.JSON && !dispatchOnly {
		named = new(bytes.Buffer)
		streams.Stdout = named
	}
	if callerio.StreamsInput(catalog, verb, args) {
		streams.Stdin = app.stdin
	}
	receipt := callerio.Receipt{Transfer: transfer}
	if verb == "record" {
		streams.Event = receipt.Event
	}
	var publication error
	written := false
	publish := func(ctx context.Context, frame wire.Artifact, file *os.File) error {
		publication = transfer.Artifact(ctx, frame, file)
		written = publication == nil
		if shot != nil && publication == nil {
			shot.published = true
		}
		return publication
	}
	var reply wire.Exit
	if app.remote != nil {
		reply, err = app.remote.Call(ctx, call, transfer, streams, interrupts, publish)
	} else {
		reply, err = app.client.Call(ctx, call, transfer.Files, streams, interrupts, publish)
	}
	kept := app.settleTake(ctx, &receipt, call, written, interrupts) // the call that returns a recording that did not arrive, none for every other call
	if errors.Is(err, local.ErrInterrupted) {
		if !kept.IsZero() {
			_, _ = fmt.Fprintln(app.stderr, "frostline: the box has the recording\n"+strings.Join(kept.Said(app.device).Lines(), "\n"))
		}
		return 130
	}
	var lost *https.OutputError
	if publication != nil {
		// A parked output comes after the exit frame: a failing call keeps its code, a successful one is refused (an inline
		// artifact is refused before the exit frame).
		code := 125
		if errors.As(err, &lost) && lost.Exit.Code != 0 {
			code = lost.Exit.Code
		}
		next := kept
		if next.IsZero() {
			next = nextstep.Words("check the output path")
		}
		return app.refuse(verb, parsed.JSON, render.ClientPublication, publication.Error(), next, code)
	}
	if errors.As(err, &lost) {
		// Only the parked output is missing: a failing call keeps its code, a successful one is refused.
		code := lost.Exit.Code
		if code == 0 {
			code = 125
		}
		next := kept
		if next.IsZero() {
			next = nextstep.Words("run the command again")
		}
		return app.refuse(verb, parsed.JSON, render.ClientPublication, err.Error(), next, code)
	}
	if err != nil && !kept.IsZero() {
		return app.refuse(verb, parsed.JSON, render.ClientUnreachable, cmp.Or(remote.Explain(verb, err).Message, err.Error()), kept, 1)
	}
	if err != nil {
		if app.remote != nil {
			var stale *https.UpdateRequired
			if errors.As(err, &stale) && streams.Stdin == nil {
				if code, updated := app.autoUpdate(ctx, app.remoteContext, stale, app.rawArgv); updated {
					return code
				}
			}
			return app.remoteFailure(verb, parsed.JSON, err)
		}
		if ended := local.Refusal(verb, err); ended != nil && ended.Write(app.stdout, app.stderr, parsed.JSON) == nil {
			return ended.Exit
		}
		return writeFailure(app.stderr, err)
	}
	if named != nil {
		_, _ = app.stdout.Write(app.nameLines(ctx, named.Bytes(), device, parsed.Args))
	}
	if carried != nil {
		return app.writeNetStatus(carried.Bytes(), reply.Code, parsed.JSON, app.remoteContext, device)
	}
	if shot != nil {
		if reply.Code == 0 && !shot.published {
			return app.refuse(verb, parsed.JSON, render.ClientPublication, "the service returned no screenshot artifact", nextstep.Frostline("status"), 125)
		}
		shot.write(app, reply.Code, parsed.JSON)
	}
	if verb == "up" && reply.Code == 0 && app.remote == nil && !dispatchOnly {
		newer.Say(app.stderr, local.StateDir(), configuredKit())
	}
	return reply.Code
}

// answered ends a command the front answered itself, from what its package returned.
func (app *frontend) answered(verb string, jsonMode bool, err error) int {
	var refused *frontdocs.Refusal
	if errors.As(err, &refused) {
		return app.refuse(verb, jsonMode, refused.Kind, refused.Message, refused.Next, 2)
	}
	if err != nil {
		return writeFailure(app.stderr, err)
	}
	return 0
}

func failure(err error) int { return writeFailure(os.Stderr, err) }

func writeFailure(stderr io.Writer, err error) int {
	_, _ = fmt.Fprintln(stderr, "frostline:", err)
	return 1
}

func terminal(file *os.File) (bool, int) {
	var size [4]uint16
	_, _, errno := syscall.Syscall(syscall.SYS_IOCTL, file.Fd(), syscall.TIOCGWINSZ, uintptr(unsafe.Pointer(&size[0]))) // #nosec G103 -- TIOCGWINSZ writes four uint16 fields.
	return errno == 0, min(1000, int(size[1]))
}

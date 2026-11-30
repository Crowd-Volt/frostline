// Command frostline is the caller-side front for the box service.
package main

import (
	"context"
	"crypto/rand"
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
	"unsafe"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/cli/argparse"
	"frostline/cli/callerio"
	"frostline/cli/codemode"
	"frostline/cli/compare"
	"frostline/cli/frontdocs"
	"frostline/cli/local"
	"frostline/cli/refusal"
	"frostline/cli/remote"
	"frostline/cli/rn"
	"frostline/cli/serve"
	"frostline/cli/session"
	"frostline/render"
	"frostline/schema"
)

const coreSocket = "/run/frostline/core.sock"

type frontend struct {
	stdin          io.Reader
	stdout         io.Writer
	stderr         io.Writer
	remote         remoteCaller
	lookupEnv      func(string) (string, bool)
	shipped        func(kit, name string) bool
	isService      func() bool
	uid            func() int
	isTeam         func() bool
	getenv         func(string) string
	exec           func(string, []string, []string) int
	legacy         func(string, []string) int
	extension      func(*extensionCall) (int, bool)
	confDir        func() (string, error)
	dial           func(remote.Resolved) (remoteCaller, error)
	selfBuild      func() (https.Build, error)
	account        func(uid int) (string, error) // the account name of a uid (tests)
	serveRun       func(context.Context, *serve.Options) error
	teamExec       func(context.Context, []string) ([]byte, error) // runs the team helper (tests)
	remoteContext  *remote.Resolved                                // the context a remote call runs in
	updateSmoke    remote.Smoke                                    // nil: start the downloaded build once (tests replace it)
	home           func() (string, error)
	compareInvoke  compare.Invoker
	client         local.Client
	executable     string
	updater        string
	servePortsFile string   // the member-to-port map (tests name another)
	listenFile     string   // the admin's serve-listen address (tests name another)
	rawArgv        []string // the argv the call was asked with; a self-update re-runs it
	tty            wire.TTY
	portsOwner     uint32 // who must own the member-to-port map: root (tests name another)
}

func main() {
	stdoutTTY, width := terminal(os.Stdout)
	stderrTTY, _ := terminal(os.Stderr)
	app := frontend{stdin: os.Stdin, stdout: os.Stdout, stderr: os.Stderr, getenv: os.Getenv, lookupEnv: os.LookupEnv, isTeam: teamMember, isService: serviceUser, uid: os.Getuid, updater: "/usr/local/lib/frostline/frostline_update.py", exec: execute, legacy: executeLegacyCaller,
		client: local.Client{Socket: coreSocket}, tty: wire.TTY{Stdout: stdoutTTY, Stderr: stderrTTY, Cols: width}}
	os.Exit(app.run(context.Background(), os.Args[1:]))
}

func (app *frontend) run(ctx context.Context, argv []string) int {
	_ = callerio.SettleWorkingDirectory()
	if len(argv) == 2 && argv[0] == session.KeeperCommand {
		return runKeeper(ctx, app.getenv, app.stdout, app.self(), argv[1])
	}
	if len(argv) == 1 && argv[0] == brokerCommand {
		return app.forwardBroker(ctx)
	}
	if len(argv) == 1 && argv[0] == mcpBrokerCommand {
		return app.mcpBroker(ctx)
	}
	if len(argv) == 2 && argv[0] == forwardDaemonCommand {
		return app.forwardDaemon(ctx, argv[1])
	}
	if len(argv) == 2 && argv[0] == codemode.SearchCommand {
		return app.answered("search", false, codemode.AnswerSearch(app.stdout, configuredKit(), argv[1]))
	}
	dispatchOnly := len(argv) >= 2 && argv[0] == "_dispatch" && argv[1] == "--"
	if dispatchOnly {
		argv = argv[2:]
	}
	raw := argv
	argv, solo := takeSolo(argv)
	argv, contextName, contextOK := takeContext(argv)
	_, explicitDevice := takeDevice(argv, "")
	argv, device := takeDevice(argv, app.getenv("FROSTLINE_DEVICE"))
	if solo {
		// --solo names the box's single session: a device given with it is a contradiction, the environment's is ignored.
		if explicitDevice != "" {
			_, _ = fmt.Fprintln(app.stderr, "frostline: --solo names the box's single session; drop --device")
			return 2
		}
		device = ""
	}
	tty := app.tty
	columns, _ := strconv.Atoi(app.getenv("COLUMNS"))
	if columns > 0 && columns <= 1000 {
		tty.Cols = columns
	}
	opts := argparse.Options{Columns: tty.Cols, JSON: jsonOutput(tty.Stdout, app.getenv("FROSTLINE_OUTPUT"))}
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
	if route, served := soloServedByFront(tokens); solo && served {
		// These routes run in the front and have no single-session meaning: refuse rather than drop --solo.
		return writeCommandError(app.stdout, app.stderr, command, jsonMode, render.ClientUsage,
			"--solo is not supported for "+route, "frostline help "+command, 2)
	}
	if device == "" && session != "" && command != "mcp" && !solo {
		device = sessionDevice(session)
	}
	if !contextOK {
		return writeCommandError(app.stdout, app.stderr, command, jsonMode, render.ClientUsage, "--context needs a context name", "frostline context ls", 2)
	}
	switch {
	case dispatchOnly && contextName != "":
		// _dispatch is the legacy handoff: it always runs on this machine, so a context cannot be honoured. Refuse, never drop it.
		return writeCommandError(app.stdout, app.stderr, command, jsonMode, render.ClientUsage, "_dispatch runs on this machine; --context is not accepted", "", 2)
	case !dispatchOnly && !app.contextsAllowed() && (contextName != "" || app.getenv("FROSTLINE_CONTEXT") != ""):
		return writeCommandError(app.stdout, app.stderr, command, jsonMode, render.ClientPermission, contextsRefused, "run frostline from your own account", 2)
	}
	kit := configuredKit()
	if !dispatchOnly {
		if slices.Equal(tokens, []string{"help", "team"}) {
			return app.answered("help", jsonMode, frontdocs.HelpTeam(app.stdout, jsonMode))
		}
		// version and help describe this machine and the box together when a context is chosen; a laptop has no kit to read.
		if code, handled := app.routeContextInfo(ctx, tokens, contextName, jsonMode, opts); handled {
			return code
		}
	}
	if command == "version" || command == "--version" {
		if problem := deviceProblem(device, command); problem != "" {
			return writeCommandError(app.stdout, app.stderr, command, jsonMode, render.ClientUsage, problem, "frostline help "+command, 2)
		}
		if err := render.Version(ctx, app.stdout, installedKit(kit), jsonMode); err != nil {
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
	if command == "" || command == "-h" || command == "--help" || command == "--help-all" {
		return app.legacy(kit, raw)
	}
	if !dispatchOnly && asksForRNHelp(tokens) {
		if _, werr := fmt.Fprintln(app.stdout, rn.Usage); werr != nil {
			return writeFailure(app.stderr, werr)
		}
		return 0
	}
	if len(argv) > 0 && argv[0] == "_dispatch" {
		return writeFailure(app.stderr, errInternalUsage)
	}
	if kind, text, next := refusal.Command(tokens); text != "" && !dispatchOnly {
		return writeCommandError(app.stdout, app.stderr, command, jsonMode, kind, text, next, 2)
	}
	if len(tokens) > 0 && command == "up" && exposesAppURL(tokens[1:]) {
		return writeCommandError(app.stdout, app.stderr, command, jsonMode, render.ClientUsage, "pass URLs with userinfo, a query or a fragment via --secrets and --secret-arg", "frostline help up", 2)
	}
	if key, _, _ := strings.Cut(command, "="); key == "--dev-overlay" {
		return writeCommandError(app.stdout, app.stderr, "up", jsonMode, render.ClientPermission, "--dev-overlay requires the developer UID without sudo", "", 2)
	}
	if hiddenMemberCommand(command) && app.isTeam() {
		return writeCommandError(app.stdout, app.stderr, command, jsonMode, render.ClientPermission, "this command is internal", "frostline help", 2)
	}
	origin := callOrigin(app.lookupEnv)
	if !dispatchOnly {
		if code, handled := app.routeCompare(ctx, tokens, jsonMode, contextName, string(device)); handled {
			return code
		}
	}
	if len(tokens) > 2 && tokens[0] == "_enroll" && tokens[1] == "mint" && restrictedOrigin(app.lookupEnv) {
		return writeCommandError(app.stdout, app.stderr, "_enroll", jsonMode, render.ClientPermission, "invites require a direct shell as your Unix account", "ask an administrator at a direct shell", 2)
	}
	if forwardMutation(tokens) && restrictedOrigin(app.lookupEnv) {
		return writeCommandError(app.stdout, app.stderr, "forward", jsonMode, render.ClientPermission, "forward changes require a direct shell as your Unix account", "frostline forward ls", 2)
	}
	catalog, err := schema.Commands()
	if err != nil {
		return writeFailure(app.stderr, err)
	}
	if !dispatchOnly {
		caller, rc, rerr := app.resolveRemote(contextName)
		if rerr != nil {
			return app.remoteFailure(command, jsonMode, rerr)
		}
		if caller != nil {
			if refusal := remoteRefusal(command); refusal != "" {
				return writeCommandError(app.stdout, app.stderr, command, jsonMode, render.ClientUsage, refusal, sshNext(&rc, tokens), 2)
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
			if command == "forward" {
				if code, handled := app.forwardThroughContext(ctx, tokens, &rc, device, jsonMode); handled {
					return code
				}
			}
			if command == "mcp" {
				return app.contextMCP(ctx, tokens, &rc, device, explicitDevice, jsonMode)
			}
			if command == "skill" && len(tokens) > 0 {
				here := frontdocs.Machine{Out: app.stdout, Home: app.getenv("HOME"), Context: rc.Name, JSON: jsonMode}
				return app.answered("skill", jsonMode, here.Skill(tokens[1:]))
			}
		}
	}
	if !dispatchOnly && app.remote == nil && command == "rn" {
		_, words, extDevice, extJSON := extensionCommand(raw)
		if extDevice == "" {
			extDevice = device
		}
		if extDevice == "" {
			extDevice = wire.DeviceID(app.getenv("FROSTLINE_DEVICE"))
		}
		return app.rnCommand(ctx, words, nil, extDevice, jsonMode || extJSON)
	}
	if !dispatchOnly && app.remote == nil {
		name, extensionArgs, extensionDevice, extensionJSON := extensionCommand(raw)
		if len(extensionArgs) > 0 && name != "" && !builtIn(&catalog, name) && !reservedExtension(name) && restrictedOrigin(app.lookupEnv) && app.shipsExtension(kit, name) {
			// A gated origin (MCP, a member gate) never runs an extension; say so instead of "no verb".
			return writeCommandError(app.stdout, app.stderr, name, jsonMode, render.ClientPermission, "frostline "+name+" is an extension and runs from a direct shell as your Unix account", "frostline help", 2)
		}
		if len(extensionArgs) > 0 && name != "" && !builtIn(&catalog, name) && !reservedExtension(name) && !restrictedOrigin(app.lookupEnv) {
			if extensionDevice == "" {
				extensionDevice = wire.DeviceID(app.getenv("FROSTLINE_DEVICE"))
			}
			// The front runs public extensions for every allowed caller. A team member gets only the kit's shipped ones,
			// under the member contract (frostline_ext.exec_extension restricted): fixed PATH and the installed wrapper.
			call := extensionCall{kit: kit, argv: extensionArgs, device: extensionDevice, json: opts.JSON || extensionJSON, member: app.isTeam()}
			if code, handled := app.runExtension(&call); handled {
				return code
			}
			if call.member {
				return app.legacy(kit, raw)
			}
		}
	}
	if problem := deviceProblem(device, command); problem != "" {
		return writeCommandError(app.stdout, app.stderr, command, jsonMode, render.ClientUsage, problem, "frostline help "+command, 2)
	}
	if dispatchOnly && len(tokens) >= 2 && tokens[0] == "forward" && tokens[1] == "agent" {
		code, _ := app.routeForward(kit, tokens, device)
		return code
	}
	if !dispatchOnly && app.remote == nil {
		if code, handled := app.routeCaller(ctx, kit, raw, argv, device, opts.JSON); handled {
			return code
		}
	}
	if !dispatchOnly && app.remote == nil {
		if code, handled := app.routeMCP(ctx, tokens, device, kit); handled {
			return code
		}
	}
	if status, known := schema.CoreRoute(command); app.remote == nil && (status != schema.RoutePublic || callerio.ShardedFlow(tokens)) && (known || builtIn(&catalog, command)) {
		return app.legacy(kit, raw)
	}
	parsed, err := argparse.Parse(&catalog, argv, opts)
	if err != nil {
		var usage *argparse.UsageError
		if errors.As(err, &usage) {
			if parsed.JSON {
				if command == "screenshot" && !dispatchOnly && !slices.Contains(tokens, "-") {
					// The public screenshot workflow reports a caller-side result envelope.
					writeScreenshotError(app, "usage", usage.Message, "frostline status", 2)
				} else {
					_, _ = fmt.Fprint(app.stdout, usage.JSON())
				}
			} else {
				_, _ = fmt.Fprint(app.stderr, usage.Human(tty.Stderr && app.getenv("NO_COLOR") == "", true))
			}
			return usage.ExitCode()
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
	verb, _, _ := strings.Cut(parsed.Verb, " ")
	grammar := catalog.Parser(parsed.Verb)
	home, _ := os.UserHomeDir()
	var shot *screenshotReply
	if verb == "screenshot" && !dispatchOnly {
		shot = screenshotResult(parsed.Args, cwd, home)
		if shot != nil {
			if kind, message := screenshotDestination(shot.path); kind != "" {
				writeScreenshotFailure(app, parsed.JSON, kind, message, screenshotDestinationNext, 2)
				return 2
			}
		}
	}
	var flowEnv map[string]string
	if verb == "flow" {
		flowEnv, err = callerio.FlowEnv(ctx, parsed.Args, home, app.stdin)
		if err != nil {
			return writeCommandError(app.stdout, app.stderr, verb, parsed.JSON, render.ClientUsage, err.Error(), "frostline help flow", 2)
		}
	}
	var launchSecrets map[string]string
	if verb == "up" {
		launchSecrets, err = callerio.LaunchSecrets(ctx, parsed.Args, home, app.stdin)
		if err != nil {
			return writeCommandError(app.stdout, app.stderr, verb, parsed.JSON, render.ClientUsage, err.Error(), "frostline help up", 2)
		}
	}
	var transfer *callerio.Transfer
	if app.remote != nil {
		transfer, err = callerio.PrepareRemote(ctx, grammar, parsed.Args, home)
	} else {
		transfer, err = callerio.Prepare(callerio.WithStdin(ctx, app.stdin), grammar, parsed.Args, home, app.isTeam())
	}
	if err != nil {
		return writeCommandError(app.stdout, app.stderr, verb, parsed.JSON, render.ClientUsage, err.Error(), "frostline help "+verb, 2)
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
		Env: callerio.KeptEnvironment(catalog.EnvKeep), FlowEnv: flowEnv, LaunchSecrets: launchSecrets, Origin: origin, RunOwnerOnly: callerio.RequireRunCustody(app.lookupEnv), FDs: transfer.Specs, ActingFor: callerio.ActingFor(app.remote == nil && app.isService != nil && app.isService(), app.getenv),
	}
	interrupts := make(chan os.Signal, 2)
	signal.Notify(interrupts, os.Interrupt)
	defer signal.Stop(interrupts)
	streams := local.Streams{Stdout: app.stdout, Stderr: app.stderr}
	if shot != nil {
		call.Output = wire.OutputJSON
		streams.Stdout = &shot.output
	}
	if callerio.StreamsInput(catalog, verb, args) {
		streams.Stdin = app.stdin
	}
	var publication error
	publish := func(ctx context.Context, frame wire.Artifact, file *os.File) error {
		publication = transfer.Artifact(ctx, frame, file)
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
	if errors.Is(err, local.ErrInterrupted) {
		return 130
	}
	var lost *https.OutputError
	if publication != nil {
		// A parked output is fetched after the call's exit frame: the call ran, so a failing call keeps its own code and only
		// a successful one is refused. An inline artifact is refused before the exit frame, so there is no code to keep.
		code := 125
		if errors.As(err, &lost) && lost.Exit.Code != 0 {
			code = lost.Exit.Code
		}
		return writeCommandError(app.stdout, app.stderr, verb, parsed.JSON, render.ClientPublication, publication.Error(), "check the output path", code)
	}
	if errors.As(err, &lost) {
		// The call ran and exited; only its parked output is missing. A failing call keeps its own code; a call that
		// succeeded is refused like any other output that could not be published.
		code := lost.Exit.Code
		if code == 0 {
			code = 125
		}
		return writeCommandError(app.stdout, app.stderr, verb, parsed.JSON, render.ClientPublication, err.Error(), "run the command again", code)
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
		return writeFailure(app.stderr, err)
	}
	if shot != nil {
		if reply.Code == 0 && !shot.published {
			return writeCommandError(app.stdout, app.stderr, verb, parsed.JSON, render.ClientPublication, "the service returned no screenshot artifact", "frostline status", 125)
		}
		shot.write(app, reply.Code, parsed.JSON)
	}
	return reply.Code
}

// answered ends a command the front answered itself, from what its package returned.
func (app *frontend) answered(verb string, jsonMode bool, err error) int {
	var refused *frontdocs.Refusal
	if errors.As(err, &refused) {
		return writeCommandError(app.stdout, app.stderr, verb, jsonMode, refused.Kind, refused.Message, refused.Next, 2)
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

func jsonOutput(stdoutTTY bool, mode string) bool {
	switch strings.ToLower(mode) {
	case "json":
		return true
	case "human", "plain":
		return false
	default:
		return !stdoutTTY
	}
}

// takeSolo removes the global --solo, stopping at "--" or "exec". (frostline_core._take_solo also looks past exec's own
// value options up to its PROGRAM; exec is removed from the Go front, so stopping at it only fails closed.)
func takeSolo(argv []string) ([]string, bool) {
	for i, token := range argv {
		if token == "--" || token == "exec" {
			return argv, false
		}
		if token == "--solo" {
			return append(append([]string{}, argv[:i]...), argv[i+1:]...), true
		}
	}
	return argv, false
}

// soloServedByFront names the route when the front answers it itself, which cannot carry --solo to the core or Python.
func soloServedByFront(tokens []string) (string, bool) {
	if len(tokens) == 0 {
		return "", false
	}
	switch tokens[0] {
	case "mcp", "serve", "team", "compare", "version", "--version":
		return tokens[0], true
	case "forward":
		if len(tokens) > 1 && tokens[1] == "agent" {
			return "forward agent", true
		}
	}
	return "", false
}

func takeDevice(argv []string, environmentDevice string) ([]string, wire.DeviceID) {
	result := make([]string, 0, len(argv))
	var explicit string
	found := false
	for i := 0; i < len(argv); i++ {
		token := argv[i]
		if token == "--" || token == "exec" {
			result = append(result, argv[i:]...)
			break
		}
		switch {
		case !found && token == "--device" && i+1 < len(argv):
			i++
			explicit, found = argv[i], true
		case !found && strings.HasPrefix(token, "--device="):
			explicit, found = strings.TrimPrefix(token, "--device="), true
		default:
			result = append(result, token)
		}
	}
	if explicit == "" {
		explicit = environmentDevice
	}
	return result, wire.DeviceID(explicit)
}

func reservedExtension(name string) bool {
	switch name {
	case "context", "control", "dev", "exec", "flb", "job", "project", "push", "recipe", "restart-app", "rn", "svc":
		return true
	default:
		return false
	}
}

func builtIn(catalog *schema.Catalog, name string) bool {
	if catalog.Parser(name) != nil || slices.Contains(catalog.Root.ExtraVerbs, name) || name == "serve" || name == "token" || name == "team" || name == "compare" {
		return true
	}
	for _, verb := range catalog.Verbs {
		if slices.Contains(verb.Aliases, name) {
			return true
		}
	}
	return false
}

type installedKit string

func (kit installedKit) ReadKitFile(ctx context.Context, path string) ([]byte, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	return os.ReadFile(filepath.Join(string(kit), path)) // #nosec G304 -- fixed installed metadata file names.
}

func hiddenMemberCommand(command string) bool {
	switch command {
	case "_read-run", "_shot", "_evidence":
		return true
	default:
		return false
	}
}

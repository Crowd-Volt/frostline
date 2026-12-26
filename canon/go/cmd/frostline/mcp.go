package main

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/api/mcp"
	"frostline/api/wire"
	"frostline/cli/callerio"
	"frostline/cli/coderun"
	"frostline/cli/frontdocs"
	"frostline/cli/mcpinstall"
	"frostline/cli/remote"
	"frostline/cli/rn"
	"frostline/cli/selfcall"
	"frostline/codemode"
	"frostline/session"
)

const (
	mcpInvokeTimeout  = 1800 * time.Second
	mcpOneShotTimeout = 4*time.Hour + time.Minute
)

// routeMCP serves `frostline mcp` and its subcommands in the front.
func (app *frontend) routeMCP(ctx context.Context, tokens []string, device wire.DeviceID, kit string, jsonMode bool) (int, bool) {
	if len(tokens) == 0 || tokens[0] != "mcp" {
		return 0, false
	}
	words := tokens[1:]
	switch {
	case len(words) > 0 && words[0] == "install":
		return app.answered("mcp install", jsonMode, mcpinstall.OnBox(app.stdout, app.getenv, app.uid, app.self(), jsonMode).Install(words[1:])), true
	case len(words) > 0 && words[0] == "--connect":
		_, _ = fmt.Fprintln(app.stdout, mcpinstall.ConnectLine(app.getenv))
		return 0, true
	case len(words) > 0 && words[0] == "call":
		return app.mcpCall(ctx, words[1:], device, nil), true
	case len(words) > 0 && words[0] == "skill":
		return app.mcpSkill(words[1:], "", jsonMode), true
	}
	options, problem := mcpinstall.ParseServe(words)
	if problem != "" {
		_, _ = fmt.Fprintf(app.stderr, "usage: frostline mcp [-h] [--device DEVICE] [--client-files]\nfrostline mcp: error: %s\n", problem)
		return 2, true
	}
	mcpinstall.RefreshAtStart(app.getenv, app.uid, app.stderr)
	surface, err := codemode.Load(codemode.KitCapabilities(kit))
	if err != nil {
		return writeFailure(app.stderr, err), true
	}
	return app.serveMCP(ctx, surface, &options, device, kit), true
}

// contextMCP is `frostline mcp` through a context: `install` writes this machine's agent configs; the rest pipes to the box.
func (app *frontend) contextMCP(ctx context.Context, tokens []string, rc *remote.Resolved, device, named wire.DeviceID, jsonMode bool) int {
	if len(tokens) >= 2 && tokens[1] == "call" {
		return app.mcpCall(ctx, tokens[2:], device, rc)
	}
	if len(tokens) >= 2 && tokens[1] == "skill" {
		return app.mcpSkill(tokens[2:], rc.Name, jsonMode)
	}
	if len(tokens) < 2 || tokens[1] != "install" {
		mcpinstall.RefreshAtStart(app.getenv, app.uid, app.stderr)
		return app.remoteMCP(ctx, tokens, device, jsonMode)
	}
	dir, err := app.configDir()
	if err == nil {
		dir, err = filepath.Abs(dir)
	}
	if err != nil {
		return app.remoteFailure("mcp install", jsonMode, err)
	}
	here := mcpinstall.Machine{Out: app.stdout, Getenv: app.getenv, Executable: app.self(), Context: rc.Name, ContextDir: dir, Device: string(named), JSON: jsonMode}
	return app.answered("mcp install", jsonMode, here.Install(tokens[2:]))
}

// mcpSkill is `frostline mcp skill`: this front's agent skill, printed, installed or refreshed here.
func (app *frontend) mcpSkill(args []string, contextName string, jsonMode bool) int {
	here := frontdocs.Machine{Out: app.stdout, Home: app.getenv("HOME"), Context: contextName, JSON: jsonMode,
		Refresh: mcpinstall.Refresher(app.getenv)}
	return app.answered("mcp skill", jsonMode, here.Skill(args))
}

// inner is the front for one inner call of a Code Mode run in this process: this front's routing with the call's environment; a
// verb it hands to the kit's client runs as a child, not exec'd, since this process is the run's.
func (app *frontend) inner(ctx context.Context, argv, environ []string, stdin []byte, stdout io.Writer) int {
	call, lookup := *app, coderun.LookupIn(environ)
	call.stdin, call.stdout, call.stderr, call.lookupEnv, call.tty, call.exec = bytes.NewReader(stdin), stdout, io.Discard, lookup, wire.TTY{}, coderun.NoExec
	call.getenv = func(key string) string { value, _ := lookup(key); return value }
	call.legacy = coderun.Legacy(ctx, environ, stdin, stdout)
	return call.run(callerio.WithEnviron(ctx, environ), argv)
}

// codeRun is `frostline run` (cli/coderun).
func (app *frontend) codeRun(ctx context.Context, kit string, words []string, device wire.DeviceID, jsonMode bool) int {
	runner := coderun.NewRunner(kit, app.self(), app.inner, app.shell.Environ(os.Environ()), app.euid(), false)
	runner.Console, runner.Printed, runner.Places = rn.AppLog(app.rnHome)
	runner.Projects = app.projects(coderun.Projects{Environ: app.shell.Environ(os.Environ()), Own: true})
	return runner.Shell(ctx, &coderun.Call{Stdin: app.stdin, Stdout: app.stdout, Stderr: app.stderr, Words: words, JSON: jsonMode}, string(device))
}

// serveMCP is mcp_staged: one connection is one agent session with its own device.
func (app *frontend) serveMCP(ctx context.Context, surface *codemode.Surface, options *mcpinstall.Serve, device wire.DeviceID, kit string) int {
	var report func(session.ToolReport)
	if app.getenv(session.PipeEnv) != "" {
		var closeReport func()
		report, closeReport = session.PipeReport(app.getenv(session.PipeAuditEnv))
		defer closeReport() // before anything is started: the descriptor must reach no child
	}
	store, err := session.Open(app.getenv)
	if err != nil {
		_, _ = fmt.Fprintf(app.stderr, "frostline mcp: %s\n", err)
		return 2
	}
	explicit := string(device)
	if explicit == "" {
		explicit = app.getenv("FROSTLINE_DEVICE")
	}
	start := session.StartOptions{Kind: session.KindMCP, Keep: options.Keep, PID: os.Getpid(), Named: explicit}
	if options.GraceGiven && options.Grace != "" {
		seconds, convErr := strconv.Atoi(strings.TrimSpace(options.Grace))
		if convErr != nil {
			_, _ = fmt.Fprintf(app.stderr, "frostline mcp: invalid literal for int() with base 10: %s\n", pythonRepr(options.Grace))
			return 2
		}
		start.Grace = &seconds
	}
	id := options.SessionID
	if id == "" {
		id = app.getenv(session.Env)
	}
	var record *session.Record
	if id != "" {
		record, err = store.Start(session.ID(id), start)
	} else {
		record, err = store.StartAnonymous(start)
	}
	if err != nil {
		_, _ = fmt.Fprintf(app.stderr, "frostline mcp: %s\n", err)
		return 2
	}
	connection := &session.Connection{Store: store, Record: record, Client: app.self(), Start: start, Stderr: app.stderr}
	connection.Open(ctx)
	currentDevice := func() string {
		if explicit != "" {
			return explicit
		}
		if again := store.Read(record.ID); again != nil {
			return again.DeviceName()
		}
		return session.DeviceOf(record.ID)
	}
	own := replaceEnv(os.Environ(), session.Env, string(record.ID))
	own = slices.DeleteFunc(own, func(entry string) bool { return strings.HasPrefix(entry, session.PipeAuditEnv+"=") })
	env := replaceEnv(own, "FROSTLINE_MCP_CHILD", "1")
	runner := coderun.NewRunner(kit, app.self(), app.inner, env, app.euid(), true)
	runner.Console, runner.Printed, runner.Places = rn.AppLog(app.rnHome)
	folders := options.Open(app.getenv)
	runner.Projects = app.projects(coderun.Projects{Environ: own, Folders: folders})
	defer runner.Warm(ctx)() // warm until it returns
	invoker := coderun.Invoker{Runner: runner, Else: selfcall.Invoker{Path: app.self(), Env: env, Timeout: mcpInvokeTimeout}}
	server := &mcp.Server{
		Report: report, Custody: store.ForeignTo(record.ID),
		Surface: surface, Invoker: invoker, Journal: mcp.NewJournal(app.getenv),
		Device: currentDevice, Version: codemode.KitRelease(kit), ClientFiles: options.ClientFiles, Folders: folders,
		Delegated: app.getenv("FROSTLINE_MCP_RUN_AUTH"), BeforeRun: connection.BeforeRun,
		Instructions: mcp.Instructions + "\n" + session.DeviceNote(record.ID, currentDevice()),
	}
	// a stop ends the running tool call, whose process group would else outlive this one
	serveErr := connection.Run(ctx, os.Getpid(), func(ctx context.Context) error { return server.Serve(ctx, app.stdin, app.stdout) })
	if serveErr != nil {
		return writeFailure(app.stderr, serveErr)
	}
	return 0
}

// mcpCall is one tools/call over an agent client's stdio route. Through a context (via) it asks this front's `mcp` in
// that context, so the call runs on the box's server as the context's token.
func (app *frontend) mcpCall(ctx context.Context, args []string, device wire.DeviceID, via *remote.Resolved) int {
	fail := func(kind, message string, code int) int {
		record := codemode.NewObject()
		record.SetBool("ok", false)
		record.SetString("error", kind)
		record.SetString("message", message)
		_, _ = fmt.Fprintln(app.stdout, record.JSON(codemode.JSONStyle{Compact: true}))
		return code
	}
	if (len(args) != 1 && len(args) != 2) || strings.HasPrefix(args[0], "-") {
		return fail("usage", "frostline mcp call TOOL ['{...}']", 2)
	}
	arguments := codemode.NewObject()
	if len(args) == 2 {
		parsed, err := codemode.ParseRecord([]byte(args[1]))
		if err != nil || !parsed.IsObject() {
			return fail("usage", "tool arguments must be a JSON object", 2)
		}
		arguments = parsed
	}
	request := codemode.NewObject()
	request.SetString("jsonrpc", "2.0")
	request.SetInt("id", 1)
	request.SetString("method", "tools/call")
	params := codemode.NewObject()
	params.SetString("name", args[0])
	params.SetRecord("arguments", arguments)
	request.SetRecord("params", params)
	ctx, cancel := context.WithTimeout(ctx, mcpOneShotTimeout)
	defer cancel()
	serverArgv, serverEnv := []string{"mcp"}, os.Environ()
	if via == nil {
		if device != "" {
			serverEnv = replaceEnv(serverEnv, "FROSTLINE_DEVICE", string(device))
		}
	} else {
		dir, dirErr := app.configDir()
		if dirErr != nil {
			return fail("mcp", "could not find this context's configuration: "+dirErr.Error(), 1)
		}
		serverArgv = []string{"--context", via.Name}
		if device != "" {
			serverArgv = append(serverArgv, "--device", string(device))
		}
		serverArgv = append(serverArgv, "mcp")
		serverEnv = append(slices.DeleteFunc(serverEnv, func(entry string) bool { return strings.HasPrefix(entry, "FROSTLINE_") }), "FROSTLINE_CONFIG="+dir)
	}
	command := exec.CommandContext(ctx, app.self(), serverArgv...) // #nosec G204 -- the front starts its own MCP server
	selfcall.Bound(command)
	command.Stderr = selfcall.Stream(app.stderr)
	command.Env = serverEnv
	command.Stdin = strings.NewReader(request.JSON(codemode.JSONStyle{Compact: true}) + "\n")
	var stdout bytes.Buffer
	command.Stdout = &stdout
	err := command.Run()
	if ctx.Err() != nil {
		return fail("timeout", "the MCP call did not return", 5)
	}
	var exit *exec.ExitError
	if err != nil && !errors.As(err, &exit) {
		return fail("mcp", "could not start the MCP server", 1)
	}
	for _, line := range strings.Split(stdout.String(), "\n") {
		answer, parseErr := codemode.ParseRecord([]byte(line))
		if parseErr != nil || !answer.IsObject() {
			continue
		}
		if answer.Get("id").JSON(codemode.JSONStyle{}) != "1" {
			continue
		}
		if result := answer.Get("result"); result.IsObject() {
			_, _ = fmt.Fprintln(app.stdout, result.JSON(codemode.JSONStyle{Compact: true}))
			if result.Truthy("isError") {
				return 1
			}
			return 0
		}
		if failure := answer.Get("error"); failure.IsObject() {
			message := "the MCP request failed"
			if failure.Has("message") {
				message = failure.Text("message")
			}
			return fail("mcp", message, 1)
		}
	}
	return fail("mcp", "the MCP server returned no tool result", 1)
}

package main

import (
	"context"
	"crypto/rand"
	"errors"
	"io"
	"os"
	"os/signal"
	"syscall"

	"frostline/api/mcp"
	"frostline/api/wire"
	"frostline/cli/callerio"
	"frostline/cli/local"
	"frostline/cli/machine"
	"frostline/cli/mcpinstall"
	"frostline/codemode"
	"frostline/render"
	"frostline/session"
)

// remoteMCP serves MCP through a context: a pipe over one call to the box's server; this end reads execute's check files.
func (app *frontend) remoteMCP(ctx context.Context, tokens []string, device wire.DeviceID, jsonMode bool) int {
	if len(tokens) == 0 {
		return writeFailure(app.stderr, errInternalUsage)
	}
	words := tokens[1:]
	options, problem := mcpinstall.ParseServe(words)
	if problem != "" {
		return writeCommandError(app.stdout, app.stderr, "mcp", jsonMode, render.ClientUsage,
			"through a context, frostline mcp takes --device, --session, --name, --keep, --grace and --folder ("+problem+")", "frostline mcp --help", 2)
	}
	encoded, problem := options.RemoteArgs(app.getenv(session.Env))
	if problem != "" {
		return writeCommandError(app.stdout, app.stderr, "mcp", jsonMode, render.ClientUsage, problem, "frostline mcp --help", 2)
	}
	surface, err := codemode.Load(nil)
	if err != nil {
		return writeFailure(app.stderr, err)
	}
	if c, ok := app.remote.(interface{ CloseSSH(ctx context.Context) }); ok {
		defer c.CloseSSH(ctx) // a connected box's ssh master (a shell there) ends with the agent's session
	}
	reader, writer := io.Pipe()
	defer func() { _ = reader.Close() }() // ends the pump when the call ends first
	// What the agent starts with the machine tools (on the session's device) ends with the session.
	runner := machine.New(app.executable, app.remoteContext, app.configDir, string(device), options.Open(app.getenv))
	defer func() { runner.End(context.WithoutCancel(ctx)) }()
	output := &mcp.AgentOutput{W: app.stdout, Observe: runner.Observe}
	defer output.Flush()
	go func() {
		_ = writer.CloseWithError(mcp.PumpAgent(ctx, runner.Server(surface), app.stdin, writer, output.Answer))
	}()
	interrupts := make(chan os.Signal, 2)
	signal.Notify(interrupts, os.Interrupt, syscall.SIGTERM, syscall.SIGHUP) // an MCP client ends its server with any of them
	defer signal.Stop(interrupts)
	call := &wire.Call{V: wire.Version, ID: wire.CallID(rand.Text()), Verb: "mcp", Args: encoded, Device: device,
		Reply: wire.ReplyText, Output: wire.OutputJSON, Cwd: "/", Env: map[string]string{}, FDs: []wire.FDSpec{}, Origin: wire.OriginCLI}
	exit, err := app.remote.Call(ctx, call, &callerio.Transfer{}, local.Streams{Stdin: reader, Stdout: output, Stderr: app.stderr}, interrupts, nil)
	if errors.Is(err, local.ErrInterrupted) {
		return 130
	}
	if err != nil {
		return app.remoteFailure("mcp", false, err) // stdout carries MCP messages only: the failure goes to stderr
	}
	return exit.Code
}

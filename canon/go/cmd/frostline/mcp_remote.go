package main

import (
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"

	"frostline/api/mcp"
	"frostline/api/wire"
	"frostline/cli/callerio"
	"frostline/cli/codemode"
	"frostline/cli/frontdocs"
	"frostline/cli/local"
	"frostline/cli/machine"
	"frostline/cli/session"
	"frostline/render"
)

// remoteMCP serves MCP through a context: a pipe over one call to the box's server; this end reads execute's check files.
func (app *frontend) remoteMCP(ctx context.Context, tokens []string, device wire.DeviceID, jsonMode bool) int {
	if len(tokens) == 0 {
		return writeFailure(app.stderr, errInternalUsage)
	}
	words := tokens[1:]
	if helpRequested(words) {
		_, _ = fmt.Fprint(app.stdout, frontdocs.MCPHelp)
		return 0
	}
	options, problem := parseMCP(words)
	if problem == "" && options.listTools {
		problem = "--list-tools reports this machine's kit; run it on the box"
	}
	if problem != "" {
		return writeCommandError(app.stdout, app.stderr, "mcp", jsonMode, render.ClientUsage,
			"through a context, frostline mcp takes --device, --session, --name, --keep and --grace ("+problem+")", "frostline mcp --help", 2)
	}
	args := struct {
		Grace   *int   `json:"grace,omitempty"`
		Session string `json:"session,omitempty"`
		Keep    bool   `json:"keep,omitempty"`
	}{Session: options.sessionID, Keep: options.keep}
	if args.Session == "" {
		args.Session = app.getenv(session.Env)
	}
	if options.graceGiven {
		seconds, err := strconv.Atoi(strings.TrimSpace(options.grace))
		if err != nil {
			return writeCommandError(app.stdout, app.stderr, "mcp", jsonMode, render.ClientUsage, "--grace takes seconds", "frostline mcp --help", 2)
		}
		args.Grace = &seconds
	}
	encoded, err := json.Marshal(args)
	if err != nil {
		return writeFailure(app.stderr, err)
	}
	surface, err := codemode.Load(nil)
	if err != nil {
		return writeFailure(app.stderr, err)
	}
	reader, writer := io.Pipe()
	defer func() { _ = reader.Close() }() // ends the pump when the call ends first
	// The machine tools act on the session's device; what the agent starts with them ends with the session.
	runner := machine.New(app.executable, app.remoteContext, app.configDir, string(device))
	defer func() { runner.End(context.WithoutCancel(ctx)) }()
	output := &mcp.AgentOutput{W: app.stdout, Observe: runner.Observe}
	defer output.Flush()
	go func() {
		_ = writer.CloseWithError(mcp.PumpAgent(ctx, &mcp.Server{Surface: surface, Machine: runner.Call}, app.stdin, writer, output.Answer))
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

package main

import (
	"bufio"
	"bytes"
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
	"sync"

	"frostline/api/mcp"
	"frostline/api/wire"
	"frostline/cli/callerio"
	"frostline/cli/codemode"
	"frostline/cli/local"
	"frostline/cli/session"
	"frostline/render"
)

// remoteMCP is `frostline mcp` through a context: a pipe over one call. The MCP server and its agent session run on the
// box; this end only reads the check files that execute names, which are on this machine.
func (app *frontend) remoteMCP(ctx context.Context, tokens []string, device wire.DeviceID, jsonMode bool) int {
	if len(tokens) == 0 {
		return writeFailure(app.stderr, errInternalUsage)
	}
	words := tokens[1:]
	if helpRequested(words) {
		_, _ = fmt.Fprint(app.stdout, mcpHelp)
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
	output := &agentOutput{w: app.stdout}
	defer output.flush()
	go func() {
		_ = writer.CloseWithError(pumpAgent(&mcp.Server{Surface: surface}, app.stdin, writer, output.answer))
	}()
	interrupts := make(chan os.Signal, 2)
	signal.Notify(interrupts, os.Interrupt)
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

// pumpAgent copies the agent's request lines to the box, rewriting the ones that name a file here.
func pumpAgent(server *mcp.Server, in io.Reader, box io.Writer, answerHere func([]byte) error) error {
	reader := bufio.NewReaderSize(in, 64<<10)
	for {
		line, refused, readErr := mcp.ReadClientRequest(reader)
		if err := answerHere(refused); err != nil {
			return err
		}
		if len(line) > 0 {
			forward, answer, err := server.ClientRequest(line)
			if err != nil {
				return fmt.Errorf("rewrite an MCP request: %w", err)
			}
			if err := answerHere(answer); err != nil {
				return err
			}
			if len(forward) > 0 {
				if _, err := box.Write(forward); err != nil {
					return fmt.Errorf("send an MCP request: %w", err)
				}
			}
		}
		if errors.Is(readErr, io.EOF) {
			return nil
		}
		if readErr != nil {
			return fmt.Errorf("read the MCP client: %w", readErr)
		}
	}
}

// agentOutput is the agent's stdout. The box's answers arrive in pieces and this end answers some requests itself, so only
// whole lines are written: one end's answer never lands inside the other's.
type agentOutput struct {
	w       io.Writer
	partial []byte
	mu      sync.Mutex
}

// Write takes a piece of the box's output.
func (o *agentOutput) Write(b []byte) (int, error) {
	o.mu.Lock()
	defer o.mu.Unlock()
	o.partial = append(o.partial, b...)
	if end := bytes.LastIndexByte(o.partial, '\n') + 1; end > 0 {
		if _, err := o.w.Write(o.partial[:end]); err != nil {
			return 0, fmt.Errorf("write to the MCP client: %w", err)
		}
		o.partial = append(o.partial[:0], o.partial[end:]...)
	}
	return len(b), nil
}

// answer writes this end's own whole lines.
func (o *agentOutput) answer(lines []byte) error {
	o.mu.Lock()
	defer o.mu.Unlock()
	if _, err := o.w.Write(lines); err != nil {
		return fmt.Errorf("write to the MCP client: %w", err)
	}
	return nil
}

func (o *agentOutput) flush() {
	o.mu.Lock()
	defer o.mu.Unlock()
	_, _ = o.w.Write(o.partial)
	o.partial = nil
}

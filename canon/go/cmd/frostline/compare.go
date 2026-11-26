package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"strconv"
	"strings"
	"time"

	"frostline/cli/compare"
	"frostline/render"
)

const compareCallTimeout = 1800 * time.Second

// routeCompare runs `frostline compare` (and its help) in the front: it is a workflow on the caller's machine, built from the
// ordinary verbs, so it works the same through a context as on the box. Every pass is a call of this same front, as you.
func (app *frontend) routeCompare(ctx context.Context, tokens []string, jsonMode bool, contextName string, device string) (int, bool) {
	if len(tokens) == 0 {
		return 0, false
	}
	helpTopic := tokens[0] == "help" && len(tokens) == 2 && tokens[1] == "compare"
	if tokens[0] != "compare" && !helpTopic {
		return 0, false
	}
	if helpTopic || helpRequested(tokens[1:]) {
		_, _ = io.WriteString(app.stdout, compare.Help)
		return 0, true
	}
	fail := func(problem *compare.Error) (int, bool) {
		next := problem.Next
		if next == "" {
			next = "frostline help compare"
		}
		return writeCommandError(app.stdout, app.stderr, "compare", jsonMode, render.ClientErrorKind(problem.Kind), problem.Message, next, problem.Code), true
	}
	if app.uid != nil && app.uid() == 0 {
		return fail(&compare.Error{Kind: "usage", Message: "run this workflow as your own account without sudo", Code: 2})
	}
	if app.isService != nil && app.isService() {
		return fail(&compare.Error{Kind: "usage", Message: "run this workflow from your own account", Code: 2})
	}
	options, problem := compare.Parse(tokens[1:])
	if problem != nil {
		return fail(problem)
	}
	cwd, err := os.Getwd()
	if err != nil {
		return writeFailure(app.stderr, err), true
	}
	home, _ := os.UserHomeDir()
	ctx, stop := signal.NotifyContext(ctx, os.Interrupt)
	defer stop()
	invoke := app.compareInvoke
	if invoke == nil {
		invoke = app.selfInvoker(contextName, device)
	}
	code, result, problem := compare.Run(ctx, options, compare.Env{
		Invoke: invoke, Cwd: cwd, Home: home, TempDir: os.TempDir(),
		Say: func(line string) { _, _ = fmt.Fprintln(app.stderr, line) },
	})
	if problem != nil {
		return fail(problem)
	}
	if jsonMode {
		var buf bytes.Buffer
		encoder := json.NewEncoder(&buf)
		encoder.SetEscapeHTML(false)
		if err := encoder.Encode(result); err != nil {
			return writeFailure(app.stderr, err), true
		}
		_, _ = app.stdout.Write(buf.Bytes())
	} else {
		_, _ = fmt.Fprintln(app.stdout, strings.Join(result.Report, "\n"))
	}
	return code, true
}

// selfInvoker runs one command through this same executable, as the caller, with the context and device the compare was given, and
// reads the last line of its output as the JSON answer. Progress on stderr reaches the terminal.
func (app *frontend) selfInvoker(contextName, device string) compare.Invoker {
	executable := app.executable
	if executable == "" {
		executable, _ = os.Executable()
	}
	return func(ctx context.Context, args []string) (int, compare.Answer) {
		var argv []string
		if contextName != "" {
			argv = append(argv, "--context", contextName)
		}
		if device != "" {
			argv = append(argv, "--device", device)
		}
		argv = append(append(argv, args...), "--json")
		callCtx, cancel := context.WithTimeout(ctx, compareCallTimeout)
		defer cancel()
		var stdout limitedBuffer
		cmd := exec.CommandContext(callCtx, executable, argv...) // #nosec G204 -- this front, with verbs compare itself names
		cmd.Stdin, cmd.Stderr = nil, app.stderr
		cmd.Stdout = &stdout
		cmd.Env = append(os.Environ(), "FROSTLINE_OUTPUT=json")
		cmd.Cancel = func() error { return cmd.Process.Signal(os.Interrupt) } // Ctrl-C lets the call finish its cleanup, then WaitDelay kills it
		cmd.WaitDelay = 5 * time.Second
		err := cmd.Run()
		var exit *exec.ExitError
		switch {
		case errors.Is(callCtx.Err(), context.DeadlineExceeded):
			message, _ := json.Marshal("frostline " + args[0] + " did not finish in " + strconv.Itoa(int(compareCallTimeout.Seconds())) + " s")
			return 5, compare.Answer{OK: json.RawMessage("false"), Error: json.RawMessage(`"timeout"`), Message: message}
		case errors.As(err, &exit):
		case err != nil:
			message, _ := json.Marshal(err.Error())
			return 1, compare.Answer{OK: json.RawMessage("false"), Error: json.RawMessage(`"infra"`), Message: message}
		}
		code := 0
		if exit != nil {
			code = exit.ExitCode()
		}
		lines := strings.Split(strings.TrimSpace(stdout.String()), "\n")
		var answer compare.Answer
		if json.Unmarshal([]byte(lines[len(lines)-1]), &answer) != nil {
			answer = compare.Answer{}
		}
		return code, answer
	}
}

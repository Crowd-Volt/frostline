package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"os/signal"
	"strings"
	"time"

	"frostline/cli/compare"
	"frostline/cli/selfcall"
	"frostline/cli/suite"
	"frostline/render"
)

const compareCallTimeout = 1800 * time.Second

// routeCompare runs `frostline compare` (and its help) in the front: it is a workflow on the caller's machine, built from the
// ordinary verbs, so it works the same through a context as on the box. Every pass is a call of this same front, as you.
func (app *frontend) routeCompare(ctx context.Context, tokens []string, jsonMode bool, contextName string, device string) (int, bool) {
	if code, handled := suite.Route(ctx, tokens, app.suiteFront(jsonMode, contextName)); handled {
		return code, true // `test flow DIR`: the other workflow of the front
	}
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
	return func(ctx context.Context, args []string) (int, compare.Answer) {
		code, last := app.selfCall(ctx, contextName, device, args, nil)
		var answer compare.Answer
		if json.Unmarshal(last, &answer) != nil {
			answer = compare.Answer{}
		}
		return code, answer
	}
}

// selfCall runs one command of a front workflow (compare, a flow suite) through this same executable, as the caller.
func (app *frontend) selfCall(ctx context.Context, contextName, device string, args []string, progress io.Writer) (int, []byte) {
	if progress == nil {
		progress = app.stderr
	}
	executable := app.executable
	if executable == "" {
		executable, _ = os.Executable()
	}
	return selfcall.Run(ctx, &selfcall.Call{Progress: progress, Executable: executable, Context: contextName, Device: device, Args: args,
		Timeout: compareCallTimeout})
}

// suiteFront is what `test flow DIR` (cli/suite) needs from this front.
func (app *frontend) suiteFront(jsonMode bool, contextName string) suite.Front {
	return suite.Front{Stdout: app.stdout, Stderr: app.stderr, JSON: jsonMode, Root: app.uid != nil && app.uid() == 0,
		Call: func(ctx context.Context, device string, args []string, progress io.Writer) (int, []byte) {
			return app.selfCall(ctx, contextName, device, args, progress)
		},
		Refuse: func(kind, message, next string, code int) int {
			return writeCommandError(app.stdout, app.stderr, "test flow", jsonMode, render.ClientErrorKind(kind), message, next, code)
		},
		Failure: func(err error) int { return writeFailure(app.stderr, err) }}
}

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
	"frostline/domain/nextstep"
	"frostline/render"
)

const (
	compareCallTimeout = 1800 * time.Second
	// testCallTimeout is far over what one part of a test bundle may take: the runner bounds it (--minutes, --max-iterations)
	testCallTimeout = 14 * 24 * time.Hour
)

// routeCompare runs `frostline compare` in the front: it is a workflow on the caller's machine, built from the
// ordinary verbs, so it works the same through a context as on the box. Every pass is a call of this same front, as you.
func (app *frontend) routeCompare(ctx context.Context, tokens []string, jsonMode bool, contextName string, device string) (int, bool) {
	if code, handled := suite.Route(ctx, tokens, app.suiteFront(jsonMode, contextName)); handled {
		return code, true // `test flow DIR`: the other workflow of the front
	}
	if len(tokens) == 0 {
		return 0, false
	}
	if tokens[0] != "compare" {
		return 0, false // its help: cli/frontdocs
	}
	fail := func(problem *compare.Error) (int, bool) {
		next := problem.Next
		if next.IsZero() {
			next = nextstep.Help("compare")
		}
		return app.refuse("compare", jsonMode, render.ClientErrorKind(problem.Kind), problem.Message, next, problem.Code), true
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
	code, result, problem := compare.Run(ctx, options, &compare.Env{
		Invoke: invoke, Device: app.device, Cwd: cwd, Home: home, TempDir: os.TempDir(),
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
	return app.boundedCall(ctx, contextName, device, args, progress, compareCallTimeout)
}

// testCall runs one command of a split test run.
func (app *frontend) testCall(ctx context.Context, device string, args []string, progress io.Writer) (int, []byte) {
	return app.boundedCall(ctx, app.contextName, device, args, progress, testCallTimeout)
}

func (app *frontend) boundedCall(ctx context.Context, contextName, device string, args []string, progress io.Writer, timeout time.Duration) (int, []byte) {
	if progress == nil {
		progress = app.stderr
	}
	executable := app.executable
	if executable == "" {
		executable, _ = os.Executable()
	}
	return selfcall.Run(ctx, &selfcall.Call{Progress: progress, Executable: executable, Context: contextName, Device: device, Args: args,
		Timeout: timeout})
}

// suiteFront is what `test flow DIR` (cli/suite) needs from this front.
func (app *frontend) suiteFront(jsonMode bool, contextName string) suite.Front {
	return suite.Front{Stdout: app.stdout, Stderr: app.stderr, JSON: jsonMode, Root: app.uid != nil && app.uid() == 0,
		Call: func(ctx context.Context, device string, args []string, progress io.Writer) (int, []byte) {
			return app.selfCall(ctx, contextName, device, args, progress)
		},
		Refuse: func(kind, message string, next nextstep.Step, code int) int {
			return app.refuse("test flow", jsonMode, render.ClientErrorKind(kind), message, next, code)
		},
		Failure: func(err error) int { return writeFailure(app.stderr, err) }}
}

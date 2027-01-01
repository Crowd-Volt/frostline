package main

import (
	"context"
	"os"
	"os/signal"
	"slices"
	"syscall"
	"time"

	"frostline/cli/selfcall"
	"frostline/cli/simctl"
)

// simctlWait is the most that one command behind a word of simctl takes: a phone that starts on a busy machine.
const simctlWait = 20 * time.Minute

// routeSimctl runs `frostline simctl WORD ...`. Its words are Apple's, so they are RAW's: no option of this front, like --json, is taken out of them.
func (app *frontend) routeSimctl(ctx context.Context, tokens, raw []string) (int, bool) {
	if len(tokens) == 0 || tokens[0] != "simctl" {
		return 0, false
	}
	executable := app.executable
	if executable == "" {
		executable, _ = os.Executable()
	}
	cwd, _ := os.Getwd()
	ctx, stop := signal.NotifyContext(ctx, os.Interrupt, syscall.SIGTERM)
	defer stop()
	return simctl.Run(ctx, raw[slices.Index(raw, "simctl")+1:], &simctl.Env{
		Call: func(ctx context.Context, device string, args ...string) (int, []byte) {
			return selfcall.Run(ctx, &selfcall.Call{Progress: nil, Executable: executable, Device: device, Args: args, Timeout: simctlWait})
		},
		Now: time.Now, Stdout: app.stdout, Stderr: app.stderr, Cwd: cwd,
	}), true
}

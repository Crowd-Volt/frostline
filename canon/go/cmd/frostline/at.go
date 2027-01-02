package main

import (
	"context"
	"encoding/json"
	"fmt"
	"os/signal"
	"syscall"

	"frostline/cli/atline"
	"frostline/render"
)

// routeAt runs `frostline device at FILE:LINE` in the front: the build's debug information lies on the caller's machine and is read here, as
// the caller. Its steps on the device are calls of this same front.
func (app *frontend) routeAt(ctx context.Context, tokens []string, jsonMode bool, contextName, device string) (int, bool) {
	if !atline.Asked(tokens) {
		return 0, false
	}
	fail := func(p *atline.Problem) (int, bool) {
		return app.refuse("device at", jsonMode, render.ClientErrorKind(p.Kind), p.Message, p.Next, p.Code), true
	}
	options, problem := atline.Parse(tokens)
	if problem != nil {
		return fail(problem)
	}
	ctx, stop := signal.NotifyContext(ctx, syscall.SIGINT, syscall.SIGTERM)
	defer stop()
	got, problem := atline.Run(ctx, &options, func(ctx context.Context, args []string) []byte {
		_, last := app.selfCall(ctx, contextName, device, args, nil)
		return last
	})
	if problem != nil {
		return fail(problem)
	}
	if !jsonMode {
		_, _ = fmt.Fprintln(app.stdout, got.Words())
		return 0, true
	}
	raw, err := json.Marshal(&got)
	if err != nil {
		return writeFailure(app.stderr, err), true
	}
	_, _ = fmt.Fprintln(app.stdout, string(raw))
	return 0, true
}

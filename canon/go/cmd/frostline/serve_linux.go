package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"os"
	"os/signal"
	"syscall"
	"time"

	"frostline/adapters/sqlite"
	"frostline/api/https"
	"frostline/cli/serve"
	"frostline/cli/servebox"
	"frostline/domain/nextstep"
	"frostline/render"
)

// serveHome is the member's home: where the tokens, the TLS key, the audit log and the upload journal live.
func (app *frontend) serveHome() (string, error) {
	if app.home != nil {
		return app.home()
	}
	return os.UserHomeDir() //nolint:wrapcheck // the caller names the failure
}

func (app *frontend) serveError(jsonMode bool, kind render.ClientErrorKind, message string, next nextstep.Step, code int) int {
	return app.refuse("serve", jsonMode, kind, message, next, code)
}

// runServe is `frostline serve [--listen IP:PORT] [--i-understand-public]` and `frostline token create|ls|revoke`, run by a
// member (the caller already refused root). tokens starts at "serve" or "token". Its exit code is the process's.
func (app *frontend) runServe(ctx context.Context, kit string, tokens []string, jsonMode bool) int {
	home, err := app.serveHome()
	if err != nil || home == "" {
		return app.serveError(jsonMode, render.ClientPermission, "cannot find this account's home directory", nextstep.Words("run serve as your own login"), 2)
	}
	dirs := serve.DefaultDirs(home)
	rest := tokens[1:]
	if tokens[0] == "token" {
		return serve.TokenCommand(ctx, rest, dirs, time.Now, sqlite.OpenServeTokens, app.stdout, app.stderr)
	}
	in, err := servebox.ParseArgs(rest)
	if err != nil {
		return app.serveError(jsonMode, render.ClientUsage, err.Error(), nextstep.Help("serve"), 2)
	}
	// A box with a team.json is a team box: this account must be on it and serves the port it lists; none is a personal box.
	if in.Port, in.Spec, err = app.admin.ForAccount(app.euid(), in.Spec); err != nil {
		return app.serveError(jsonMode, render.ClientPermission, err.Error(), nextstep.Words("ask an administrator of this box to add your account to its team"), 2)
	}
	listen, err := servebox.ResolveListen(in)
	if err != nil {
		return app.serveError(jsonMode, render.ClientUsage, err.Error(), nextstep.Frostline("serve", "--listen", "127.0.0.1:7400"), 2)
	}
	log := slog.New(slog.NewTextHandler(app.stderr, nil))
	opts := serve.Options{Log: log, Dirs: dirs, Tokens: sqlite.OpenServeTokens, CoreSocket: app.client.Socket, Kit: kit, Listen: listen,
		Ready: func(addr net.Addr, pin https.Pin) {
			_, _ = fmt.Fprintf(app.stderr, "frostline serve: https://%s pin %s\n", addr, pin)
		}}
	run := app.serveRun
	if run == nil {
		run = serve.Run
	}
	stop, cancel := signal.NotifyContext(ctx, syscall.SIGINT, syscall.SIGTERM)
	defer cancel()
	if err = run(stop, &opts); err != nil && !errors.Is(err, context.Canceled) {
		return app.serveError(jsonMode, render.ClientPermission, err.Error(), nextstep.Words("mend what the message names, then start serve again"), 1)
	}
	return 0
}

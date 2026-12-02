package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"frostline/adapters/sqlite"
	"frostline/api/https"
	"frostline/cli/serve"
	"frostline/render"
)

// serveHome is the member's home: where the tokens, the TLS key, the audit log and the upload journal live.
func (app *frontend) serveHome() (string, error) {
	if app.home != nil {
		return app.home()
	}
	return os.UserHomeDir() //nolint:wrapcheck // the caller names the failure
}

func (app *frontend) serveError(jsonMode bool, kind render.ClientErrorKind, message, next string, code int) int {
	return writeCommandError(app.stdout, app.stderr, "serve", jsonMode, kind, message, next, code)
}

// runServe is `frostline serve [--listen IP:PORT] [--i-understand-public]` and `frostline serve token ...`, run by a member
// (the caller already refused root). tokens starts at "serve". Its exit code is the process's.
func (app *frontend) runServe(ctx context.Context, kit string, tokens []string, jsonMode bool) int {
	home, err := app.serveHome()
	if err != nil || home == "" {
		return app.serveError(jsonMode, render.ClientPermission, "cannot find this account's home directory", "run frostline serve as your own login", 2)
	}
	dirs := serve.DefaultDirs(home)
	rest := tokens[1:]
	if len(rest) > 0 && rest[0] == "token" {
		return serve.TokenCommand(ctx, rest[1:], dirs, time.Now, sqlite.OpenServeTokens, app.stdout, app.stderr)
	}
	var in serve.ListenInput
	for i := 0; i < len(rest); i++ {
		arg := rest[i]
		switch {
		case arg == "--i-understand-public":
			in.Public = true
		case arg == "--listen" && i+1 < len(rest):
			i++
			in.Spec = rest[i]
		case strings.HasPrefix(arg, "--listen="):
			in.Spec = strings.TrimPrefix(arg, "--listen=")
		default:
			return app.serveError(jsonMode, render.ClientUsage, "unknown option "+arg, "frostline serve [--listen IP:PORT] [--i-understand-public]", 2)
		}
	}
	in.Interfaces = serve.SystemInterfaces
	// A box with a team.json is a team box: this account must be on it and serves the port it lists; none is a personal box.
	if in.Port, in.Spec, err = app.admin.ForAccount(app.euid(), in.Spec); err != nil {
		return app.serveError(jsonMode, render.ClientPermission, err.Error(), "ask an administrator to run: sudo frostline team add YOURNAME", 2)
	}
	listen, err := serve.ResolveListen(in)
	if err != nil {
		return app.serveError(jsonMode, render.ClientUsage, err.Error(), "frostline serve --listen 127.0.0.1:7400", 2)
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
		return app.serveError(jsonMode, render.ClientPermission, err.Error(), "fix the error above, then start frostline serve again", 1)
	}
	return 0
}

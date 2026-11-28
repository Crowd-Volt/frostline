package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"os"
	"os/signal"
	"os/user"
	"strconv"
	"strings"
	"syscall"
	"time"

	"frostline/api/https"
	"frostline/cli/serve"
	"frostline/render"
)

// serveHome is the member's home: where the token store, the TLS key, the audit log and the upload journal live.
func (app *frontend) serveHome() (string, error) {
	if app.home != nil {
		return app.home()
	}
	return os.UserHomeDir() //nolint:wrapcheck // the caller names the failure
}

// serveAccount is the account name of the calling uid.
func (app *frontend) serveAccount() (string, error) {
	uid := os.Getuid()
	if app.uid != nil {
		uid = app.uid()
	}
	if app.account != nil {
		return app.account(uid)
	}
	u, err := user.LookupId(strconv.Itoa(uid))
	if err != nil {
		return "", fmt.Errorf("find this account's name: %w", err)
	}
	return u.Username, nil
}

func (app *frontend) serveError(jsonMode bool, kind render.ClientErrorKind, message, next string, code int) int {
	return writeCommandError(app.stdout, app.stderr, "serve", jsonMode, kind, message, next, code)
}

// runServe is `frostline serve [--listen IP:PORT] [--i-understand-public]` and `frostline serve token ...`, run by a member
// (the caller already refused root and the service user). tokens starts at "serve". Its exit code is the process's.
func (app *frontend) runServe(ctx context.Context, kit string, tokens []string, jsonMode bool) int {
	home, err := app.serveHome()
	if err != nil || home == "" {
		return app.serveError(jsonMode, render.ClientPermission, "cannot find this account's home directory", "run frostline serve as your own login", 2)
	}
	dirs := serve.DefaultDirs(home)
	rest := tokens[1:]
	if len(rest) > 0 && rest[0] == "token" {
		return serve.TokenCommand(ctx, rest[1:], dirs, time.Now, app.stdout, app.stderr)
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
	if app.isTeam != nil && app.isTeam() {
		// A team box gives each member a port in the admin's map; a member never picks one, and no entry means no serve.
		name, aerr := app.serveAccount()
		if aerr != nil {
			return app.serveError(jsonMode, render.ClientPermission, aerr.Error(), "run frostline serve from your own login", 2)
		}
		ports := app.servePortsFile
		if ports == "" {
			ports = serve.PortsPath
		}
		if in.Port, err = serve.MemberPort(ports, app.portsOwner, name); err != nil {
			return app.serveError(jsonMode, render.ClientPermission, err.Error(), "ask an administrator to run: sudo frostline team add "+name, 2)
		}
		if in.Spec == "" { // the unit passes no --listen: the admin's file is how a team box serves a LAN or VPN address
			if in.Spec, err = app.serveListenSpec(); err != nil {
				return app.serveError(jsonMode, render.ClientUsage, err.Error(), "fix or remove "+serve.ListenPath+" (as root)", 2)
			}
		}
	}
	listen, err := serve.ResolveListen(in)
	if err != nil {
		return app.serveError(jsonMode, render.ClientUsage, err.Error(), "frostline serve --listen 127.0.0.1:7400", 2)
	}
	log := slog.New(slog.NewTextHandler(app.stderr, nil))
	opts := serve.Options{Log: log, Dirs: dirs, CoreSocket: app.client.Socket, Kit: kit, Listen: listen,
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

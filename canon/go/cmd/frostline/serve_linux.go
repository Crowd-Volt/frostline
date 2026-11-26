package main

import (
	"context"
	"errors"
	"fmt"
	"io/fs"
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

// serveImplPath is the box-level admin setting that selects the Go serve while the Python one is still the default (S3h
// flips the default and deletes the switch): a root-owned file holding "go" or "python". The front, the unit's serve and the
// token verbs all read it, so a revoke always reaches the store the running serve uses (REVIEW-1684 finding 2).
const serveImplPath = "/etc/frostline/serve-impl"

// serveImplEnv is a test override only: it is read when the file does not exist and ignored when it does.
const serveImplEnv = "FROSTLINE_SERVE_IMPL"

var errServeImpl = errors.New("serve implementation setting")

// serveImplementation reports whether the Go serve is selected. The file must be a regular file owned by root (the tests
// name another owner) and writable by nobody else; a file that is not, or says anything but go or python, is an error: the
// caller refuses rather than guess which token store is live.
func (app *frontend) serveImplementation() (bool, error) {
	path := app.serveImplFile
	if path == "" {
		path = serveImplPath
	}
	info, err := os.Lstat(path)
	if errors.Is(err, fs.ErrNotExist) {
		return app.getenv != nil && app.getenv(serveImplEnv) == "go", nil
	}
	if err != nil {
		return false, fmt.Errorf("%w: %w", errServeImpl, err)
	}
	st, ok := info.Sys().(*syscall.Stat_t)
	if !info.Mode().IsRegular() || !ok || st.Uid != app.serveImplOwner || info.Mode().Perm()&0o022 != 0 || info.Size() > 64 {
		return false, fmt.Errorf("%w: %s must be a small regular file owned by root and writable only by root", errServeImpl, path)
	}
	data, err := os.ReadFile(path) // #nosec G304 -- a fixed admin path, checked above
	if err != nil {
		return false, fmt.Errorf("%w: %w", errServeImpl, err)
	}
	switch strings.TrimSpace(string(data)) {
	case "go":
		return true, nil
	case "python":
		return false, nil
	}
	return false, fmt.Errorf("%w: %s must say go or python", errServeImpl, path)
}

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
		case arg == "--agent-device":
			return app.serveError(jsonMode, render.ClientRemoved, "serve --agent-device was removed: a device-pinned drive token on the one HTTPS channel replaces it",
				"frostline serve token create --name NAME --scope drive --device DEVICE --ttl 8h", 2)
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
		if in.Port, err = serve.MemberPort(ports, app.serveImplOwner, name); err != nil {
			return app.serveError(jsonMode, render.ClientPermission, err.Error(), "ask an administrator to run: sudo frostline team add "+name, 2)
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

package main

import (
	"context"
	"errors"
	"os"
	"os/signal"
	"slices"
	"strings"
	"syscall"

	"frostline/api/wire"
	"frostline/cli/remote"
	"frostline/cli/rn"
	"frostline/render"
)

// rnCommand answers `frostline rn ...` on the box and on a laptop with a context. Metro and the app's backends live on
// the machine this runs on, and the device is driven through this same front, as ordinary tokened calls.
// rc is nil on the box. words start with "rn" or a hidden step.
func (app *frontend) rnCommand(ctx context.Context, words []string, rc *remote.Resolved, device wire.DeviceID, jsonMode bool) int {
	fail := func(kind render.ClientErrorKind, message, next string) int {
		return writeCommandError(app.stdout, app.stderr, "rn", jsonMode, kind, message, next, 2)
	}
	if restrictedOrigin(app.lookupEnv) {
		return fail(render.ClientPermission, "frostline rn runs from a direct shell as your Unix account", "frostline help")
	}
	args, step := rn.Args(words)
	if len(args) == 0 && !step {
		return fail(render.ClientUsage, "frostline rn needs a subcommand: up, down, status or reload", "frostline help rn")
	}
	home, err := app.rnHome()
	if err != nil {
		return writeFailure(app.stderr, err)
	}
	cwd, err := os.Getwd()
	if err != nil {
		return writeFailure(app.stderr, err)
	}
	env := rn.Env{IO: rn.IO{Stdin: app.stdin, Stdout: app.stdout, Stderr: app.stderr}, Cwd: cwd, Home: home, Device: string(device), JSON: jsonMode, Step: step}
	if rc != nil {
		executable := app.executable
		if executable == "" {
			executable, _ = os.Executable()
		}
		confDir, cerr := app.configDir()
		if cerr != nil {
			return writeFailure(app.stderr, cerr)
		}
		if rn.Adapter(words) || (!step && rn.First(args) == "up") {
			if message := rn.ForwardRefusal(ctx, executable, confDir, rc.Name, string(device)); message != "" {
				return fail(render.ClientPermission, message, "ask the box's admin for a token with the forward permission")
			}
		}
		env.Context = rc.Name
		environ := slices.DeleteFunc(os.Environ(), func(entry string) bool { return strings.HasPrefix(entry, "FROSTLINE_") })
		environ = append(environ, "FROSTLINE_CONTEXT="+rc.Name, "FROSTLINE_CONFIG="+confDir, "FROSTLINE_EXTENSION_CHILD=1")
		env.CLI = rn.CLI{Argv: []string{executable}, Env: rnWithDevice(environ, device, jsonMode)}
	} else {
		boxCLI, refusal := app.rnBoxCLI(device, jsonMode)
		if refusal != "" {
			return fail(render.ClientPermission, refusal, "run it as your own account")
		}
		env.CLI = boxCLI
	}
	if device != "" {
		env.CLI.Argv = append(env.CLI.Argv, "--device", string(device))
	}
	// Ctrl-C and a plain kill reach the session, which closes its forwards.
	ctx, stop := signal.NotifyContext(ctx, os.Interrupt, syscall.SIGTERM, syscall.SIGHUP)
	defer stop()
	code, err := rn.Run(ctx, &env, args)
	switch {
	case errors.Is(err, rn.ErrUsage):
		return fail(render.ClientUsage, strings.TrimPrefix(err.Error(), "usage: "), "frostline help rn")
	case err != nil:
		return writeFailure(app.stderr, err)
	case ctx.Err() != nil && code == 0:
		return 130
	}
	return code
}

func rnWithDevice(environ []string, device wire.DeviceID, jsonMode bool) []string {
	if device != "" {
		environ = append(environ, "FROSTLINE_DEVICE="+string(device))
	}
	if jsonMode {
		environ = append(environ, "FROSTLINE_JSON=1")
	}
	return environ
}

func (app *frontend) rnHome() (string, error) {
	if app.home != nil {
		return app.home()
	}
	return os.UserHomeDir() //nolint:wrapcheck // the caller names the failure
}

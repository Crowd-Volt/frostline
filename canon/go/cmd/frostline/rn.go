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
	"frostline/cli/coderun"
	"frostline/cli/remote"
	"frostline/cli/rn"
	"frostline/domain/nextstep"
	"frostline/render"
)

// rnCommand answers `frostline rn ...` on the box and on a laptop with a context. Metro and the app's backends live on
// the machine this runs on, and the device is driven through this same front, as ordinary tokened calls.
// rc is nil on the box. words start with "rn" or a hidden step.
func (app *frontend) rnCommand(ctx context.Context, words []string, rc *remote.Resolved, device wire.DeviceID, jsonMode bool) int {
	fail := func(kind render.ClientErrorKind, message string, next nextstep.Step) int {
		return app.refuse("rn", jsonMode, kind, message, next, 2)
	}
	if restrictedOrigin(app.lookupEnv) {
		return fail(render.ClientPermission, "frostline rn runs from a direct shell as your Unix account", nextstep.Words("run it in a shell of your own"))
	}
	args, step := rn.Args(words)
	if len(args) == 0 && !step {
		return fail(render.ClientUsage, "frostline rn needs a subcommand: "+rn.Subcommands, nextstep.Help("rn"))
	}
	home, err := app.rnHome()
	if err != nil {
		return writeFailure(app.stderr, err)
	}
	cwd, err := os.Getwd()
	if err != nil {
		return writeFailure(app.stderr, err)
	}
	env := rn.Env{IO: rn.IO{Stdin: app.stdin, Stdout: app.stdout, Stderr: app.stderr}, Cwd: cwd, Home: home, Device: string(device), JSON: jsonMode, Step: step,
		AgentShell: app.shell != nil}
	switch {
	case rn.LocalOnly(args): // needs no front
	case rc != nil:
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
				return fail(render.ClientPermission, message, nextstep.Words("ask the box's admin for a token with the forward permission"))
			}
		}
		env.Context = rc.Name
		environ := slices.DeleteFunc(os.Environ(), func(entry string) bool { return strings.HasPrefix(entry, "FROSTLINE_") })
		environ = append(environ, "FROSTLINE_CONTEXT="+rc.Name, "FROSTLINE_CONFIG="+confDir, "FROSTLINE_EXTENSION_CHILD=1")
		env.CLI = rn.CLI{Argv: []string{executable}, Env: rn.ChildEnv(environ, string(device), jsonMode)}
	default:
		boxCLI, refusal := app.rnBoxCLI(device, jsonMode)
		if refusal != "" {
			return fail(render.ClientPermission, refusal, nextstep.Words("run it as your own account"))
		}
		env.CLI = boxCLI
	}
	if device != "" && len(env.CLI.Argv) > 0 {
		env.CLI.Argv = append(env.CLI.Argv, "--device", string(device))
	}
	// Ctrl-C and a plain kill reach the session, which closes its forwards.
	ctx, stop := signal.NotifyContext(ctx, os.Interrupt, syscall.SIGTERM, syscall.SIGHUP)
	defer stop()
	code, err := rn.Run(ctx, &env, args)
	switch {
	case errors.Is(err, rn.ErrUsage):
		return fail(render.ClientUsage, strings.TrimPrefix(err.Error(), "usage: "), nextstep.Help("rn"))
	case err != nil:
		return writeFailure(app.stderr, err)
	case ctx.Err() != nil && code == 0:
		return 130
	}
	return code
}

// projects is how the runs of this front open a project for d.up({project}): as p says for a shell or an agent of the account's own on
// this machine, which could run `frostline rn up` itself, and nil for a caller that `frostline rn` refuses (a token's, a forced command's, a run's).
func (app *frontend) projects(p coderun.Projects) *coderun.Projects {
	if restrictedOrigin(app.lookupEnv) {
		return nil
	}
	return &p
}

// nameLines is a `logs --js` answer with the project's own files and lines in its errors, when this account runs an RN session for the
// device: rn.NameLines.
func (app *frontend) nameLines(ctx context.Context, answer []byte, device wire.DeviceID) []byte {
	if restrictedOrigin(app.lookupEnv) {
		return answer
	}
	home, err := app.rnHome()
	if err != nil {
		return answer
	}
	env := rn.Env{Home: home, Device: string(device), JSON: true}
	if rc := app.remoteContext; app.remote != nil && rc != nil {
		env.CLI = rn.CLI{Env: []string{"FROSTLINE_CONTEXT=" + rc.Name}}
	} else {
		boxCLI, refusal := app.rnBoxCLI(device, true)
		if refusal != "" {
			return answer
		}
		env.CLI = boxCLI
	}
	return env.NameLines(ctx, answer)
}

func (app *frontend) rnHome() (string, error) {
	if app.home != nil {
		return app.home()
	}
	return os.UserHomeDir() //nolint:wrapcheck // the caller names the failure
}

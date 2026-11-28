package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"os/signal"
	"slices"
	"strings"
	"syscall"

	"frostline/api/wire"
	"frostline/cli/remote"
	"frostline/cli/rn"
	"frostline/render"
)

// rnCommand answers `frostline rn ...` itself, on the box and on a laptop with a context. Metro and the app's backends live on
// the machine this runs on, and the device is driven only through this same front, so the box sees ordinary tokened calls.
// rc is nil on the box. words start with "rn".
func (app *frontend) rnCommand(ctx context.Context, words []string, rc *remote.Resolved, device wire.DeviceID, jsonMode bool) int {
	fail := func(kind render.ClientErrorKind, message, next string) int {
		return writeCommandError(app.stdout, app.stderr, "rn", jsonMode, kind, message, next, 2)
	}
	if restrictedOrigin(app.lookupEnv) {
		return fail(render.ClientPermission, "frostline rn runs from a direct shell as your Unix account", "frostline help")
	}
	if len(words) < 2 {
		return fail(render.ClientUsage, "frostline rn needs a subcommand: up, down, push, status, reload or adapter", "frostline help rn")
	}
	home, err := app.rnHome()
	if err != nil {
		return writeFailure(app.stderr, err)
	}
	cwd, err := os.Getwd()
	if err != nil {
		return writeFailure(app.stderr, err)
	}
	env := rn.Env{IO: rn.IO{Stdin: app.stdin, Stdout: app.stdout, Stderr: app.stderr}, Cwd: cwd, Home: home, Device: string(device), JSON: jsonMode}
	if rc != nil {
		executable := app.executable
		if executable == "" {
			executable, _ = os.Executable()
		}
		confDir, cerr := app.configDir()
		if cerr != nil {
			return writeFailure(app.stderr, cerr)
		}
		if words[1] == "up" || words[1] == "adapter" {
			if message := app.rnForwardRefusal(ctx, executable, confDir, rc.Name, string(device)); message != "" {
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
	// Ctrl-C and a plain kill reach the session, which closes its forwards before it leaves.
	ctx, stop := signal.NotifyContext(ctx, os.Interrupt, syscall.SIGTERM, syscall.SIGHUP)
	defer stop()
	code, err := rn.Run(ctx, &env, words[1:])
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

// rnForwardRefusal asks the box a read only a token with the forward permission may make (`forward ls`) and returns why the
// token may not carry a forward, or "" when it may. A box that cannot be reached is a refusal too: nothing was started.
func (*frontend) rnForwardRefusal(ctx context.Context, executable, confDir, contextName, device string) string {
	argv := []string{"--context", contextName}
	if device != "" {
		argv = append(argv, "--device", device)
	}
	var out limitedBuffer
	cmd := exec.CommandContext(ctx, executable, append(argv, "forward", "ls", "--json")...) // #nosec G204 -- this front, with a fixed read
	cmd.Stdout, cmd.Stderr = &out, nil
	cmd.Env = append(slices.DeleteFunc(os.Environ(), func(entry string) bool { return strings.HasPrefix(entry, "FROSTLINE_") }), "FROSTLINE_CONFIG="+confDir)
	runErr := cmd.Run()
	lines := bytes.Split(bytes.TrimSpace(out.Bytes()), []byte("\n"))
	var answer struct {
		OK      *bool  `json:"ok"`
		Error   string `json:"error"`
		Message string `json:"message"`
	}
	decoded := json.Unmarshal(lines[len(lines)-1], &answer) == nil
	if runErr == nil && (!decoded || answer.OK == nil || *answer.OK) {
		return ""
	}
	if decoded && answer.Message != "" {
		return fmt.Sprintf("this context's token may not carry a forward, so rn up did not start: %s", answer.Message)
	}
	return "the box did not allow `forward ls` for this context's token, so rn up did not start"
}

func (app *frontend) rnHome() (string, error) {
	if app.home != nil {
		return app.home()
	}
	return os.UserHomeDir() //nolint:wrapcheck // the caller names the failure
}

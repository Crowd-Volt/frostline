package main

import (
	"bytes"
	"context"
	_ "embed" // the rn extension ships inside the front, so a laptop with a context has it
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"slices"
	"strings"
	"syscall"

	"frostline/api/wire"
	"frostline/cli/remote"
	"frostline/render"
)

// rnScript is the rn extension, byte for byte what the kit ships (TestRNCopyIsTheShippedExtension keeps the two equal). The
// client bundle is the front alone, so the front carries the extension and runs it with the laptop's python3.
//
//go:embed rnext/frostline-rn
var rnScript []byte

// rnThroughContext runs `frostline rn ...` on this machine for a remote context: Metro and the app's backends live here, and
// the extension drives the box only through this same front (FROSTLINE_BIN) under the context (FROSTLINE_CONTEXT), so the
// box sees ordinary tokened calls. `rn up` carries a device forward, which needs the token's forward permission: that is
// asked of the box first, with a read, so a token without it is refused before the extension starts, and so before any
// forward, lease or launch.
func (app *frontend) rnThroughContext(ctx context.Context, argv []string, rc *remote.Resolved, device wire.DeviceID, jsonMode bool) int {
	_, words, _, extJSON := extensionCommand(argv)
	jsonMode = jsonMode || extJSON
	fail := func(kind render.ClientErrorKind, message, next string) int {
		return writeCommandError(app.stdout, app.stderr, "rn", jsonMode, kind, message, next, 2)
	}
	if restrictedOrigin(app.lookupEnv) {
		return fail(render.ClientPermission, "frostline rn is an extension and runs from a direct shell as your Unix account", "frostline help")
	}
	if len(words) < 2 {
		return fail(render.ClientUsage, "frostline rn needs a subcommand: up, push, status or reload", "frostline help rn")
	}
	executable := app.executable
	if executable == "" {
		executable, _ = os.Executable()
	}
	python := app.python
	if python == "" {
		found, err := exec.LookPath("python3")
		if err != nil {
			return fail(render.ClientUsage, "frostline rn needs python3 on this machine", "install python3, then run it again")
		}
		python = found
	}
	confDir, err := app.configDir()
	if err != nil {
		return writeFailure(app.stderr, err)
	}
	if words[1] == "up" || words[1] == "adapter" {
		if message := app.rnForwardRefusal(ctx, executable, confDir, rc.Name, string(device)); message != "" {
			return fail(render.ClientPermission, message, "ask the box's admin for a token with the forward permission")
		}
	}
	dir, err := os.MkdirTemp("", "frostline-rn-")
	if err != nil {
		return writeFailure(app.stderr, err)
	}
	defer func() { _ = os.RemoveAll(dir) }()
	script := filepath.Join(dir, "frostline-rn")
	if err = os.WriteFile(script, rnScript, 0o600); err != nil {
		return writeFailure(app.stderr, err)
	}
	env := slices.DeleteFunc(os.Environ(), func(entry string) bool { return strings.HasPrefix(entry, "FROSTLINE_") })
	env = append(env, "FROSTLINE_BIN="+executable, "FROSTLINE_CONTEXT="+rc.Name, "FROSTLINE_CONFIG="+confDir, "FROSTLINE_EXTENSION_CHILD=1")
	if device != "" {
		env = append(env, "FROSTLINE_DEVICE="+string(device))
	}
	if jsonMode {
		env = append(env, "FROSTLINE_JSON=1")
	}
	cmd := exec.CommandContext(ctx, python, append([]string{"-I", "-B", script}, words[1:]...)...) // #nosec G204 -- the laptop's python3 runs the extension this front carries
	cmd.Stdin, cmd.Stdout, cmd.Stderr, cmd.Env = app.stdin, app.stdout, app.stderr, env
	// Ctrl-C reaches the extension through the terminal's process group; this front only waits, so the extension's own clean
	// up (forward closed, no process left) finishes. A plain kill of this front is passed on.
	signals := make(chan os.Signal, 4)
	signal.Notify(signals, os.Interrupt, syscall.SIGTERM, syscall.SIGHUP)
	defer signal.Stop(signals)
	if err = cmd.Start(); err != nil {
		return writeFailure(app.stderr, err)
	}
	done := make(chan struct{})
	defer close(done)
	go func() {
		for {
			select {
			case sig := <-signals:
				if sig != os.Interrupt {
					_ = cmd.Process.Signal(sig)
				}
			case <-done:
				return
			}
		}
	}()
	err = cmd.Wait()
	var exit *exec.ExitError
	switch {
	case err == nil:
		return 0
	case errors.As(err, &exit):
		return exit.ExitCode()
	}
	return writeFailure(app.stderr, err)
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

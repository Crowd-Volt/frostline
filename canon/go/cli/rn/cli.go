// Package rn is the React Native development workflow of `frostline rn`: the Metro packager front that sits between a device
// and the packager on the caller's machine, the device forwards that carry it, the one-command `rn up`/`down`/`status`/`reload`
// verbs and `rn push`. It replaces the Python `frostline-rn` extension: the front answers `rn` itself, on the box and on a
// laptop with a context.
package rn

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"time"

	"frostline/cli/selfcall"
)

// CLI is how this package calls the Frostline front for the device it works on: the front's own argv prefix (its path,
// `--context C`, `--device D`) and the environment those calls run with.
type CLI struct {
	pace *pace // the calls of a wait, which keep their distance; nil for every other call
	Argv []string
	Env  []string
}

// Answer is a JSON object a front call or the session answered with.
type Answer map[string]jsonValue

// jsonValue is any decoded JSON value.
type jsonValue = any

// ErrNoResult reports a front call that printed no JSON answer.
var ErrNoResult = errors.New("rn: the front returned no result")

// JSON runs `frostline ARGS --json` and returns the last line of stdout as an object. A failing exit status is not an error
// here: the answer's own "ok" says how it went, as the callers need its message.
func (c CLI) JSON(ctx context.Context, args []string, timeout time.Duration) (Answer, error) {
	return c.stream(ctx, args, nil, timeout)
}

// stream is JSON for a long call: what the front says on stderr while it works goes to progress (nil drops it).
func (c CLI) stream(ctx context.Context, args []string, progress io.Writer, timeout time.Duration) (Answer, error) {
	if err := c.pace.turn(ctx); err != nil {
		return nil, fmt.Errorf("rn: frostline %s: %w", args[0], err)
	}
	if timeout > 0 {
		var cancel context.CancelFunc
		ctx, cancel = context.WithTimeout(ctx, timeout)
		defer cancel()
	}
	cmd := exec.CommandContext(ctx, c.Argv[0], append(append([]string{}, c.Argv[1:]...), append(append([]string{}, args...), "--json")...)...) // #nosec G204 -- this front, with fixed verbs
	cmd.Env = c.Env
	var out bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, selfcall.Stream(progress)
	if err := cmd.Run(); err != nil {
		var exit *exec.ExitError
		if !errors.As(err, &exit) {
			return nil, fmt.Errorf("rn: frostline %s: %w", args[0], err)
		}
	}
	lines := bytes.Split(bytes.TrimSpace(out.Bytes()), []byte("\n"))
	var answer Answer
	if err := json.Unmarshal(lines[len(lines)-1], &answer); err != nil || answer == nil {
		return nil, fmt.Errorf("frostline %s: %w", args[0], ErrNoResult)
	}
	return answer, nil
}

// Command builds a front call that streams (the forward agent). The caller sets its pipes and starts it.
func (c CLI) Command(ctx context.Context, args ...string) *exec.Cmd {
	cmd := exec.CommandContext(ctx, c.Argv[0], append(append([]string{}, c.Argv[1:]...), args...)...) // #nosec G204 -- this front, with fixed verbs
	cmd.Env = c.Env
	return cmd
}

// Getenv reads NAME from this call's environment.
func (c CLI) Getenv(name string) string {
	for i := len(c.Env) - 1; i >= 0; i-- {
		if key, value, ok := cutEnv(c.Env[i]); ok && key == name {
			return value
		}
	}
	return ""
}

func cutEnv(entry string) (key, value string, ok bool) {
	for i := 0; i < len(entry); i++ {
		if entry[i] == '=' {
			return entry[:i], entry[i+1:], true
		}
	}
	return "", "", false
}

var _ = os.Environ

// ChildEnv is the environment of the front a context's rn calls: the device and JSON mode it answers for.
func ChildEnv(environ []string, device string, jsonMode bool) []string {
	if device != "" {
		environ = append(environ, "FROSTLINE_DEVICE="+device)
	}
	if jsonMode {
		environ = append(environ, "FROSTLINE_JSON=1")
	}
	return environ
}

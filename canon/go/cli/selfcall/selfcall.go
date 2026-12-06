// Package selfcall runs one frostline command through the front's own executable, as the caller: the front's workflows (compare,
// a flow suite) are built from these calls, so they behave as the commands a person types.
package selfcall

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"time"
)

// maxStdout is how much of a call's output is kept: its answer is the last line.
const maxStdout = 4 << 20

// Call is one command.
type Call struct {
	Progress   io.Writer // the call's stderr (progress lines)
	Executable string
	Context    string // --context, or ""
	Device     string // --device, or ""
	Args       []string
	Timeout    time.Duration
}

// Run runs the call with --json and is its exit code and the last line it printed (its JSON answer). A call over its timeout is
// exit 5 with a timeout answer; one that could not start is exit 1.
func Run(ctx context.Context, c *Call) (int, []byte) {
	var argv []string
	if c.Context != "" {
		argv = append(argv, "--context", c.Context)
	}
	if c.Device != "" {
		argv = append(argv, "--device", c.Device)
	}
	argv = append(append(argv, c.Args...), "--json")
	callCtx, cancel := context.WithTimeout(ctx, c.Timeout)
	defer cancel()
	var stdout bounded
	cmd := exec.CommandContext(callCtx, c.Executable, argv...) // #nosec G204 -- this front, with verbs the workflow itself names
	cmd.Stdin, cmd.Stdout, cmd.Stderr = nil, &stdout, c.Progress
	cmd.Env = append(os.Environ(), "FROSTLINE_OUTPUT=json")
	cmd.Cancel = func() error { return cmd.Process.Signal(os.Interrupt) } // Ctrl-C lets the call finish its cleanup, then WaitDelay kills it
	cmd.WaitDelay = 5 * time.Second
	err := cmd.Run()
	var exit *exec.ExitError
	switch {
	case errors.Is(callCtx.Err(), context.DeadlineExceeded):
		return 5, answer("timeout", "frostline "+c.Args[0]+" did not finish in "+strconv.Itoa(int(c.Timeout.Seconds()))+" s")
	case errors.As(err, &exit):
	case err != nil:
		return 1, answer("infra", err.Error())
	}
	code := 0
	if exit != nil {
		code = exit.ExitCode()
	}
	lines := strings.Split(strings.TrimSpace(stdout.String()), "\n")
	return code, []byte(lines[len(lines)-1])
}

func answer(kind, message string) []byte {
	data, _ := json.Marshal(map[string]any{"ok": false, "error": kind, "message": message})
	return data
}

// bounded keeps at most maxStdout bytes of what is written to it.
type bounded struct{ strings.Builder }

func (b *bounded) Write(p []byte) (int, error) {
	if room := maxStdout - b.Len(); room > 0 {
		_, _ = b.Builder.Write(p[:min(len(p), room)])
	}
	return len(p), nil
}

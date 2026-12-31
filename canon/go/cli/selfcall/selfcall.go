// Package selfcall runs one frostline command through the front's own executable, as the caller: the front's workflows (compare,
// a flow suite) are built from these calls, so they behave as the commands a person types.
package selfcall

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"syscall"
	"time"

	"frostline/api/mcp"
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

type envKey struct{}

// WithEnv is ctx for calls that all say env (NAME=VALUE) beside the front's own environment.
func WithEnv(ctx context.Context, env ...string) context.Context {
	return context.WithValue(ctx, envKey{}, env)
}

// Env is what the calls of ctx say (WithEnv).
func Env(ctx context.Context) []string {
	env, _ := ctx.Value(envKey{}).([]string)
	return env
}

// Stream is w for a child process: the file beneath, where w only puts words into what this process says itself. A child that has the file needs
// no pipe, so one that it leaves behind holds nobody up, and it still sees a terminal.
func Stream(w io.Writer) io.Writer {
	if over, ok := w.(interface{ Beneath() io.Writer }); ok {
		return over.Beneath()
	}
	return w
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
	cmd.Stdin, cmd.Stdout, cmd.Stderr = nil, &stdout, Stream(c.Progress)
	cmd.Env = append(append(os.Environ(), Env(ctx)...), "FROSTLINE_OUTPUT=json")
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

// Invoker runs the front itself as the caller for one MCP tool call (mcp.Invoker): argv after the program name, stdin bytes.
type Invoker struct {
	Path    string
	Env     []string
	Timeout time.Duration
}

// maxInvokeStdout is how much of an invoked command's output is kept.
const maxInvokeStdout = 64 << 20

// Invoke runs the command and answers its stdout and exit code; mcp.ErrInvokeTimeout when it ran out of time.
func (i Invoker) Invoke(ctx context.Context, argv []string, stdin []byte) ([]byte, int, error) {
	ctx, cancel := context.WithTimeout(ctx, i.Timeout)
	defer cancel()
	command := exec.CommandContext(ctx, i.Path, argv...) // #nosec G204 -- the front runs itself with a checked argv
	command.Env = i.Env
	Bound(command)
	if stdin != nil {
		command.Stdin = bytes.NewReader(stdin)
	}
	var stdout Limited
	command.Stdout = &stdout
	err := command.Run()
	if ctx.Err() != nil {
		return nil, 0, mcp.ErrInvokeTimeout
	}
	var exit *exec.ExitError
	if errors.As(err, &exit) {
		return stdout.Bytes(), exit.ExitCode(), nil
	}
	if err != nil {
		return nil, 0, fmt.Errorf("start frostline: %w", err)
	}
	return stdout.Bytes(), 0, nil
}

// Bound makes a child honour its deadline: it gets its own process group, which is killed when the context ends, and Wait gives
// up on pipes a grandchild still holds open a second later (Python's subprocess timeout).
func Bound(command *exec.Cmd) {
	command.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	command.Cancel = func() error {
		if command.Process == nil {
			return nil
		}
		return syscall.Kill(-command.Process.Pid, syscall.SIGKILL)
	}
	command.WaitDelay = time.Second
}

// Limited keeps at most 64 MiB of a child's output.
type Limited struct{ bytes.Buffer }

func (b *Limited) Write(p []byte) (int, error) {
	room := maxInvokeStdout - b.Len()
	if room > 0 {
		_, _ = b.Buffer.Write(p[:min(len(p), room)])
	}
	return len(p), nil
}

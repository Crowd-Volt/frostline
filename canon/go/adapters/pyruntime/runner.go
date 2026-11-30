// Package pyruntime is the one adapter to the Python runtime: ports.Runtime over one typed request per call, and the process
// runner every call of the core into Python goes through. The runner runs a verb through the Python CLI, one process per call, as the service user, exactly as sudo ran it
// before: the kit's service-side wrapper ($PREFIX/bin/frostline) with sudo's environment shape. It holds no policy: decode
// and authorization already ran in the service. It only builds the environment the Python CLI's own checks rely on
// (SUDO_USER is the authenticated peer, never the caller's value) and streams the process's I/O.
package pyruntime

import (
	"context"
	"errors"
	"fmt"
	"io"
	"maps"
	"os"
	"os/exec"
	"slices"
	"sort"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unsafe"

	"frostline/ports"
)

// KillGrace is how long a cancelled call has after SIGINT before its process group gets SIGKILL.
const KillGrace = 2 * time.Second

// SecurePath is sudo's secure_path on Debian and Ubuntu, what the Python CLI saw under sudo.
const SecurePath = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

// CoreStepEnv is the variable only the core sets, on the steps it runs itself (Runner.Capture); a caller's value is dropped
// like FROSTLINE_CORE_IO_DIR. The CLI's core-only steps refuse to run without it.
const CoreStepEnv = "FROSTLINE_CORE_STEP"

// Runner runs the wrapper.
type Runner struct {
	Knobs      map[string]string // the box limits its administrator set in the core's own environment: Knobs(os.Environ())
	Wrapper    string            // $PREFIX/bin/frostline (the service-side Python CLI)
	Home       string            // FROSTLINE_HOME, the kit
	State      string            // FROSTLINE_STATE
	SvcName    string            // the service account
	SvcHome    string            // its home (sudo -H)
	RuntimeDir string            // /run/user/<svc uid>, the service user's systemd --user manager
}

// Knobs picks the box limits out of an environment (os.Environ form): the variables the CLI reads from its environment and a
// caller may never send (service.never). The box's administrator sets them on the core's unit, and the core's steps carry them.
// Without this, an up's step, which runs in sudo's reset environment, read none of them (canary 11-30: typing at 8 devices ran
// against the default of 5 per 8 CPUs).
func Knobs(environ []string) map[string]string {
	names := []string{"FROSTLINE_MAX_DEVICES", "FROSTLINE_MIN_FREE_GB", "FROSTLINE_CPUS"}
	out := map[string]string{}
	for _, entry := range environ {
		name, value, _ := strings.Cut(entry, "=")
		if slices.Contains(names, name) && value != "" {
			out[name] = value
		}
	}
	return out
}

// Request is one call as the adapter sees it.
type Request struct {
	Stdin   io.Reader
	Stdout  io.Writer
	Stderr  io.Writer
	Env     map[string]string
	Commit  func() error
	Account string
	IODir   string
	Output  string
	Argv    []string
	Cols    int
	// Step marks a step the core runs itself for one of its own verbs (Runner.Capture): the CLI runs the core-only steps
	// (`_runtime`) only when it carries FROSTLINE_CORE_STEP.
	Step bool
}

// Result is how the process ended.
type Result struct {
	Code    int  // exit status (128+signal for a signal death)
	Started bool // the process was started (its effects may have happened)
}

// stripped never reach the process from the caller, whatever the allowlist says.
// FROSTLINE_DEVICE too: the call's device member is the one normalized target, and the CLI would otherwise read the
// variable when the call names no device.
func stripped(name string) bool {
	return strings.HasPrefix(name, "SUDO_") || name == "FROSTLINE_GATED" || name == "FROSTLINE_CORE_IO_DIR" ||
		name == "FROSTLINE_CORE_NONDUMPABLE" || name == CoreStepEnv ||
		name == "FROSTLINE_DEVICE"
}

// Environ is the process environment: sudo's reset environment for the service user, the wrapper's fixed variables, the
// caller's allowlisted variables, the output mode, and SUDO_USER naming the authenticated peer. A caller's SUDO_*,
// FROSTLINE_GATED and FROSTLINE_CORE_IO_DIR are dropped.
func (r *Runner) Environ(req *Request) []string {
	env := map[string]string{}
	for k, v := range req.Env {
		if !stripped(k) {
			env[k] = v
		}
	}
	maps.Copy(env, r.Knobs)
	env["FROSTLINE_OUTPUT"] = req.Output
	env["FROSTLINE_CORE_NONDUMPABLE"] = "1"
	if req.Step {
		env[CoreStepEnv] = "1"
	}
	if req.Cols > 0 {
		env["COLUMNS"] = strconv.Itoa(req.Cols)
	}
	for k, v := range map[string]string{
		"PATH": SecurePath, "HOME": r.SvcHome, "USER": r.SvcName, "LOGNAME": r.SvcName, "SHELL": "/usr/sbin/nologin",
		"FROSTLINE_HOME": r.Home, "FROSTLINE_STATE": r.State, "XDG_RUNTIME_DIR": r.RuntimeDir,
	} {
		env[k] = v
	}
	if req.IODir != "" {
		env["FROSTLINE_CORE_IO_DIR"] = req.IODir
	}
	if req.Account != "" {
		env["SUDO_USER"] = req.Account
	}
	out := make([]string, 0, len(env))
	for k, v := range env {
		out = append(out, k+"="+v)
	}
	sort.Strings(out)
	return out
}

// Run starts the wrapper in its own process group and waits. Nothing starts when ctx has already ended. When ctx ends,
// the group gets SIGINT, then SIGKILL after KillGrace. The group leader is observed exiting without being reaped
// (waitid WNOWAIT), the whole group is then killed while the leader still holds its id (so the id cannot have been
// reused), and only then is the leader reaped: no process of the call outlives it in its group.
func (r *Runner) Run(ctx context.Context, req *Request) (Result, error) {
	if err := ctx.Err(); err != nil {
		return Result{}, fmt.Errorf("not started: %w", err)
	}
	cmd := exec.Command(r.Wrapper, req.Argv...) //nolint:gosec,noctx // the kit's own wrapper; cancellation is the group signal below
	cmd.Env = r.Environ(req)
	cmd.Dir = "/"
	cmd.Stdout, cmd.Stderr = req.Stdout, req.Stderr
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	cmd.WaitDelay = KillGrace
	if req.Commit != nil {
		if err := req.Commit(); err != nil {
			return Result{}, fmt.Errorf("%w: %w", ErrNotCommitted, err)
		}
	}
	if err := ctx.Err(); err != nil { // as close to the spawn as it can be
		return Result{}, fmt.Errorf("not started: %w", err)
	}
	var stdin io.WriteCloser
	if req.Stdin != nil {
		// Our own pipe and copier: the process's exit must not wait for the caller to close its stdin.
		var err error
		if stdin, err = cmd.StdinPipe(); err != nil {
			return Result{}, fmt.Errorf("stdin: %w", err)
		}
	}
	if err := cmd.Start(); err != nil {
		return Result{}, fmt.Errorf("start %s: %w", r.Wrapper, err)
	}
	pgid := cmd.Process.Pid
	if stdin != nil {
		go func() {
			_, _ = io.Copy(stdin, req.Stdin)
			_ = stdin.Close()
		}()
	}
	exited := make(chan error, 1)
	go func() { exited <- waitExited(pgid) }()
	var observed error
	select {
	case observed = <-exited:
	case <-ctx.Done():
		_ = syscall.Kill(-pgid, syscall.SIGINT)
		select {
		case observed = <-exited:
		case <-time.After(KillGrace):
			_ = syscall.Kill(-pgid, syscall.SIGKILL)
			select {
			case observed = <-exited:
			case <-time.After(KillGrace):
				// The leader survives SIGKILL for now (uninterruptible sleep). The call answers, and the process stays
				// owned: when it does exit, its group is killed and it is reaped, never left as a zombie.
				go func() {
					if <-exited == nil {
						_ = syscall.Kill(-pgid, syscall.SIGKILL)
					}
					_ = cmd.Wait()
				}()
				return Result{Code: 137, Started: true}, errors.New("legacy process did not exit after SIGKILL")
			}
		}
	}
	// The leader is a zombie, so pgid still names this group: kill what the CLI left in it, then reap the leader. When
	// the exit could not be observed without reaping, the group is not signalled (its id may be free by then).
	if observed == nil {
		_ = syscall.Kill(-pgid, syscall.SIGKILL)
	}
	err := cmd.Wait()
	res := Result{Code: exitCode(cmd.ProcessState, err), Started: true}
	var ee *exec.ExitError
	if err != nil && !errors.As(err, &ee) {
		return res, fmt.Errorf("legacy I/O: %w", err)
	}
	return res, nil
}

// waitExited blocks until pid has exited, leaving it unreaped (waitid P_PID WEXITED|WNOWAIT). An error means the exit
// could not be observed that way (the caller then reaps without signalling the group).
func waitExited(pid int) error {
	const pPID, wExited, wNoWait = 1, 4, 0x01000000
	var info [128]byte
	for {
		_, _, e := syscall.Syscall6(syscall.SYS_WAITID, pPID, uintptr(pid), uintptr(unsafe.Pointer(&info[0])), //nolint:gosec // siginfo buffer
			wExited|wNoWait, 0, 0)
		if e == syscall.EINTR {
			continue
		}
		if e != 0 {
			return e
		}
		return nil
	}
}

// ErrNotCommitted is a call whose last admission or authorization check failed: nothing started.
var ErrNotCommitted = ports.ErrNotCommitted

func exitCode(ps *os.ProcessState, err error) int {
	if ps == nil {
		if err != nil {
			return 1
		}
		return 0
	}
	if ws, ok := ps.Sys().(syscall.WaitStatus); ok && ws.Signaled() {
		return 128 + int(ws.Signal())
	}
	return ps.ExitCode()
}

// Capture runs the wrapper once for an internal step of a Go verb (the core's own child: it carries CoreStepEnv), as account (the caller's account, "" for the service),
// and returns what it printed on stdout. An exit status other than 0 is an error, with the last of stderr in it.
func (r *Runner) Capture(ctx context.Context, argv []string, env map[string]string, account string) ([]byte, error) {
	return r.CaptureStdin(ctx, argv, env, account, nil)
}

// CaptureStdin is Capture for a step that reads its standard input (the launch secrets of an up).
func (r *Runner) CaptureStdin(ctx context.Context, argv []string, env map[string]string, account string, stdin io.Reader) ([]byte, error) {
	var out, errOut limited
	res, err := r.Run(ctx, &Request{Stdin: stdin, Stdout: &out, Stderr: &errOut, Env: env, Argv: argv, Account: account, Output: "json", Step: true})
	if err != nil {
		return out.buf, err
	}
	if res.Code != 0 {
		return out.buf, fmt.Errorf("exit %d: %s", res.Code, strings.TrimSpace(string(errOut.buf)))
	}
	return out.buf, nil
}

// limited keeps the first MiB of what is written to it and drops the rest.
type limited struct{ buf []byte }

func (l *limited) Write(p []byte) (int, error) {
	if room := 1<<20 - len(l.buf); room > 0 {
		l.buf = append(l.buf, p[:min(len(p), room)]...)
	}
	return len(p), nil
}

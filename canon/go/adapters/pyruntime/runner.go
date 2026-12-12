// Package pyruntime is the one adapter to the Python runtime: ports.Runtime over one typed request per call, and the process
// runner every call of the core into Python goes through. The runner runs a verb through the Python CLI, one process per call, as
// the account the core runs as: the kit's wrapper ($PREFIX/bin/frostline) with a fixed environment. It holds no policy: decode
// and authorization already ran in the service. It only builds the environment the Python CLI relies on and streams the
// process's I/O.
package pyruntime

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"maps"
	"os"
	"os/exec"
	"os/user"
	"path/filepath"
	"regexp"
	"slices"
	"sort"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unsafe"

	"frostline/adapters/ctrlchan"
	"frostline/internal/statelayout"
	"frostline/ports"
)

// KillGrace is how long a cancelled call has after SIGINT before its process group gets SIGKILL.
const KillGrace = 2 * time.Second

// SecurePath is the PATH the Python CLI runs with (Debian's and Ubuntu's secure_path), whatever the core's own PATH is.
const SecurePath = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

// CoreStepEnv is the variable only the core sets, on the steps it runs itself (Runner.Capture); a caller's value is dropped
// like FROSTLINE_CORE_IO_DIR. The CLI's core-only steps refuse to run without it.
const CoreStepEnv = "FROSTLINE_CORE_STEP"

// Runner runs the wrapper.
type Runner struct {
	// Channels receives the control channels a call's process returns (ctrlchan): every process gets a return socket at
	// fd 3 (ReturnEnv); nil gives none.
	Channels   *ctrlchan.Registry
	Knobs      map[string]string // the box limits its administrator set in the core's own environment: Knobs(os.Environ())
	Wrapper    string            // $PREFIX/bin/frostline (the Python CLI)
	Home       string            // FROSTLINE_HOME, the kit
	State      string            // FROSTLINE_STATE
	Account    string            // the account the core runs as
	UserHome   string            // its home
	RuntimeDir string            // /run/user/<uid>, the account's systemd --user manager
}

// ReturnEnv names the descriptor of a process's return socket (frostline_guard.RETURN_ENV); CtrlEnv a supervisor's
// channel. Only the core sets them.
const (
	ReturnEnv = "FROSTLINE_STEP_RETURN_FD"
	CtrlEnv   = "FROSTLINE_CTRL_FD"
)

// NewRunner is the runner of the account the process runs as: its name, its home and its runtime directory are the process's own
// (XDG_RUNTIME_DIR, else /run/user/UID). The core's box limits are read from its environment.
func NewRunner(wrapper, home, state string) (*Runner, error) {
	uid := os.Getuid()
	account, err := user.LookupId(strconv.Itoa(uid))
	if err != nil {
		return nil, fmt.Errorf("the core's account: %w", err)
	}
	userHome, err := os.UserHomeDir()
	if err != nil {
		return nil, fmt.Errorf("the core's home: %w", err)
	}
	runtimeDir := os.Getenv("XDG_RUNTIME_DIR")
	if runtimeDir == "" {
		runtimeDir = "/run/user/" + strconv.Itoa(uid)
	}
	return &Runner{Wrapper: wrapper, Home: home, State: state, Account: account.Username, UserHome: userHome, RuntimeDir: runtimeDir,
		Knobs: Knobs(os.Environ())}, nil
}

// Knobs picks the box limits out of an environment (os.Environ form): the variables the CLI reads from its environment and a
// caller may never send (service.never). The box's administrator sets them on the core's unit, and the core's steps carry them.
// Without this, an up's step, which runs in sudo's reset environment, read none of them (canary 11-30: typing at 8 devices ran
// against the default cap, then 5 per 8 CPUs).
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
	Stdin  io.Reader
	Stdout io.Writer
	Stderr io.Writer
	Env    map[string]string
	Commit func() error
	IODir  string
	Output string
	Argv   []string
	Cols   int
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
	return name == "FROSTLINE_GATED" || name == "FROSTLINE_CORE_IO_DIR" ||
		name == "FROSTLINE_CORE_NONDUMPABLE" || name == CoreStepEnv ||
		name == "FROSTLINE_STEP_WORKER" || name == "FROSTLINE_STEP_IO" || // the step's own (frostline_guard.py)
		name == ReturnEnv || name == CtrlEnv ||
		name == "FROSTLINE_DEVICE"
}

// Environ is the process environment: the account's fixed variables, the wrapper's, the caller's allowlisted variables and the output
// mode. A caller's FROSTLINE_GATED and FROSTLINE_CORE_IO_DIR are dropped.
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
		"PATH": SecurePath, "HOME": r.UserHome, "USER": r.Account, "LOGNAME": r.Account, "SHELL": "/bin/sh",
		"FROSTLINE_HOME": r.Home, "FROSTLINE_STATE": r.State, "XDG_RUNTIME_DIR": r.RuntimeDir,
	} {
		env[k] = v
	}
	if req.IODir != "" {
		env["FROSTLINE_CORE_IO_DIR"] = req.IODir
	}
	if r.Channels != nil {
		env[ReturnEnv] = "3" // the first extra file Run hands the process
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
	returns, err := r.returnSocket(cmd)
	if err != nil {
		return Result{}, err
	}
	if err = cmd.Start(); err != nil {
		returns.close()
		return Result{}, fmt.Errorf("start %s: %w", r.Wrapper, err)
	}
	returns.started()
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
					r.collect(ctx, returns, req)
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
	err = cmd.Wait()
	r.collect(ctx, returns, req)
	res := Result{Code: exitCode(cmd.ProcessState, err), Started: true}
	var ee *exec.ExitError
	if err != nil && !errors.As(err, &ee) {
		return res, fmt.Errorf("legacy I/O: %w", err)
	}
	return res, nil
}

// returnSocket is a call's return socket: the process's end is cmd's fd 3 (ReturnEnv), the core keeps the other.
type returnSocket struct {
	step *os.File
	core int
}

func (r *Runner) returnSocket(cmd *exec.Cmd) (*returnSocket, error) {
	if r.Channels == nil {
		return nil, nil //nolint:nilnil // no registry: no return socket
	}
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_SEQPACKET|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		return nil, fmt.Errorf("return socket: %w", err)
	}
	rs := &returnSocket{core: fds[0], step: os.NewFile(uintptr(fds[1]), "return-socket")}
	cmd.ExtraFiles = []*os.File{rs.step}
	return rs, nil
}

// started drops the core's copy of the process's end: only the process holds it.
func (rs *returnSocket) started() {
	if rs != nil {
		_ = rs.step.Close()
	}
}

// collect binds every channel the process returned (it has exited), closes the core's end and starts the warm-pool refill
// the process asked for, with the caller's environment: at most one, for the device the step itself served. A refill
// outlives the call: ctx's end does not end it.
func (r *Runner) collect(ctx context.Context, rs *returnSocket, req *Request) {
	if rs == nil {
		return
	}
	var refill []string
	r.Channels.ReadReturns(rs.core, func(body []byte) bool {
		argv, ok := refillArgv(body)
		if !ok || refill != nil || argv[1] != stepDevice(req.Argv) {
			return false
		}
		refill = argv
		return true
	})
	_ = syscall.Close(rs.core)
	if refill != nil {
		r.StartRefill(ctx, refill[1], refill[3], req.Env)
	}
}

// StartRefill starts device's warm-pool refill for token as the core's own step, with env; ctx's end does not end it.
func (r *Runner) StartRefill(ctx context.Context, device, token string, env map[string]string) {
	go r.refill(context.WithoutCancel(ctx), []string{"--device", device, "_pool-refill", token}, env)
}

// stepDevice is the device a step's words name (`--device NAME` before the verb), or "".
func stepDevice(argv []string) string {
	if i := slices.Index(argv, "--device"); i >= 0 && i+1 < len(argv) {
		return argv[i+1]
	}
	return ""
}

// RefillTimeout bounds a warm-pool refill the core runs for a down.
const RefillTimeout = 10 * time.Minute

var (
	refillToken  = regexp.MustCompile(`^[0-9a-f]{1,16}-[0-9a-f]{8}$`)
	refillDevice = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`)
)

// refillArgv reads {"refill":TOKEN,"device":NAME}, exactly as frostline_guard.request_refill writes it, into the refill
// step's words.
func refillArgv(body []byte) ([]string, bool) {
	var req struct {
		Refill string `json:"refill"`
		Device string `json:"device"`
	}
	dec := json.NewDecoder(bytes.NewReader(body))
	dec.DisallowUnknownFields()
	if dec.Decode(&req) != nil || dec.More() || !refillToken.MatchString(req.Refill) || !refillDevice.MatchString(req.Device) ||
		req.Device == "auto" {
		return nil, false
	}
	return []string{"--device", req.Device, "_pool-refill", req.Refill}, true
}

// refill runs a down's warm-pool refill as the core's own step, after the down has ended (the Python down's request, or the
// core's own stop tail): like every process the core
// runs it gets a return socket, so the standby supervisor it starts returns its control channel to the core. The
// refill decides under the pool locks itself and writes its own log (frostline_warm_pool._pool_refill).
func (r *Runner) refill(ctx context.Context, argv []string, env map[string]string) {
	ctx, cancel := context.WithTimeout(ctx, RefillTimeout)
	defer cancel()
	_, _ = r.Run(ctx, &Request{Env: env, Argv: argv, Output: "json", Step: true})
}

func (rs *returnSocket) close() {
	if rs != nil {
		_ = rs.step.Close()
		_ = syscall.Close(rs.core)
	}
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

// Capture runs the wrapper once for an internal step of a Go verb (the core's own child: it carries CoreStepEnv) and returns what it
// printed on stdout. An exit status other than 0 is an error, with the last of stderr in it.
func (r *Runner) Capture(ctx context.Context, argv []string, env map[string]string) ([]byte, error) {
	return r.CaptureStdin(ctx, argv, env, nil)
}

// CaptureStdin is Capture for a step that reads its standard input (the launch secrets of an up).
func (r *Runner) CaptureStdin(ctx context.Context, argv []string, env map[string]string, stdin io.Reader) ([]byte, error) {
	var out, errOut limited
	res, err := r.Run(ctx, &Request{Stdin: stdin, Stdout: &out, Stderr: &errOut, Env: env, Argv: argv, Output: "json", Step: true})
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

// BackgroundLog is where a detached job's output goes, under the account's agent folder: the log the shared-cache worker's own
// detached builds append to (frostline_core._cache_spawn).
const BackgroundLog = "bgcache.log"

// Detach starts the wrapper for a job the core does not wait for (ports.RuntimeJobs): its own session (setsid, so no signal of
// the core's group reaches it), stdin /dev/null, stdout and stderr appended to the background log, the environment Environ
// builds for a caller's call (not a core step: a job runs no core-only step). It answers once the process runs; a goroutine reaps
// it and closes Exited. It stays in the core's cgroup, as the jobs the runtime started itself always did: the core's unit stops
// its main process only (KillMode=process), so a core restart leaves a running job alone.
func (r *Runner) Detach(ctx context.Context, argv []string, env map[string]string) (ports.Started, error) {
	if err := ctx.Err(); err != nil {
		return ports.Started{}, fmt.Errorf("not started: %w", err)
	}
	agent := statelayout.AgentRoot(r.State)
	if err := os.MkdirAll(agent, 0o700); err != nil {
		return ports.Started{}, fmt.Errorf("the background log's folder: %w", err)
	}
	log, err := os.OpenFile(filepath.Join(agent, BackgroundLog), os.O_WRONLY|os.O_APPEND|os.O_CREATE|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0o600) //nolint:gosec // the account's own state
	if err != nil {
		return ports.Started{}, fmt.Errorf("the background log: %w", err)
	}
	defer func() { _ = log.Close() }()      // the child has its own copy once it runs
	cmd := exec.Command(r.Wrapper, argv...) //nolint:gosec,noctx // the kit's own wrapper; ctx bounds the start only, never the job
	cmd.Env = r.Environ(&Request{Env: env, Output: "json"})
	cmd.Dir = "/"
	cmd.Stdout, cmd.Stderr = log, log
	cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
	if err := cmd.Start(); err != nil {
		return ports.Started{}, fmt.Errorf("start %s: %w", r.Wrapper, err)
	}
	exited := make(chan struct{})
	go func() {
		_ = cmd.Wait() // the job's exit status is its own to log; the core only needs it reaped
		close(exited)
	}()
	return ports.Started{PID: cmd.Process.Pid, Exited: exited}, nil
}

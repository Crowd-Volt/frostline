// Package pyruntime is the one adapter to the Python runtime: ports.Runtime over one typed request per call, and the process
// runner every call of the core into Python goes through. The runner runs a verb through the Python CLI, one process per call, as
// the account the core runs as: the kit's wrapper ($PREFIX/bin/frostline) with a fixed environment. It holds no policy: decode
// and authorization already ran in the service. It only builds the environment the Python CLI relies on and streams the
// process's I/O.
package pyruntime

import (
	"context"
	"errors"
	"fmt"
	"io"
	"maps"
	"os"
	"os/exec"
	"os/user"
	"path/filepath"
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
	ahead      aheadSteps        // the steps that stand ready (Prepare)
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
	names := []string{"FROSTLINE_MAX_DEVICES", "FROSTLINE_MIN_FREE_GB", "FROSTLINE_CPUS",
		"FROSTLINE_GC_AUTO", "FROSTLINE_GC_PIN", "FROSTLINE_RUNS_MAX_GB", "FROSTLINE_RUNS_MAX_AGE_H"}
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
		name == "FROSTLINE_STEP_WORKER" || name == "FROSTLINE_STEP_IO" || name == AheadEnv || // the step's own (frostline_guard.py)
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

// Run starts the wrapper in its own process group and waits; a step that stands ready for the same words (Prepare) is taken in
// place of a new process. Nothing starts when ctx has already ended. When ctx ends,
// the group gets SIGINT, then SIGKILL after KillGrace. The group leader is observed exiting without being reaped
// (waitid WNOWAIT), the whole group is then killed while the leader still holds its id (so the id cannot have been
// reused), and only then is the leader reaped: no process of the call outlives it in its group.
func (r *Runner) Run(ctx context.Context, req *Request) (Result, error) {
	if err := ctx.Err(); err != nil {
		return Result{}, fmt.Errorf("not started: %w", err)
	}
	if req.Commit != nil {
		if err := req.Commit(); err != nil {
			return Result{}, fmt.Errorf("%w: %w", ErrNotCommitted, err)
		}
	}
	if err := ctx.Err(); err != nil { // as close to the spawn as it can be
		return Result{}, fmt.Errorf("not started: %w", err)
	}
	if req.Stdin != nil {
		if p := r.takeAhead(req.Argv, r.aheadEnviron(req)); p != nil { //nolint:contextcheck // one that is sent away ends in its own time, whatever becomes of this call
			p.out.give(req.Stdout)
			p.errs.give(req.Stderr)
			p.feed(req.Stdin)
			return r.untilExit(ctx, p)
		}
	}
	p, err := r.start(req, r.Environ(req), req.Stdout, req.Stderr, req.Stdin != nil)
	if err != nil {
		return Result{}, err
	}
	if req.Stdin != nil {
		p.feed(req.Stdin)
	}
	return r.untilExit(ctx, p)
}

// process is one started process of the wrapper.
type process struct {
	cmd     *exec.Cmd
	stdin   io.WriteCloser // nil: it has none
	returns *returnSocket
	exited  chan error // waitExited's answer
	out     *later     // of a step that stands ready (Prepare), else nil
	errs    *later
}

// feed copies the call's standard input: our own pipe and copier, as the process's exit must not wait for the caller to close it.
func (p *process) feed(from io.Reader) {
	go func() {
		_, _ = io.Copy(p.stdin, from)
		_ = p.stdin.Close()
	}()
}

func (r *Runner) start(req *Request, environ []string, stdout, stderr io.Writer, stdin bool) (*process, error) {
	cmd := exec.Command(r.Wrapper, req.Argv...) //nolint:gosec,noctx // the kit's own wrapper; cancellation is the group signal of untilExit
	cmd.Env = environ
	cmd.Dir = "/"
	cmd.Stdout, cmd.Stderr = stdout, stderr
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	cmd.WaitDelay = KillGrace
	p := &process{cmd: cmd, exited: make(chan error, 1)}
	var err error
	if stdin {
		if p.stdin, err = cmd.StdinPipe(); err != nil {
			return nil, fmt.Errorf("stdin: %w", err)
		}
	}
	if p.returns, err = r.returnSocket(cmd); err != nil {
		return nil, err
	}
	if err = cmd.Start(); err != nil {
		p.returns.close()
		return nil, fmt.Errorf("start %s: %w", r.Wrapper, err)
	}
	p.returns.started()
	r.receive(p.returns)
	go func() { p.exited <- waitExited(cmd.Process.Pid) }()
	return p, nil
}

// untilExit is the rest of Run: until p has ended, or ctx has.
func (r *Runner) untilExit(ctx context.Context, p *process) (Result, error) {
	cmd, returns, pgid := p.cmd, p.returns, p.cmd.Process.Pid
	var observed error
	select {
	case observed = <-p.exited:
	case <-ctx.Done():
		_ = syscall.Kill(-pgid, syscall.SIGINT)
		select {
		case observed = <-p.exited:
		case <-time.After(KillGrace):
			_ = syscall.Kill(-pgid, syscall.SIGKILL)
			select {
			case observed = <-p.exited:
			case <-time.After(KillGrace):
				// The leader survives SIGKILL for now (uninterruptible sleep). The call answers, and the process stays
				// owned: when it does exit, its group is killed and it is reaped, never left as a zombie.
				go func() {
					if <-p.exited == nil {
						_ = syscall.Kill(-pgid, syscall.SIGKILL)
					}
					_ = cmd.Wait()
					r.collect(returns)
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
	r.collect(returns)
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
	core *os.File
	read chan struct{} // closed when receive reads no more
}

func (r *Runner) returnSocket(cmd *exec.Cmd) (*returnSocket, error) {
	if r.Channels == nil {
		return nil, nil //nolint:nilnil // no registry: no return socket
	}
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_SEQPACKET|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		return nil, fmt.Errorf("return socket: %w", err)
	}
	_ = syscall.SetNonblock(fds[0], true) // os.NewFile then waits for it without a thread, and a deadline ends the wait
	rs := &returnSocket{core: os.NewFile(uintptr(fds[0]), "return-socket"), step: os.NewFile(uintptr(fds[1]), "return-socket"),
		read: make(chan struct{})}
	cmd.ExtraFiles = []*os.File{rs.step}
	return rs, nil
}

// started drops the core's copy of the process's end: only the process holds it.
func (rs *returnSocket) started() {
	if rs != nil {
		_ = rs.step.Close()
	}
}

// receive binds each channel when the process returns it. A test's process runs as long as its phone does: a channel bound only
// at its exit would leave the phone out of every command's reach for the whole test.
func (r *Runner) receive(rs *returnSocket) {
	if rs == nil {
		return
	}
	go func() {
		defer close(rs.read)
		r.readReturns(rs, false)
	}()
}

// collect binds what the process returned last (it has exited) and closes the core's end.
func (r *Runner) collect(rs *returnSocket) {
	if rs == nil {
		return
	}
	_ = rs.core.SetReadDeadline(time.Unix(1, 0)) // receive ends
	<-rs.read
	_ = rs.core.SetReadDeadline(time.Time{})
	r.readReturns(rs, true)
	_ = rs.core.Close()
}

// readReturns reads the return socket once, or again each time something arrives until its deadline.
func (r *Runner) readReturns(rs *returnSocket, once bool) {
	conn, err := rs.core.SyscallConn()
	if err != nil {
		return
	}
	_ = conn.Read(func(fd uintptr) bool {
		r.Channels.ReadReturns(int(fd)) //nolint:gosec // a descriptor
		return once
	})
}

// StartRefill starts device's warm-pool refill for token as the core's own step, with env; ctx's end does not end it.
func (r *Runner) StartRefill(ctx context.Context, device, token string, env map[string]string) {
	go r.refill(context.WithoutCancel(ctx), []string{"--device", device, "_pool-refill", token}, env)
}

// RefillTimeout bounds a warm-pool refill the core runs for a down.
const RefillTimeout = 10 * time.Minute

// refill runs a down's warm-pool refill as the core's own step, after the down has ended (the core's own stop tail asked for
// it, hostfacts requestRefill): like every process the core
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
		_ = rs.core.Close()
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
	return r.CaptureStdin(ctx, argv, env, nil, nil)
}

// CaptureStdin is Capture for a step that reads its standard input (the launch secrets of an up). say, when given, is told each
// line the step says to the person who waits, as it says it (sayer).
func (r *Runner) CaptureStdin(ctx context.Context, argv []string, env map[string]string, stdin io.Reader, say func(line string)) ([]byte, error) {
	var out, errOut limited
	stderr := io.Writer(&errOut)
	if say != nil {
		stderr = io.MultiWriter(&errOut, &sayer{say: say})
	}
	res, err := r.Run(ctx, &Request{Stdin: stdin, Stdout: &out, Stderr: stderr, Env: env, Argv: argv, Output: "json", Step: true})
	if err != nil {
		return out.buf, err
	}
	if res.Code != 0 {
		return out.buf, fmt.Errorf("exit %d: %s", res.Code, strings.TrimSpace(string(errOut.buf)))
	}
	return out.buf, nil
}

// saidPrefix starts a line on a launch step's standard error that is meant for the person who waits. The rest of it (a library's
// warning, a traceback) is only for the failure that quotes it.
const saidPrefix = "frostline up: "

// sayer passes on the lines that start with saidPrefix, each once it is whole; one longer than a page is dropped.
type sayer struct {
	say  func(line string)
	line []byte
}

func (s *sayer) Write(p []byte) (int, error) {
	for _, b := range p {
		if b != '\n' {
			if len(s.line) <= 4096 {
				s.line = append(s.line, b)
			}
			continue
		}
		if line := string(s.line); len(line) <= 4096 && strings.HasPrefix(line, saidPrefix) {
			s.say(line)
		}
		s.line = s.line[:0]
	}
	return len(p), nil
}

// limited keeps the first MiB of what is written to it and drops the rest.
type limited struct{ buf []byte }

func (l *limited) Write(p []byte) (int, error) {
	if room := 1<<20 - len(l.buf); room > 0 {
		l.buf = append(l.buf, p[:min(len(p), room)]...)
	}
	return len(p), nil
}

// JobLog is where a detached job's output goes, under the account's agent folder. It is not bgcache.log, the log the
// shared-cache worker a job starts appends to (frostline_core._cache_spawn): the core marks a job as one of its processes, the
// job's own files are then the files no worker it starts may hold (frostline_guard.worker_problem), and a job whose output was
// bgcache.log had every worker refused, "fd 1 is one of the step's own files" (lab 5, 12-15: 354 refusals after `down`).
const JobLog = "bgjobs.log"

// Detach starts the wrapper for a job the core does not wait for (ports.RuntimeJobs): its own session (setsid, so no signal of
// the core's group reaches it), stdin /dev/null, stdout and stderr appended to the job log (JobLog), the environment Environ
// builds for a caller's call (not a core step: a job runs no core-only step). It answers once the process runs; a goroutine reaps
// it and closes Exited. It stays in the core's cgroup, as the jobs the runtime started itself always did: the core's unit stops
// its main process only (KillMode=process), so a core restart leaves a running job alone.
func (r *Runner) Detach(ctx context.Context, argv []string, env map[string]string) (ports.Started, error) {
	if err := ctx.Err(); err != nil {
		return ports.Started{}, fmt.Errorf("not started: %w", err)
	}
	agent := statelayout.AgentRoot(r.State)
	if err := os.MkdirAll(agent, 0o700); err != nil {
		return ports.Started{}, fmt.Errorf("the job log's folder: %w", err)
	}
	log, err := os.OpenFile(filepath.Join(agent, JobLog), os.O_WRONLY|os.O_APPEND|os.O_CREATE|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0o600) //nolint:gosec // the account's own state
	if err != nil {
		return ports.Started{}, fmt.Errorf("the job log: %w", err)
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

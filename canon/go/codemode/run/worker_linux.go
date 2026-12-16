//go:build linux

// Package run runs a Code Mode script in a contained goru worker (stack/tools/goru-worker) and answers the worker's device
// calls. It replaces frostline_run.py's run_script and its broker.
package run

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	"golang.org/x/sys/unix"

	"frostline/internal/sampler"
)

// The launcher's tools, by absolute path: nothing is looked up in the caller's PATH.
const (
	systemdRun = "/usr/bin/systemd-run"
	prlimit    = "/usr/bin/prlimit"
	setpriv    = "/usr/bin/setpriv"
	envTool    = "/usr/bin/env"
)

// The aggregate limits of a worker's systemd user scope (frostline_run.py SCOPE_*), checked on the scope itself before a run
// starts in it: a user manager that does not enforce them refuses every run (there is no unlimited guest).
const (
	scopeMemoryMax = 1 << 30
	scopeTasksMax  = 64
	scopeCPUQuota  = 100 // percent of one CPU
)

const (
	// LifeMS bounds a worker's whole life: a warm worker waits for its run, then runs at most RunMS (goru-worker maxLifeMS).
	LifeMS = 1_800_000
	// RunMS bounds one run's wall time.
	RunMS = 600_000
	// CPUSeconds is a worker's hard CPU rlimit, the QuickJS compile or cache load included.
	CPUSeconds = 30
	// launchOutput is the worker's output cap at launch; a run's boot frame may lower it.
	launchOutput = 20000
	// scopeWait bounds the wait for systemd to put a just-started worker in its scope.
	scopeWait = 5 * time.Second
	// maxBoot bounds the boot frame (the goru worker reads at most 8 x 64 KiB).
	maxBoot = 8 * 64 << 10
)

// GuestOps are the operations the worker forwards to the broker (frostline_run.py GUEST_OPS).
var GuestOps = []string{"device", "group", "record", "tree", "rows", "artifacts", "search", "uncaught", "clock", "each"} //nolint:gochecknoglobals // a constant list

// goruEnv is the worker's whole environment (env -i).
var goruEnv = []string{"GOMAXPROCS=2", "GOMEMLIMIT=384MiB", "GODEBUG=containermaxprocs=0,updatemaxprocs=0"} //nolint:gochecknoglobals // a constant list

var (
	digest = regexp.MustCompile(`^[0-9a-f]{64}$`)
	// ErrUnavailable is a worker that could not be started contained: the run answers sandbox-unavailable.
	ErrUnavailable = errors.New("sandbox-unavailable")
)

// Worker is one started goru worker: contained, its QuickJS compiled and its prelude evaluated, blocked on its boot frame until
// Send sends one.
type Worker struct {
	started time.Time
	warm    chan error // the prelude frame's write, once it is done
	prelude string
	conn    *net.UnixConn // the broker's end of the worker's private socket
	command *exec.Cmd
	stdout  *capped
	stderr  *capped
	exited  chan struct{}
	waitErr error
	unit    string
	booted  bool
	mu      sync.Mutex
}

// Start launches a worker from the kit's frostline-goru, verified against its pin, in a fresh systemd user scope with the run
// limits: prlimit (CPU), setpriv (no_new_privs, SIGKILL when this process dies), env -i, then the verified descriptor itself.
// The worker's first frame is the prelude (codemode.KitPrelude): it evaluates it once contained, before its run is known.
func Start(goru, prelude string) (*Worker, error) {
	for _, tool := range []string{systemdRun, prlimit, setpriv, envTool} {
		if unix.Access(tool, unix.X_OK) != nil {
			return nil, fmt.Errorf("%w: %s not found: the worker launcher needs systemd, util-linux and coreutils", ErrUnavailable, tool)
		}
	}
	binary, err := verified(goru)
	if err != nil {
		return nil, fmt.Errorf("%w: %w", ErrUnavailable, err)
	}
	defer func() { _ = binary.Close() }() // the child holds its own copy
	var name [6]byte
	if _, err = rand.Read(name[:]); err != nil {
		return nil, fmt.Errorf("%w: name the scope: %w", ErrUnavailable, err)
	}
	unit := "frostline-run-r-" + hex.EncodeToString(name[:])
	pair, err := unix.Socketpair(unix.AF_UNIX, unix.SOCK_STREAM|unix.SOCK_CLOEXEC, 0)
	if err != nil {
		return nil, fmt.Errorf("%w: socket: %w", ErrUnavailable, err)
	}
	mine, theirs := os.NewFile(uintptr(pair[0]), "broker"), os.NewFile(uintptr(pair[1]), "worker")
	defer func() { _ = theirs.Close() }()
	// the worker outlives this call (a warm pool keeps it): its own Kill ends it, not a context
	command := exec.Command(systemdRun, argv(unit)...) //nolint:noctx,gosec // fixed tools and options, the verified worker; it outlives this call
	command.Stdin = theirs
	command.ExtraFiles = []*os.File{binary} // descriptor 3: /proc/self/fd/3 in the chain
	command.Dir = "/"
	command.Env = userBus() // systemd-run's own: env -i gives the worker none of it
	command.SysProcAttr = &syscall.SysProcAttr{Setpgid: true, Pdeathsig: syscall.SIGKILL}
	w := &Worker{unit: unit, command: command, stdout: &capped{limit: launchOutput + 1}, stderr: &capped{limit: launchOutput}, exited: make(chan struct{}),
		warm: make(chan error, 1), prelude: prelude}
	command.Stdout, command.Stderr = w.stdout, w.stderr
	err = workerSpawner.spawn(command.Start) // one long-lived thread with its own umask 077: Pdeathsig follows the forking thread
	if err != nil {
		_ = mine.Close()
		return nil, fmt.Errorf("%w: start the worker: %w", ErrUnavailable, err)
	}
	w.started = time.Now()
	conn, err := net.FileConn(mine)
	_ = mine.Close()
	if err != nil {
		w.Kill()
		return nil, fmt.Errorf("%w: %w", ErrUnavailable, err)
	}
	w.conn, _ = conn.(*net.UnixConn)
	go func() {
		w.waitErr = command.Wait()
		close(w.exited)
	}()
	go func() { w.warm <- writeFrame(w.conn, warmFrame{Prelude: prelude, Protocol: protocol}, maxBoot) }() // the worker reads it once contained
	return w, nil
}

// warmFrame is a worker's first frame: the prelude it evaluates while it waits for its run, and the frame protocol.
type warmFrame struct {
	Prelude  string `json:"prelude"`
	Protocol int    `json:"protocol"`
}

// protocol is the Code Mode frame protocol (warmFrame, Boot). It is the worker's own constant (canon/stack/tools/goru-worker
// main.go, held equal by TestTheCLIAndTheWorkerSpeakOneProtocol): the worker ships in the kit and the host in the CLI, so the
// host names its protocol and a worker of another refuses the run plainly.
const protocol = 2

// Prelude is the prelude the worker was started with.
func (w *Worker) Prelude() string { return w.prelude }

// userBus is the caller's user manager's address, all of the caller's environment systemd-run --user is given: without it the
// launcher cannot reach the manager ("Failed to connect to bus").
func userBus() []string {
	env := []string{}
	for _, name := range []string{"XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"} {
		if value, set := os.LookupEnv(name); set {
			env = append(env, name+"="+value)
		}
	}
	if _, set := os.LookupEnv("XDG_RUNTIME_DIR"); !set {
		env = append(env, "XDG_RUNTIME_DIR=/run/user/"+strconv.Itoa(os.Getuid()))
	}
	return env
}

// argv is systemd-run's argument list for a worker in scope unit.
func argv(unit string) []string {
	args := []string{"--user", "--scope", "--quiet", "--collect", "--slice=app.slice", "--unit", unit}
	for _, property := range scopeProperties() {
		args = append(args, "-p", property)
	}
	args = append(args, "-p", fmt.Sprintf("RuntimeMaxSec=%dms", LifeMS+60_000), "-p", "KillSignal=SIGKILL", "--",
		prlimit, fmt.Sprintf("--cpu=%d:%d", CPUSeconds, CPUSeconds), "--",
		setpriv, "--no-new-privs", "--pdeathsig", "KILL", "--", envTool, "-i")
	args = append(args, goruEnv...)
	args = append(args, "/proc/self/fd/3", "run", strconv.Itoa(LifeMS), strconv.Itoa(CPUSeconds), strconv.Itoa(launchOutput))
	return append(args, GuestOps...)
}

func scopeProperties() []string {
	return []string{fmt.Sprintf("MemoryMax=%d", scopeMemoryMax), "MemorySwapMax=0", fmt.Sprintf("TasksMax=%d", scopeTasksMax),
		fmt.Sprintf("CPUQuota=%d%%", scopeCPUQuota), "OOMPolicy=kill"}
}

// verified opens the worker and checks the very file it will execute against the kit's pin (frostline-goru.sha256).
func verified(goru string) (file *os.File, err error) {
	pin, err := readPin(goru + ".sha256")
	if err != nil {
		return nil, errors.New("frostline-goru digest pin is unavailable")
	}
	want := strings.TrimSpace(string(pin))
	if !digest.MatchString(want) {
		return nil, errors.New("frostline-goru digest pin is invalid")
	}
	file, err = os.OpenFile(goru, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0) // #nosec G304 -- the kit's worker
	if err != nil {
		return nil, fmt.Errorf("frostline-goru: %w", err)
	}
	defer func() {
		if err != nil {
			_ = file.Close()
			file = nil
		}
	}()
	before, err := file.Stat()
	if err != nil {
		return file, err
	}
	if !before.Mode().IsRegular() || before.Mode().Perm()&0o111 == 0 {
		return file, errors.New("frostline-goru must be a regular executable")
	}
	identity, settled := identityOf(before)
	settled = settled && sealedWorker(goru, before)
	if settled && vouched.has(identity, want) {
		return file, nil
	}
	hashes.Add(1)
	sum := sha256.New()
	if _, err = io.Copy(sum, file); err != nil {
		return file, err
	}
	after, err := file.Stat()
	if err != nil {
		return file, err
	}
	if hex.EncodeToString(sum.Sum(nil)) != want || changed(before, after) {
		return file, errors.New("frostline-goru digest does not match the kit pin")
	}
	if settled {
		vouched.set(identity, want)
	}
	return file, nil
}

// A worker start hashed the whole 20 MB worker (about 13 ms of CPU on a lab, each of a pool's starts). verified hashes a file
// once: the same file under the same pin is not hashed again. The same file is the same device, inode, size, and modification
// and status change times. Those do not bound who may change it: a write through a mapping made before the hash moves none of
// them. What bounds the cache is ownership: only a worker that root owns, in folders root owns, none of them
// writable by group or other (as install.sh leaves the kit), is vouched for; any other worker is hashed on every start, as is a
// file changed in the last second, so a write in the same filesystem timestamp tick as a hash cannot hide.
type fileIdentity struct {
	device, inode uint64
	size          int64
	modified      syscall.Timespec
	changed       syscall.Timespec
}

// settledFor is how long a file must be unchanged before its hash is kept.
var settledFor = time.Second //nolint:gochecknoglobals // a test shortens it

// hashes counts the worker hashes verified computed (tests read it).
var hashes atomic.Int64 //nolint:gochecknoglobals // a counter tests read

func identityOf(info os.FileInfo) (fileIdentity, bool) {
	st, ok := info.Sys().(*syscall.Stat_t)
	if !ok {
		return fileIdentity{}, false
	}
	id := fileIdentity{device: st.Dev, inode: st.Ino, size: st.Size, modified: st.Mtim, changed: st.Ctim}
	return id, time.Since(time.Unix(st.Ctim.Unix())) > settledFor && time.Since(time.Unix(st.Mtim.Unix())) > settledFor
}

// sealedOwner must own the worker and every folder above it for its hash to be kept: root.
const sealedOwner = 0

// sealedWorker reports a worker that only root can change: the file at path (which info, the opened file's stat, must still
// be), every folder above its real path, and the file itself are owned by root and not writable by group or other.
var sealedWorker = func(path string, info os.FileInfo) bool { //nolint:gochecknoglobals // a test vouches for its own files
	opened, ok := info.Sys().(*syscall.Stat_t)
	if !ok || !rootOnly(opened) {
		return false
	}
	path, err := filepath.Abs(path)
	if err == nil {
		path, err = filepath.EvalSymlinks(path)
	}
	if err != nil {
		return false
	}
	if found, err := os.Lstat(path); err != nil || !os.SameFile(found, info) {
		return false
	}
	return sealedFolders(filepath.Dir(path))
}

// sealedFolders reports a real path (no symlink in it) whose folders, dir and every one above it, are root's alone.
func sealedFolders(dir string) bool {
	for ; ; dir = filepath.Dir(dir) {
		folder, err := os.Lstat(dir)
		if err != nil || !folder.IsDir() {
			return false
		}
		if st, ok := folder.Sys().(*syscall.Stat_t); !ok || !rootOnly(st) {
			return false
		}
		if dir == filepath.Dir(dir) {
			return true
		}
	}
}

func rootOnly(st *syscall.Stat_t) bool { return st.Uid == sealedOwner && st.Mode&0o022 == 0 }

// vouched is the last worker file verified against its pin.
var vouched = &vouchedFile{} //nolint:gochecknoglobals // one per process: every pool and run starts the same kit's worker

type vouchedFile struct {
	pin      string
	identity fileIdentity
	mu       sync.Mutex
}

func (v *vouchedFile) has(identity fileIdentity, pin string) bool {
	v.mu.Lock()
	defer v.mu.Unlock()
	return v.pin != "" && v.pin == pin && v.identity == identity
}

func (v *vouchedFile) set(identity fileIdentity, pin string) {
	v.mu.Lock()
	defer v.mu.Unlock()
	v.identity, v.pin = identity, pin
}

// changed reports a file that changed between two stats of it: its size, its modification time or its status change time
// (frostline_run.py compared st_size, st_mtime_ns and st_ctime_ns: a write that restores the mtime still moves the ctime).
func changed(before, after os.FileInfo) bool {
	if before.Size() != after.Size() || !before.ModTime().Equal(after.ModTime()) {
		return true
	}
	was, wasStat := before.Sys().(*syscall.Stat_t)
	now, nowStat := after.Sys().(*syscall.Stat_t)
	return !wasStat || !nowStat || was.Ctim != now.Ctim
}

// readPin reads the kit's pin itself, never through a link (a pin elsewhere would vouch for any worker).
func readPin(path string) ([]byte, error) {
	pin, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0) // #nosec G304 -- the kit's own pin
	if err != nil {
		return nil, err
	}
	defer func() { _ = pin.Close() }()
	return io.ReadAll(io.LimitReader(pin, 256))
}

// Contained says whether the worker is still waiting for its run in a scope that enforces the run limits. It is asked right
// before the boot frame: a scope whose limits did not take refuses the run.
func (w *Worker) Contained(ctx context.Context) error {
	select {
	case <-w.exited:
		return fmt.Errorf("%w: the worker ended before its run: %s", ErrUnavailable, w.said())
	default:
	}
	folder := scopeFolder(os.Getuid(), w.unit)
	ctx, cancel := context.WithTimeout(ctx, scopeWait)
	defer cancel()
	var problem error
	err := sampler.Until(ctx, sampler.Retry, 5*time.Millisecond, func(context.Context) (bool, error) {
		problem = checkScope(folder, w.command.Process.Pid)
		return problem == nil, nil
	})
	if err != nil {
		return fmt.Errorf("%w: systemd user scope: %w", ErrUnavailable, problem)
	}
	return nil
}

// scopeFolder is the cgroup of a worker's scope: systemd-run --user --slice=app.slice puts it in the account's user manager.
func scopeFolder(uid int, unit string) string {
	id := strconv.Itoa(uid)
	return "/sys/fs/cgroup/user.slice/" + filepath.Join("user-"+id+".slice", "user@"+id+".service", "app.slice", unit+".scope")
}

// checkScope reads the scope's limits back and that it holds the worker.
func checkScope(folder string, pid int) error {
	want := map[string]string{
		"memory.max": strconv.Itoa(scopeMemoryMax), "memory.swap.max": "0", "pids.max": strconv.Itoa(scopeTasksMax),
		"cpu.max": fmt.Sprintf("%d 100000", scopeCPUQuota*1000),
	}
	for name, value := range want {
		got, err := os.ReadFile(filepath.Join(folder, name)) // #nosec G304 -- the account's own scope's cgroup files
		if err != nil {
			return fmt.Errorf("the scope's %s: %w (the user manager has no cgroup v2 delegation for it)", name, err)
		}
		if strings.TrimSpace(string(got)) != value {
			return fmt.Errorf("the scope did not enforce %s (the user manager has no cgroup v2 delegation for it)", name)
		}
	}
	procs, err := os.ReadFile(filepath.Join(folder, "cgroup.procs")) // #nosec G304 -- the account's own scope's cgroup files
	if err != nil {
		return err
	}
	for _, line := range strings.Fields(string(procs)) {
		if line == strconv.Itoa(pid) {
			return nil
		}
	}
	return errors.New("the worker is not in its scope")
}

// Boot is the boot frame: the guest body, the language, the run's start (the origin of the script's clock), and the run's own
// wall time and output cap.
type Boot struct {
	Script   string `json:"script"`
	Lang     string `json:"lang"`
	OriginMS int64  `json:"origin_ms"`
	WallMS   int    `json:"wall_ms"`
	Output   int    `json:"out_bytes"`
}

// Send starts the run: the boot frame, once, after the prelude frame.
func (w *Worker) Send(boot *Boot) error {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.booted {
		return errors.New("the worker already ran")
	}
	w.booted = true
	if err := <-w.warm; err != nil {
		return err
	}
	return writeFrame(w.conn, boot, maxBoot)
}

// Conn is the broker's end of the worker's socket.
func (w *Worker) Conn() *net.UnixConn { return w.conn }

// Exited is closed when the worker process has ended.
func (w *Worker) Exited() <-chan struct{} { return w.exited }

// Age is how long the worker has lived.
func (w *Worker) Age() time.Duration { return time.Since(w.started) }

// Result is the worker's exit status (-1 for a signal) and its capped stdout and stderr, once it has ended.
func (w *Worker) Result() (status int, stdout []byte, truncated bool, stderr []byte) {
	<-w.exited
	status = w.command.ProcessState.ExitCode()
	if ws, ok := w.command.ProcessState.Sys().(syscall.WaitStatus); ok && ws.Signaled() {
		status = -int(ws.Signal())
	}
	return status, w.stdout.bytes(), w.stdout.over, w.stderr.bytes()
}

// Kill ends the worker (its process group: the worker starts no process) and closes the broker's end.
func (w *Worker) Kill() {
	if w.command != nil && w.command.Process != nil {
		_ = syscall.Kill(-w.command.Process.Pid, syscall.SIGKILL)
	}
	if w.conn != nil {
		_ = w.conn.Close()
	}
}

func (w *Worker) said() string {
	return strings.TrimSpace(string(w.stderr.bytes()))
}

// writeFrame writes one length-prefixed JSON frame of at most limit bytes.
func writeFrame(conn io.Writer, value any, limit int) error {
	body, err := json.Marshal(value)
	if err != nil {
		return err
	}
	if len(body) > limit {
		return errors.New("broker frame exceeds byte limit")
	}
	frame := binary.BigEndian.AppendUint32(make([]byte, 0, 4+len(body)), uint32(len(body))) // #nosec G115 -- bounded above
	_, err = conn.Write(append(frame, body...))
	return err
}

// readFrame reads one length-prefixed frame of at most limit bytes.
func readFrame(conn io.Reader, limit uint32) ([]byte, error) {
	var size uint32
	if err := binary.Read(conn, binary.BigEndian, &size); err != nil {
		return nil, err
	}
	if size > limit {
		return nil, errors.New("broker frame exceeds byte limit")
	}
	body := make([]byte, size)
	_, err := io.ReadFull(conn, body)
	if errors.Is(err, io.EOF) { // a stream that ends after a header ended inside its frame, not between frames
		err = io.ErrUnexpectedEOF
	}
	return body, err
}

// capped keeps the first limit bytes written and drops the rest, saying so.
type capped struct {
	kept  []byte
	limit int
	over  bool
	mu    sync.Mutex
}

func (c *capped) Write(p []byte) (int, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	n := len(p) // all of it is taken: a short write would end the copy
	room := c.limit - len(c.kept)
	if len(p) > room {
		c.over = true
		p = p[:max(room, 0)]
	}
	c.kept = append(c.kept, p...)
	return n, nil
}

func (c *capped) bytes() []byte {
	c.mu.Lock()
	defer c.mu.Unlock()
	return append([]byte(nil), c.kept...)
}

//go:build linux

package serve

import (
	"bufio"
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
	"unsafe"

	"frostline/api/local"
	clilocal "frostline/cli/local"
)

// brokerFrameMax bounds one output frame from the broker.
const brokerFrameMax = 64 << 10

// Broker is a member's forward broker (frostline-forward-broker.service, a user unit of the member): the one place a served
// `forward agent` is started from. Serve execs nothing, so the member's own forward agent runs here. The broker accepts only its own
// member's serve: the socket is the member's (0600, in its runtime directory), and the peer's uid is the broker's and its cgroup is
// the member's serve user unit. It runs exactly one program, the member's own front verb `--device D forward agent ...`, with the
// words checked again here (ParseForwardWords): serve's words never pass through. The agent runs as the member, in the member's
// device namespace when the account's core runs under the launcher (cli/local.InNamespace), with no sudo and no root helper: a
// forward on a team box asks the root arbiter for its lease itself (ARBITER.md).
//
// It owns the end of a forward. When the connection to serve closes, or serve half-closes it, the agent's input is closed at
// once (an agent that ends on EOF is gone); one that is still there after Grace gets SIGTERM, which the launcher relays, and the
// group gets SIGKILL after Grace again (an agent that ignores both ends only through its input). Nothing is signalled once the
// child has been reaped.
type Broker struct {
	Log    *slog.Logger // nil discards
	Kit    string       // the kit the agent comes from
	State  string       // the account's state folder
	Cgroup string       // the peer's required /proc/PID/cgroup line, without the newline (the member's serve unit: MemberCgroup)
	// Launch says how the agent's front verb is started (agentCommand when nil); tests replace it.
	Launch  func(kit, state string, argv []string) (path string, args, env []string)
	Env     []string
	Grace   time.Duration // default 5 s
	Max     int           // forwards at once (default 8)
	running int
	mu      sync.Mutex
}

// MemberCgroup is the cgroup line of a member's serve user unit, as the kernel shows it in /proc/PID/cgroup (cgroup v2): the
// member's own user manager runs it in the app slice.
func MemberCgroup(uid int) string {
	id := strconv.Itoa(uid)
	return "0::/user.slice/user-" + id + ".slice/user@" + id + ".service/app.slice/frostline-serve.service"
}

// agentCommand is how the member's own forward agent starts: inside the namespace of the account's core when it runs under the
// launcher, else through the kit's Python client as the account (a box without the launcher). Neither path has sudo.
func agentCommand(kit, state string, argv []string) (path string, args, env []string) {
	if launcher, launcherArgs, launcherEnv, ok := clilocal.InNamespace(kit, state, argv); ok {
		return launcher, launcherArgs, launcherEnv
	}
	path, args = clilocal.LegacyClient(kit, argv)
	env = append(os.Environ(), "FROSTLINE_HOME="+kit, "FROSTLINE_STATE="+state, "FROSTLINE_WRAPPER=/usr/local/bin/frostline")
	return path, args, env
}

// Serve accepts connections until ctx ends.
func (b *Broker) Serve(ctx context.Context, listener *net.UnixListener) error {
	return serveBroker(ctx, listener, b.handle, "broker")
}

// serveBroker accepts connections on listener until ctx ends and runs handle on each, waiting for them on the way out. It is the
// accept loop of both brokers.
func serveBroker(ctx context.Context, listener *net.UnixListener, handle func(context.Context, *net.UnixConn), name string) error {
	go func() {
		<-ctx.Done()
		_ = listener.Close()
	}()
	var live sync.WaitGroup
	defer live.Wait()
	for {
		conn, err := listener.AcceptUnix()
		if err != nil {
			if ctx.Err() != nil {
				return nil
			}
			return fmt.Errorf("serve: %s: %w", name, err)
		}
		live.Go(func() { handle(ctx, conn) })
	}
}

// peerOK is the one peer check of the core (api/local.ReadPeer: pidfd, then /proc, then a liveness poll), so a pid the kernel
// reused for another process is refused: the peer must still be alive, be this member, not be NoNewPrivs (a contained worker),
// and sit in the member's own serve unit. The NoNewPrivs term must go when serve itself gets NoNewPrivileges: until then serve is
// not NNP (the core refuses NNP peers, so its unit cannot set it), and then the cgroup check alone names serve (REVIEW-1708 N5).
func (b *Broker) peerOK(conn *net.UnixConn) bool { return peerIsServe(conn, b.Cgroup) }

// peerIsServe is the one peer check of both brokers (api/local.ReadPeer: pidfd, then /proc, then a liveness poll), so a pid the
// kernel reused for another process is refused: the peer must still be alive, be this member, not be NoNewPrivs (a contained
// worker), and sit in cgroup, the member's own serve unit.
func peerIsServe(conn *net.UnixConn, cgroup string) bool {
	peer, err := local.ReadPeer(conn)
	if err != nil || !peer.Alive || peer.NoNewPrivs || int(peer.UID) != os.Getuid() {
		return false
	}
	return strings.TrimSuffix(peer.Cgroup, "\n") == cgroup
}

func (b *Broker) handle(ctx context.Context, conn *net.UnixConn) {
	defer func() { _ = conn.Close() }()
	if !b.peerOK(conn) {
		b.warn(ctx, "forward broker: refused peer", nil)
		return
	}
	_ = conn.SetReadDeadline(time.Now().Add(10 * time.Second))
	reader := bufio.NewReaderSize(conn, brokerLine)
	line, err := reader.ReadSlice('\n')
	var request struct {
		Argv []string `json:"argv"`
	}
	if err != nil || json.Unmarshal(line, &request) != nil {
		b.warn(ctx, "forward broker: bad request", err)
		return
	}
	_ = conn.SetReadDeadline(time.Time{})
	frames := &brokerOut{conn: conn}
	words, err := ParseForwardWords(request.Argv)
	if err != nil {
		_ = frames.send('e', []byte(err.Error()))
		frames.exit(2)
		return
	}
	if !b.acquire() {
		_ = frames.send('e', []byte("the box has its limit of forwards open"))
		frames.exit(1)
		return
	}
	defer b.release()
	b.run(ctx, reader, frames, conn, words)
}

func (b *Broker) acquire() bool {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.running >= orDefault(b.Max, fwdMember) {
		return false
	}
	b.running++
	return true
}

func (b *Broker) release() {
	b.mu.Lock()
	b.running--
	b.mu.Unlock()
}

// child is a started agent whose signals are guarded by its reaping.
type child struct {
	cmd    *exec.Cmd
	mu     sync.Mutex
	reaped bool
}

func (c *child) signal(sig syscall.Signal) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if !c.reaped {
		_ = syscall.Kill(-c.cmd.Process.Pid, sig)
	}
}

// waitForExit blocks until the child has ended without reaping it (waitid WEXITED|WNOWAIT), so the group can still be
// signalled safely until the caller marks it reaped. An error (the child is already gone) is the same as an exit.
func waitForExit(pid int) {
	const pPID, wExited, wNoWait = 1, 4, 0x01000000
	var info [128]byte
	for {
		_, _, errno := syscall.Syscall6(syscall.SYS_WAITID, pPID, uintptr(pid), uintptr(unsafe.Pointer(&info[0])), wExited|wNoWait, 0, 0) // #nosec G103 -- the siginfo buffer of waitid
		if errno != syscall.EINTR {
			return
		}
	}
}

func (c *child) reap() {
	c.mu.Lock()
	c.reaped = true
	c.mu.Unlock()
}

func (b *Broker) run(ctx context.Context, in io.Reader, frames *brokerOut, conn *net.UnixConn, words ForwardWords) {
	launch := b.Launch
	if launch == nil {
		launch = agentCommand
	}
	path, args, env := launch(b.Kit, b.State, words.AgentArgv())
	command := exec.CommandContext(context.WithoutCancel(ctx), path, args...) // #nosec G204 -- the member's own front verb with checked words
	command.Env = keepEnv(env)
	command.Dir = "/"
	command.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	input, err := command.StdinPipe()
	var out, errs io.ReadCloser
	if err == nil {
		if out, err = command.StdoutPipe(); err == nil {
			if errs, err = command.StderrPipe(); err == nil {
				err = command.Start()
			}
		}
	}
	if err != nil {
		b.warn(ctx, "forward broker: start", err)
		_ = frames.send('e', []byte("the box could not start the forward"))
		frames.exit(1)
		return
	}
	if input == nil || out == nil || errs == nil { // not reachable after a started command; shows the pipes are set
		return
	}
	c := &child{cmd: command}
	grace := orDefaultDuration(b.Grace, fwdGraceDefault)
	var stopping sync.Once
	stop := func() { // closes the agent's input directly (a blocked write is released), then escalates on the group
		stopping.Do(func() {
			_ = input.Close()
			go func() {
				timer := time.NewTimer(grace)
				defer timer.Stop()
				<-timer.C
				c.signal(syscall.SIGTERM)
				timer.Reset(grace)
				<-timer.C
				c.signal(syscall.SIGKILL)
			}()
		})
	}
	var carried sync.WaitGroup
	for _, s := range []struct {
		from io.Reader
		kind byte
	}{{out, 'o'}, {errs, 'e'}} {
		carried.Go(func() {
			buf := make([]byte, brokerFrameMax)
			for {
				n, rerr := s.from.Read(buf)
				if n > 0 && frames.send(s.kind, buf[:n]) != nil {
					stop()
				}
				if rerr != nil {
					return
				}
			}
		})
	}
	go func() { // serve's bytes to the agent; serve's EOF or close ends its input
		_, _ = io.Copy(input, in)
		stop()
	}()
	carried.Wait()                   // both streams end when the agent and everything holding them is gone
	waitForExit(command.Process.Pid) // the child has ended but is not reaped: its pid cannot be reused yet
	c.reap()                         // from here nothing signals the group, so no timer can hit a pid that was freed
	waitErr := command.Wait()
	code := command.ProcessState.ExitCode()
	if code < 0 {
		code = 1
	}
	var exit *exec.ExitError
	if waitErr != nil && !errors.As(waitErr, &exit) {
		b.warn(ctx, "forward broker: wait", waitErr)
	}
	_ = input.Close()
	frames.exit(code)
	_ = conn.CloseWrite()
}

const fwdGraceDefault = 5 * time.Second

func orDefaultDuration(value, fallback time.Duration) time.Duration {
	if value == 0 {
		return fallback
	}
	return value
}

// brokerOut writes the broker's frames to serve: a kind byte ('o' stdout, 'e' stderr, 'x' exit), a length, the payload.
type brokerOut struct {
	conn *net.UnixConn
	mu   sync.Mutex
}

func (o *brokerOut) send(kind byte, payload []byte) error {
	buf := make([]byte, 5+len(payload))
	buf[0] = kind
	binary.BigEndian.PutUint32(buf[1:], uint32(len(payload))) // #nosec G115 -- bounded by brokerFrameMax
	copy(buf[5:], payload)
	o.mu.Lock()
	defer o.mu.Unlock()
	_, err := o.conn.Write(buf)
	return err //nolint:wrapcheck // the connection's own error
}

func (o *brokerOut) exit(code int) {
	var payload [4]byte
	binary.BigEndian.PutUint32(payload[:], uint32(int32(code))) // #nosec G115 -- an exit code
	_ = o.send('x', payload[:])
}

func (b *Broker) warn(ctx context.Context, message string, err error) {
	if b.Log != nil {
		b.Log.WarnContext(ctx, message, "err", err)
	}
}

// Package local carries a caller's invocation over the box service socket.
package local

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"frostline/api/wire"
	"frostline/domain/waitcond"
	"frostline/internal/kithome"
	"frostline/internal/sampler"
)

const stdinChunkSize = 32 * 1024

// ErrInterrupted reports that the caller disconnected with a second interrupt.
var ErrInterrupted = errors.New("interrupted")

// Streams holds caller-side input and output for a text call. The caller owns
// all streams and must arrange to unblock an outstanding stdin read if needed.
type Streams struct {
	Stdin  io.Reader
	Stdout io.Writer
	Stderr io.Writer
	Event  func(wire.Event) error
}

// ArtifactSink consumes an artifact during the callback. The transport closes
// the descriptor when the callback returns.
type ArtifactSink func(context.Context, wire.Artifact, *os.File) error

// CoreSocketUnit is the user unit that holds the core's socket: connecting to it starts the core.
const CoreSocketUnit = "frostline-core.socket"

// CoreUnit is the user unit of the core itself.
const CoreUnit = "frostline-core.service"

// Client connects once per invocation, with no retries after a request is sent.
type Client struct {
	// Wake starts the core's socket unit when nothing answers on Socket (the user manager is up but the unit is not, or the
	// socket is gone). It is tried once per call, before the request is sent.
	Wake func(ctx context.Context) error
	// Booted answers when the machine started (nil: not asked). The lock survives a machine that is switched off, its installer does not.
	Booted func() time.Time
	// AfterBoot tells an `up` that waits if a boot is the reason: it gives the reason only then.
	AfterBoot func(ctx context.Context) bool
	// Runs is whether the account's own core runs (nil: not asked). It is asked only under a lock that stops another account's core.
	Runs func(ctx context.Context) bool
	// Ended says why the core is not there when it ended with an error, "" when it did not (nil: not asked).
	Ended func(ctx context.Context) string
	// Failed says why the core ended with an error after since, "" when it did not (nil: not asked). A call asks it while it waits.
	Failed func(since time.Time) string
	// CutInstall says that the last install of a kit stopped before its end, and what finishes it (kithome.CutInstall; nil: not asked).
	CutInstall func() (saw, fix string)
	Socket     string
	// Switch is the lock an installer holds the core down with while it puts another kit in ("" is none): a call that meets it waits
	// for the new core (afterSwitch), as the kit is in after some seconds.
	Switch string
	// Account is whose client this is (0: not said, and every lock counts).
	Account int
}

// SwitchLock is where install.sh holds every core of the box down for a switch (canon/stack/kit/install.sh CORE_HOLD_SH). It stays when
// an install failed after the point of no return. It belongs to the account whose core the installer stops: the cores of the other accounts
// of the box run on, and only one that does not run cannot start under it. An older installer's lock is root's and does not say.
const SwitchLock = "/etc/frostline/core-switch.lock"

const (
	switchWait  = 2 * time.Minute // MEASURED 12-23: the core is held for 8 to 15 s of an update
	switchLook  = 500 * time.Millisecond
	switchStale = 2 * time.Minute // a lock this old belongs to an install that did not finish
)

// installedFront is the command as install.sh puts it in (WRAP).
const installedFront = "/usr/local/bin/frostline"

// ErrSwitching is a call that no core could answer because another kit is going in.
var ErrSwitching = errors.New("another kit is going in")

// switching is since when the lock is there, whose core its installer stops (0: it does not say), and whether there is one.
func switching(lock string) (since time.Time, account int, there bool) {
	info, err := os.Stat(lock)
	if err != nil {
		return time.Time{}, 0, false
	}
	if owner, ok := info.Sys().(*syscall.Stat_t); ok {
		account = int(owner.Uid)
	}
	return info.ModTime(), account, true
}

// another reports a lock that stops the core of another account.
func (c *Client) another(account int) bool {
	return account != 0 && c.Account != 0 && account != c.Account
}

// startsNoPhone are the commands that look at a phone that runs or touch it. They alone go on while another account's update runs: a phone
// that starts then takes its files from the kit that is being switched, and keeps this account's core on the kit before. A command that is
// not here waits: down too, after which the core gets the next phone ready, and device open-url, which starts Safari for a link that the app
// does not take.
var startsNoPhone = map[wire.VerbName]bool{
	"look": true, "tap": true, "type": true, "swipe": true, "key": true, "gesture": true, "wait": true, "expect": true, "logs": true, "status": true,
	"live": true, "scene": true, "autopsy": true, "record": true, "version": true, "app list": true, "state list": true,
	"device list": true, "device types": true, "device rotate": true, "device posture": true, "device appearance": true,
	"device clipboard": true, "device push": true, "device keyboard": true, "device accessibility": true,
	"device media": true, "device location": true, "device privacy": true, "device face-id": true, "device profile": true, "device memory": true, "device background-task": true, "device web": true, "device haptics": true, "device at": true, "device shake": true, "device motion": true,
	"device camera": true, "device bluetooth": true, "device conditions": true, "device home": true, "device foreground": true,
	"device lock": true, "device unlock": true, "device hold": true, "device release": true, "device ask": true,
}

// goesOn reports a call that starts no phone. A wait for the shared cache starts its build when none runs, and that is a hidden phone.
func goesOn(call *wire.Call) bool {
	return startsNoPhone[call.Verb] && (call.Verb != "wait" || !waitsForCache(call.Args))
}

// waitsForCache reads the condition as the core's wait does, which knows cache-ready by a short name too.
func waitsForCache(args json.RawMessage) bool {
	var said struct {
		Cond []string `json:"cond"`
	}
	if json.Unmarshal(args, &said) != nil {
		return true // nobody can say what it waits for
	}
	cond, _, _, _ := waitcond.Parse(said.Cond)
	return cond == "cache-ready"
}

// held is whether a call has to wait for an installer: it is at work, and stops this account's core, or keeps it from starting, or the call
// could start a phone.
func (c *Client) held(ctx context.Context, call *wire.Call) (time.Time, bool) {
	since, account, there := switching(c.Switch)
	if !there || c.unfinished(since) || c.another(account) && goesOn(call) && c.Runs != nil && c.Runs(ctx) {
		return time.Time{}, false
	}
	return since, true
}

// updating reports an installer at work that stops this account's core.
func (c *Client) updating() bool {
	since, account, there := switching(c.Switch)
	return there && !c.unfinished(since) && !c.another(account)
}

// lost is err with what explains it: an install that was cut off, or else the core's own reason. Such a core refuses because its unit names the
// kit before, and that reason names no way out.
func (c *Client) lost(ctx context.Context, err error) error {
	if said := c.sinceCutUpdate(err); said != err { //nolint:errorlint // the same error comes back when there is nothing to say
		return said
	}
	return c.ended(ctx, err)
}

// sinceCutUpdate names the way out beside a core that does not answer, when an installer was killed here (a power cut, `kill -9`): it leaves its
// lock as a link that leads nowhere. MEASURED 12-23: killed in the two seconds between the new kit's root service and its units, no core
// starts any more until the update is taken back or made again. An update from 0.2.0 leaves no lock (install.sh CORE_HOLD_SH), so the installer's
// mark is asked first. MEASURED 12-24: without it a command after such a kill said "wire: incomplete frame" and nothing else.
func (c *Client) sinceCutUpdate(err error) error {
	if err != nil && c.CutInstall != nil {
		if saw, fix := c.CutInstall(); saw != "" {
			return fmt.Errorf("%s. What finishes it: %s (%w)", saw, fix, err)
		}
	}
	if _, link := os.Lstat(c.Switch); err == nil || link != nil {
		return err
	}
	if _, to := os.Stat(c.Switch); !errors.Is(to, os.ErrNotExist) {
		return err
	}
	return fmt.Errorf("%w. An update of Frostline was cut off on this machine: if this comes again, run frostline update --rollback, then start again", err)
}

// unfinished reports a lock that no running installer can hold.
func (c *Client) unfinished(since time.Time) bool {
	return time.Since(since) > switchStale || c.Booted != nil && since.Before(c.Booted())
}

// dial connects to the core, or to the next one while another kit goes in. An installer takes the lock first and stops the core a moment
// later: a call that looked at the lock only when nothing answers could still reach that core, and was cut off there (MEASURED 12-23: one
// of ten).
func (c *Client) dial(ctx context.Context, call *wire.Call, said io.Writer, interrupts <-chan os.Signal) (net.Conn, error) {
	if since, held := c.held(ctx, call); held {
		return c.afterSwitch(ctx, call, since, said, interrupts)
	}
	var dialer net.Dialer
	socket, err := dialer.DialContext(ctx, "unix", c.Socket)
	if err != nil && c.Wake != nil && (errors.Is(err, os.ErrNotExist) || errors.Is(err, syscall.ECONNREFUSED)) {
		if wakeErr := c.Wake(ctx); wakeErr == nil {
			socket, err = dialer.DialContext(ctx, "unix", c.Socket)
		}
	}
	if err == nil {
		return socket, nil
	}
	if since, _, there := switching(c.Switch); there {
		return c.afterSwitch(ctx, call, since, said, interrupts)
	}
	return nil, c.lost(ctx, fmt.Errorf("connect to Frostline core: %w (it runs as your user service: systemctl --user status %s)", err, CoreSocketUnit))
}

// afterSwitch waits for the core of the kit that is going in and dials it. Nothing was sent yet, so the first interrupt ends it.
func (c *Client) afterSwitch(ctx context.Context, call *wire.Call, since time.Time, said io.Writer, interrupts <-chan os.Signal) (net.Conn, error) {
	stuck := fmt.Errorf("no answer from Frostline's service since %s: %w, or an install did not finish. Wait for the install that runs, or run the same install command again (it resumes)",
		since.Local().Format("15:04"), ErrSwitching)
	if c.unfinished(since) {
		return nil, stuck
	}
	if said != nil {
		_, _ = fmt.Fprintln(said, "frostline: Frostline is updating, the new kit is going in; this goes on by itself after it, usually within 20 s")
	}
	ctx, cancel := context.WithTimeout(ctx, switchWait)
	defer cancel()
	interrupted, ended := false, make(chan struct{})
	go func() {
		defer close(ended)
		select {
		case <-ctx.Done():
		case _, interrupted = <-interrupts:
			if interrupted { // a closed channel is no Ctrl-C
				cancel()
			}
		}
	}()
	var socket net.Conn
	err := sampler.Until(ctx, sampler.Retry, switchLook, func(ctx context.Context) (bool, error) {
		if _, held := c.held(ctx, call); held {
			return false, nil
		}
		var dialer net.Dialer
		var err error
		if socket, err = dialer.DialContext(ctx, "unix", c.Socket); err != nil && c.Wake != nil {
			_ = c.Wake(ctx) // the installer starts the socket itself a moment later; the next look dials again
		}
		if at, _, there := switching(c.Switch); err != nil && there && c.unfinished(at) {
			return false, stuck // its installer died while this call waited: nothing takes the lock away, and no core starts under it
		}
		return err == nil, nil
	})
	cancel()
	<-ended // from here on the interrupts are the call's own (watchInterrupts)
	switch {
	case interrupted:
		if socket != nil {
			_ = socket.Close()
		}
		return nil, ErrInterrupted
	case err != nil || socket == nil:
		return nil, stuck
	default:
		return socket, nil
	}
}

// DefaultClient is the account's own front to its core: the socket in its runtime directory, woken through systemd.
func DefaultClient() Client {
	return Client{
		Socket: CoreSocketPath(), Wake: StartCoreSocket, Switch: SwitchLock, Booted: booted, AfterBoot: AfterBoot,
		Account: os.Getuid(), Runs: coreRuns, Ended: CoreEnded, Failed: coreFailed, CutInstall: cutInstall,
	}
}

// cutInstall asks the mark beside the kit that this front belongs to.
func cutInstall() (saw, fix string) {
	executable, err := os.Executable()
	if err != nil {
		return "", ""
	}
	return kithome.CutInstall(kithome.Dir(executable, kithome.File))
}

// coreRuns asks systemd whether the account's core runs.
func coreRuns(ctx context.Context) bool {
	return exec.CommandContext(ctx, "systemctl", "--user", "is-active", "--quiet", CoreUnit).Run() == nil //nolint:gosec // a fixed command
}

// booted is when the kernel started, the zero time when it does not say. In a container that is the host's start: a lock from before the
// container's own is told by switchStale alone.
func booted() time.Time {
	up := machineUp()
	if up <= 0 {
		return time.Time{}
	}
	return time.Now().Add(-up)
}

// CoreSocketPath is the account's core socket: $XDG_RUNTIME_DIR/frostline/core.sock (the runtime directory of the account's
// session manager when the variable is unset).
func CoreSocketPath() string {
	dir := os.Getenv("XDG_RUNTIME_DIR")
	if dir == "" {
		dir = "/run/user/" + strconv.Itoa(os.Getuid())
	}
	return filepath.Join(dir, "frostline", "core.sock")
}

// StartCoreSocket is the Wake of a front on a host with systemd: it starts the account's frostline-core.socket.
func StartCoreSocket(ctx context.Context) error {
	return exec.CommandContext(ctx, "systemctl", "--user", "start", CoreSocketUnit).Run() //nolint:gosec // a fixed command
}

// AfterBoot reports that the machine came up a short while ago and the core has not been ready since: this is its first start.
// False when the kernel or systemd does not say, and for a core that is not installed (systemd's 0 for a unit it does not know).
func AfterBoot(ctx context.Context) bool { return firstStart(ctx, machineUp()) }

func firstStart(ctx context.Context, up time.Duration) bool {
	if up <= 0 || up >= justBooted {
		return false
	}
	out, err := exec.CommandContext(ctx, "systemctl", "--user", "show", "--property=LoadState,ActiveEnterTimestampMonotonic", CoreUnit).Output() //nolint:gosec // a fixed command
	said := strings.Fields(string(out))
	return err == nil && slices.Contains(said, "LoadState=loaded") && slices.Contains(said, "ActiveEnterTimestampMonotonic=0")
}

// Call returns the terminal server frame. The first interrupt requests
// cancellation and the second disconnects even if the server has stopped reading.
// While the call waits for another kit to go in, the first one ends it.
func (c *Client) Call(ctx context.Context, call *wire.Call, files []*os.File, streams Streams, interrupts <-chan os.Signal, artifacts ArtifactSink) (wire.Exit, error) {
	exit, unread, err := c.once(ctx, call, files, streams, interrupts, artifacts)
	if !unread || call.DeviceKey == "" {
		return exit, err
	}
	// A core from before private devices does not know the member their key travels in: it closes the connection on such a call, without a
	// word and before it does anything (service.Server.serve). It holds nothing private, so the call goes to it without the key; but an
	// `up --private` would start a device that is open.
	if privateStart(call) {
		return exit, fmt.Errorf("%w: %w", errOldCore, err)
	}
	keyless := *call
	keyless.DeviceKey = ""
	exit, unread, again := c.once(ctx, &keyless, files, streams, interrupts, artifacts)
	if unread { // it is not the key
		return exit, err
	}
	if streams.Stderr != nil {
		_, _ = fmt.Fprintln(streams.Stderr, "frostline: the Frostline service that runs does not take the key of a private device (one from before them does not know it): this command went without it")
	}
	return exit, again
}

var errOldCore = errors.New("the Frostline service that runs is from before private devices, so nothing was started (frostline update)")

func privateStart(call *wire.Call) bool {
	var args struct {
		Private json.RawMessage `json:"private"`
	}
	return call.Verb == "up" && json.Unmarshal(call.Args, &args) == nil && len(args.Private) > 0 && string(args.Private) != "null"
}

// once is one connection's call. unread says that the core closed it without a frame, which it does to a call it cannot read: whatever
// it means to run, it first says that it accepted it.
func (c *Client) once(ctx context.Context, call *wire.Call, files []*os.File, streams Streams, interrupts <-chan os.Signal, artifacts ArtifactSink) (exit wire.Exit, unread bool, err error) {
	ctx, cancel := context.WithCancelCause(ctx)
	defer cancel(nil)
	said, answered := c.sayWaiting(ctx, call, streams.Stderr)
	silent := c.sayFailures(ctx, said, failLook)
	heard := func(core bool) { silent(); answered(core) }
	defer heard(false)
	took := make(chan struct{})
	var once sync.Once
	hear := func(answer bool) {
		if heard(answer); answer {
			once.Do(func() { close(took) })
		}
	}
	defer func() {
		select {
		case <-took:
		default:
			unread = errors.Is(err, errCut) && !c.updating() // an installer that stops the core cuts a call off too
		}
	}()
	socket, err := c.dial(ctx, call, said, interrupts)
	if err != nil {
		return wire.Exit{}, false, err
	}
	unix, ok := socket.(*net.UnixConn)
	if !ok {
		_ = socket.Close()
		return wire.Exit{}, false, fmt.Errorf("%w: dial returned a non-Unix connection", wire.ErrProtocol)
	}
	// Environment, working folder, descriptors and stdin go to whatever listens here: only the account's own core may.
	if !servedByThisAccount(unix) {
		_ = unix.Close()
		return wire.Exit{}, false, fmt.Errorf("%w: the socket %s is not served by your account", wire.ErrProtocol, c.Socket)
	}
	conn := wire.NewClientConn(unix)
	defer func() { _ = conn.Close() }()
	done := make(chan struct{})
	defer close(done)
	stop := context.AfterFunc(ctx, func() { _ = conn.Close() })
	defer stop()

	var writeMu sync.Mutex
	send := func(frame wire.Frame, descriptors ...*os.File) error {
		writeMu.Lock()
		defer writeMu.Unlock()
		return conn.Send(frame, descriptors...)
	}
	writeMu.Lock()
	go watchInterrupts(done, interrupts, send, conn, cancel)
	err = conn.Send(*call, files...)
	writeMu.Unlock()
	if err != nil {
		if cause := context.Cause(ctx); cause != nil {
			return wire.Exit{}, false, cause
		}
		// Admission refusal can race the first send. Read any terminal
		// frame the server already queued before closing its socket.
		if !errors.Is(err, syscall.EPIPE) && !errors.Is(err, syscall.ECONNRESET) {
			return wire.Exit{}, false, fmt.Errorf("send Frostline call: %w", err)
		}
		exit, err = receive(ctx, conn, streams, artifacts, hear)
		exit, err = c.whole(ctx, exit, err, streams.Stderr)
		return exit, false, err
	}
	go func() {
		if call.DeviceKey != "" { // the call may have to go again: its input is read for a core that took it
			select {
			case <-took:
			case <-done:
				return
			}
		}
		pumpInput(done, streams.Stdin, send, conn)
	}()
	exit, err = receive(ctx, conn, streams, artifacts, hear)
	exit, err = c.whole(ctx, exit, err, streams.Stderr)
	return exit, false, err
}

// errCut is a connection that ended before the call's exit frame.
var errCut = errors.New("call ended before exit")

// whole names the reason when an installer stopped the core under a call that ran: the call was cut off, or it ended in time but with the
// words of the step that was stopped with the core (MEASURED 12-23: "The boot.launch step failed: exit 137"). With no installer at work it
// names the reason when the core ended with an error: systemd holds the socket, so a call reaches a core that does not start as well, and
// is cut when systemd gives up.
func (c *Client) whole(ctx context.Context, exit wire.Exit, err error, said io.Writer) (wire.Exit, error) {
	updating := c.updating()
	switch cut := errors.Is(err, errCut); {
	case cut && updating:
		return exit, fmt.Errorf("an update of Frostline cut this command off in the middle. Look at what it did already, then run it again: it waits for the new kit (%w)", err)
	case cut:
		return exit, c.lost(ctx, err)
	case err == nil && updating && exit.Code != 0 && said != nil:
		_, _ = fmt.Fprintln(said, "frostline: an update of Frostline began while this command ran, and probably ended it. Look at what it did already, then run it again: it waits for the new kit")
	case err == nil:
		c.sayCutInstall(exit.Code, said)
	}
	return exit, err
}

// sayCutInstall names an install that was cut off beside a failure that reads like a fault of Frostline: killed just after the switch, the core of
// the kit before still runs, and what it starts belongs to the kit after. MEASURED 12-24: `frostline doctor` "failed without saying why" there.
// A phone or an app that says no (every other code) says it for itself.
func (c *Client) sayCutInstall(code int, said io.Writer) {
	const launchFailed, deviceFailed, internal = 8, 20, 22
	if c.CutInstall == nil || said == nil || code != launchFailed && (code < deviceFailed || code > internal) {
		return
	}
	if saw, fix := c.CutInstall(); saw != "" {
		_, _ = fmt.Fprintf(said, "frostline: %s. What finishes it: %s\n", saw, fix)
	}
}

func watchInterrupts(done <-chan struct{}, interrupts <-chan os.Signal, send func(wire.Frame, ...*os.File) error, conn *wire.Conn, cancel context.CancelCauseFunc) {
	select {
	case <-done:
		return
	case _, ok := <-interrupts:
		if !ok {
			return
		}
	}
	go func() {
		if err := send(wire.Cancel{Reason: "SIGINT"}); err != nil {
			_ = conn.Close()
		}
	}()
	select {
	case <-done:
	case _, ok := <-interrupts:
		if ok {
			cancel(ErrInterrupted)
		}
	}
}

func pumpInput(done <-chan struct{}, stdin io.Reader, send func(wire.Frame, ...*os.File) error, conn *wire.Conn) {
	if stdin != nil {
		buffer := make([]byte, stdinChunkSize)
		for {
			n, err := stdin.Read(buffer)
			select {
			case <-done:
				return
			default:
			}
			if n > 0 {
				if sendErr := send(wire.Stdin{B64: buffer[:n]}); sendErr != nil {
					// Preserve the read half so a queued exit can still arrive.
					return
				}
			}
			if errors.Is(err, io.EOF) {
				break
			}
			if err != nil {
				_ = conn.Close()
				return
			}
		}
	}
	_ = send(wire.StdinEOF{})
}

func receive(ctx context.Context, conn *wire.Conn, streams Streams, artifacts ArtifactSink, heard func(answered bool)) (wire.Exit, error) {
	for {
		frame, files, err := conn.Recv()
		heard(err == nil)
		if err != nil {
			if cause := context.Cause(ctx); cause != nil {
				return wire.Exit{}, cause
			}
			return wire.Exit{}, fmt.Errorf("%w: %w", errCut, err)
		}
		switch value := frame.(type) {
		case wire.Accepted:
			continue
		case wire.Event:
			if streams.Event != nil {
				err = streams.Event(value)
			}
		case wire.Out:
			err = writeBytes(streams.Stdout, value.B64)
		case wire.Err:
			err = writeBytes(streams.Stderr, value.B64)
		case wire.Artifact:
			if len(files) != 1 {
				return wire.Exit{}, fmt.Errorf("%w: artifact has no descriptor", wire.ErrProtocol)
			}
			err = deliverArtifact(ctx, artifacts, value, files[0])
		case wire.Exit:
			return value, sayOtherVersion(streams.Stderr, value.Error)
		case wire.Call, wire.Stdin, wire.StdinEOF, wire.Cancel, wire.Chunk:
			err = fmt.Errorf("%w: unexpected local frame %s", wire.ErrProtocol, frame.Type())
		}
		if err != nil {
			return wire.Exit{}, err
		}
	}
}

// anotherVersion is how a core refuses a command or an argument that it does not know (service.schemaPath, schema.DecodeArgs, serveCall).
// This front checked the call against its own grammar before it sent it, so a core that refuses one by name is of another version.
var anotherVersion = regexp.MustCompile(`^(invalid arguments: unknown ([a-z][a-z -]* argument|command) "|unknown command [a-z])`)

// sayOtherVersion adds what that refusal means and the way on: the core's own words name an argument that the person never typed.
func sayOtherVersion(stderr io.Writer, refused *wire.Error) error {
	if refused == nil || refused.Code != wire.CodeUsage || stderr == nil || !anotherVersion.MatchString(refused.Message) {
		return nil
	}
	self, _ := os.Executable()
	return writeBytes(stderr, []byte("  The Frostline service that runs for you is of another version than this `frostline`, so nothing ran.\n"+
		wayToOneVersion(self, kithome.Dir("", kithome.File))))
}

// wayToOneVersion is what a person does about it. A front of the installed kit meets the core of the kit before when an update could not
// restart it yet: frostline_arbiter.py (_sync_member) decides when it does, so no time is named here. After an update whose self-test
// failed the installer leaves the others' cores where they are, and nothing that this account may read says so. Any other front (one built
// from a clone, one left behind) is not the one that fits the core, and no update need fit it either: the installed one does.
func wayToOneVersion(self, prefix string) string {
	if kit, err := filepath.EvalSymlinks(prefix); err == nil && strings.HasPrefix(self, kit+"/") {
		return "  After an update it moves to the new version by itself, as soon as your phones are down.\n" +
			"  Next:  " + kithome.RestartCore + "   (if you cannot wait; not after an update that failed)\n"
	}
	return "  Next:  " + installedFront + "   (the installed one; this one comes from elsewhere)\n"
}

func writeBytes(out io.Writer, data []byte) error {
	n, err := out.Write(data)
	if err != nil {
		return fmt.Errorf("write Frostline output: %w", err)
	}
	if n != len(data) {
		return io.ErrShortWrite
	}
	return nil
}

func deliverArtifact(ctx context.Context, sink ArtifactSink, artifact wire.Artifact, file *os.File) error {
	defer func() { _ = file.Close() }()
	if sink == nil {
		return fmt.Errorf("%w: unsolicited artifact %q", wire.ErrProtocol, artifact.Name)
	}
	return sink(ctx, artifact, file)
}

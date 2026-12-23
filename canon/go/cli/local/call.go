// Package local carries a caller's invocation over the box service socket.
package local

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"frostline/api/wire"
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
	// AfterBoot tells an `up` that waits if a boot is the reason: it gives the reason only then.
	AfterBoot func(ctx context.Context) bool
	Socket    string
}

// DefaultClient is the account's own front to its core: the socket in its runtime directory, woken through systemd.
func DefaultClient() Client {
	return Client{Socket: CoreSocketPath(), Wake: StartCoreSocket, AfterBoot: AfterBoot}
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
func (c Client) Call(ctx context.Context, call *wire.Call, files []*os.File, streams Streams, interrupts <-chan os.Signal, artifacts ArtifactSink) (wire.Exit, error) {
	ctx, cancel := context.WithCancelCause(ctx)
	defer cancel(nil)
	heard := c.sayWaiting(ctx, call, streams.Stderr)
	defer heard(false)
	var dialer net.Dialer
	socket, err := dialer.DialContext(ctx, "unix", c.Socket)
	if err != nil && c.Wake != nil && (errors.Is(err, os.ErrNotExist) || errors.Is(err, syscall.ECONNREFUSED)) {
		if wakeErr := c.Wake(ctx); wakeErr == nil {
			socket, err = dialer.DialContext(ctx, "unix", c.Socket)
		}
	}
	if err != nil {
		return wire.Exit{}, fmt.Errorf("connect to Frostline core: %w (it runs as your user service: systemctl --user status %s)", err, CoreSocketUnit)
	}
	unix, ok := socket.(*net.UnixConn)
	if !ok {
		_ = socket.Close()
		return wire.Exit{}, fmt.Errorf("%w: dial returned a non-Unix connection", wire.ErrProtocol)
	}
	// Environment, working folder, descriptors and stdin go to whatever listens here: only the account's own core may.
	if !servedByThisAccount(unix) {
		_ = unix.Close()
		return wire.Exit{}, fmt.Errorf("%w: the socket %s is not served by your account", wire.ErrProtocol, c.Socket)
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
			return wire.Exit{}, cause
		}
		// Admission refusal can race the first send. Read any terminal
		// frame the server already queued before closing its socket.
		if !errors.Is(err, syscall.EPIPE) && !errors.Is(err, syscall.ECONNRESET) {
			return wire.Exit{}, fmt.Errorf("send Frostline call: %w", err)
		}
		return receive(ctx, conn, streams, artifacts, heard)
	}
	go pumpInput(done, streams.Stdin, send, conn)
	return receive(ctx, conn, streams, artifacts, heard)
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
			return wire.Exit{}, fmt.Errorf("call ended before exit: %w", err)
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
			return value, nil
		case wire.Call, wire.Stdin, wire.StdinEOF, wire.Cancel, wire.Chunk:
			err = fmt.Errorf("%w: unexpected local frame %s", wire.ErrProtocol, frame.Type())
		}
		if err != nil {
			return wire.Exit{}, err
		}
	}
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

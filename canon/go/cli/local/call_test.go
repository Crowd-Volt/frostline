package local_test

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	boxapi "frostline/api/local"
	"frostline/api/wire"
	"frostline/cli/local"
)

func TestCallStreamsAndPassesDescriptors(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	socket := filepath.Join(t.TempDir(), "core.sock")
	listener, err := listenTestSocket(ctx, socket)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = listener.Close() }()
	path := filepath.Join(t.TempDir(), "data")
	if writeErr := os.WriteFile(path, []byte("data"), 0o600); writeErr != nil {
		t.Fatal(writeErr)
	}
	file, err := os.Open(path) // #nosec G304 -- test fixture created above
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = file.Close() }()
	done := make(chan error, 1)
	go func() {
		done <- exchange(listener, file)
	}()
	var stdout, stderr bytes.Buffer
	var artifact bool
	call := &wire.Call{
		V: wire.Version, ID: "test", Verb: "add", Cwd: "/", Args: json.RawMessage("{}"),
		Reply: wire.ReplyText, Output: wire.OutputJSON,
		FDs: []wire.FDSpec{{Name: "app", Kind: wire.FDInFile}},
	}
	client := local.Client{Socket: socket}
	reply, err := client.Call(ctx, call, []*os.File{file}, local.Streams{
		Stdin: strings.NewReader("stdin"), Stdout: &stdout, Stderr: &stderr,
	}, nil, func(_ context.Context, frame wire.Artifact, received *os.File) error {
		if frame.Name != "result" {
			return fmt.Errorf("unexpected artifact: %s", frame.Name)
		}
		body := make([]byte, 4)
		if _, readErr := received.ReadAt(body, 0); readErr != nil {
			return readErr
		}
		artifact = string(body) == "data"
		return nil
	})
	if serverErr := <-done; serverErr != nil {
		t.Fatal(serverErr)
	}
	if err != nil || reply.Code != 17 || stdout.String() != "\x00\xff" || stderr.String() != "error\n" || !artifact {
		t.Fatalf("exit=%d, stdout=%q, stderr=%q, artifact=%t, err=%v", reply.Code, &stdout, &stderr, artifact, err)
	}
}

// A front newer than its core (an update that could not restart it yet, or a front built from a clone): the core's words alone name an
// argument that nobody typed.
func TestARefusalOfACoreOfAnotherVersionSaysTheWayOn(t *testing.T) {
	t.Parallel()
	for message, other := range map[string]bool{
		`invalid arguments: unknown up argument "app_logs"`:          true,
		`invalid arguments: unknown test flow argument "keep_going"`: true,
		`invalid arguments: unknown command "app claims"`:            true,
		"unknown command conditions":                                 true,
		`device name "a b" is not valid`:                             false,
		`script.ts:3: Error: unknown colour argument "blue"`:         false,
	} {
		socket := filepath.Join(t.TempDir(), "core.sock")
		listener, err := listenTestSocket(t.Context(), socket)
		if err != nil {
			t.Fatal(err)
		}
		done := make(chan error, 1)
		go func() { done <- refuseCall(listener, wire.CodeUsage, message) }()
		var stderr bytes.Buffer
		call := &wire.Call{V: wire.Version, ID: "test", Verb: "up", Cwd: "/", Args: json.RawMessage("{}"), Reply: wire.ReplyText, Output: wire.OutputHuman}
		reply, err := (local.Client{Socket: socket}).Call(t.Context(), call, nil, local.Streams{Stdout: io.Discard, Stderr: &stderr}, nil, nil)
		if serverErr := <-done; serverErr != nil || err != nil || reply.Code != 2 {
			t.Fatalf("%+v %v %v", reply, err, serverErr)
		}
		_ = listener.Close()
		said := stderr.String()
		if !strings.HasPrefix(said, "frostline: "+message+"\n") || strings.Contains(said, "is of another version than this `frostline`") != other ||
			strings.Contains(said, "\n  Next:  /usr/local/bin/frostline ") != other {
			t.Errorf("%s\n%s", message, said)
		}
	}
}

// The same words under another code are not the core's refusal of a call: a script of the person's own may end with them.
func TestOnlyAUsageRefusalNamesAnotherVersion(t *testing.T) {
	t.Parallel()
	socket := filepath.Join(t.TempDir(), "core.sock")
	listener, err := listenTestSocket(t.Context(), socket)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = listener.Close() }()
	const message = `invalid arguments: unknown up argument "app_logs"`
	done := make(chan error, 1)
	go func() { done <- refuseCall(listener, wire.CodeDeviceFailure, message) }()
	var stderr bytes.Buffer
	call := &wire.Call{V: wire.Version, ID: "test", Verb: "up", Cwd: "/", Args: json.RawMessage("{}"), Reply: wire.ReplyText, Output: wire.OutputHuman}
	if _, err = (local.Client{Socket: socket}).Call(t.Context(), call, nil, local.Streams{Stdout: io.Discard, Stderr: &stderr}, nil, nil); err != nil {
		t.Fatal(err)
	}
	if serverErr := <-done; serverErr != nil || stderr.String() != "frostline: "+message+"\n" {
		t.Errorf("%v %q", serverErr, stderr.String())
	}
}

func refuseCall(listener net.Listener, code wire.Code, message string) error {
	socket, err := listener.Accept()
	if err != nil {
		return err
	}
	unix, ok := socket.(*net.UnixConn)
	if !ok {
		return errors.New("expected Unix connection")
	}
	conn, err := wire.NewServerConn(unix, time.Now().Add(5*time.Second))
	if err != nil {
		return err
	}
	defer func() { _ = conn.Close() }()
	if _, _, err = conn.Recv(); err != nil {
		return err
	}
	if sendErr := conn.Send(wire.Err{B64: []byte("frostline: " + message + "\n")}); sendErr != nil {
		return sendErr
	}
	return conn.Send(wire.Exit{Code: 2, Error: &wire.Error{Code: code, Message: message}})
}

func exchange(listener net.Listener, file *os.File) error {
	socket, err := listener.Accept()
	if err != nil {
		return err
	}
	defer func() { _ = socket.Close() }()
	unix, ok := socket.(*net.UnixConn)
	if !ok {
		return fmt.Errorf("expected Unix socket")
	}
	conn, err := wire.NewServerConn(unix, time.Now().Add(3*time.Second))
	if err != nil {
		return err
	}
	request, files, err := conn.Recv()
	if err != nil {
		return err
	}
	defer func() {
		for _, received := range files {
			_ = received.Close()
		}
	}()
	if request.Type() != wire.TCall || len(files) != 1 {
		return fmt.Errorf("expected call with one descriptor")
	}
	if fdErr := wire.CheckFD(wire.FDInFile, files[0]); fdErr != nil {
		return fdErr
	}
	input, _, err := conn.Recv()
	if err != nil {
		return err
	}
	stdin, ok := input.(wire.Stdin)
	if !ok || string(stdin.B64) != "stdin" {
		return fmt.Errorf("unexpected stdin: %v", input)
	}
	end, _, err := conn.Recv()
	if err != nil {
		return err
	}
	if end.Type() != wire.TStdinEOF {
		return fmt.Errorf("unexpected stdin trailer: %v", end)
	}
	for _, frame := range []wire.Frame{wire.Accepted{Call: "test"}, wire.Out{B64: []byte{0, 255}}, wire.Err{B64: []byte("error\n")}} {
		if err := conn.Send(frame); err != nil {
			return err
		}
	}
	if err := conn.Send(wire.Artifact{Name: "result", Kind: wire.ArtifactFile, Size: 4, Mode: 0o600}, file); err != nil {
		return err
	}
	return conn.Send(wire.Exit{Code: 17})
}

func TestSecondInterruptDisconnects(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	socket := filepath.Join(t.TempDir(), "core.sock")
	listener, err := listenTestSocket(ctx, socket)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = listener.Close() }()
	interrupts := make(chan os.Signal, 2)
	serverDone := make(chan error, 1)
	go func() {
		serverDone <- observeInterrupts(listener, interrupts)
	}()
	client := local.Client{Socket: socket}
	_, err = client.Call(ctx, &wire.Call{
		V: wire.Version, ID: "test", Verb: "tap", Cwd: "/", Args: json.RawMessage("{}"),
		Reply: wire.ReplyText, Output: wire.OutputJSON,
	}, nil, local.Streams{}, interrupts, nil)
	if !errors.Is(err, local.ErrInterrupted) {
		t.Errorf("call error = %v, want interrupted", err)
	}
	if serverErr := <-serverDone; serverErr != nil {
		t.Fatal(serverErr)
	}
}

func observeInterrupts(listener net.Listener, interrupts chan<- os.Signal) error {
	socket, err := listener.Accept()
	if err != nil {
		return err
	}
	defer func() { _ = socket.Close() }()
	unix, ok := socket.(*net.UnixConn)
	if !ok {
		return fmt.Errorf("expected Unix socket")
	}
	conn, err := wire.NewServerConn(unix, time.Now().Add(3*time.Second))
	if err != nil {
		return err
	}
	for _, expected := range []wire.Type{wire.TCall, wire.TStdinEOF, wire.TCancel} {
		frame, _, readErr := conn.Recv()
		if readErr != nil {
			return readErr
		}
		if frame.Type() != expected {
			return fmt.Errorf("frame %s, want %s", frame.Type(), expected)
		}
		if expected != wire.TCall {
			interrupts <- os.Interrupt
		}
	}
	var trailing [1]byte
	_, err = unix.Read(trailing[:])
	if !errors.Is(err, io.EOF) {
		return fmt.Errorf("expected disconnect after second interrupt, got %w", err)
	}
	return nil
}

func listenTestSocket(ctx context.Context, path string) (net.Listener, error) {
	var config net.ListenConfig
	listener, err := config.Listen(ctx, "unix", path)
	if err != nil {
		return nil, err
	}
	unix, ok := listener.(*net.UnixListener)
	if !ok {
		_ = listener.Close()
		return nil, errors.New("expected Unix listener")
	}
	if senderErr := boxapi.PassSenders(unix); senderErr != nil {
		_ = listener.Close()
		return nil, senderErr
	}
	return listener, nil
}

// TestACallMeetsASwitch is a call while an installer holds the core down: it says so, waits, and goes on with the new core.
func TestACallMeetsASwitch(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 20*time.Second)
	defer cancel()
	folder := t.TempDir()
	socket, lock := filepath.Join(folder, "core.sock"), filepath.Join(folder, "core-switch.lock")
	if err := os.WriteFile(lock, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	go func() {
		time.Sleep(700 * time.Millisecond)
		if err := os.Remove(lock); err != nil {
			done <- err
			return
		}
		listener, err := listenTestSocket(ctx, socket)
		if err != nil {
			done <- err
			return
		}
		defer func() { _ = listener.Close() }()
		done <- answerOnce(listener)
	}()
	var stderr bytes.Buffer
	client := local.Client{Socket: socket, Switch: lock}
	reply, err := client.Call(ctx, tapCall(), nil, local.Streams{Stderr: &stderr}, nil, nil)
	if serverErr := <-done; serverErr != nil {
		t.Fatal(serverErr)
	}
	if err != nil || reply.Code != 0 {
		t.Errorf("exit=%d, err=%v", reply.Code, err)
	}
	if said := stderr.String(); strings.Count(said, "\n") != 1 || !strings.Contains(said, "Frostline is updating") {
		t.Errorf("said %q, want one line that Frostline is updating", said)
	}
}

// TestACallDoesNotReachTheCoreThatIsStopped is a call in the moment between the installer's lock and the end of the old core: that core
// still listens, and would cut the call off.
func TestACallDoesNotReachTheCoreThatIsStopped(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 20*time.Second)
	defer cancel()
	folder := t.TempDir()
	socket, lock := filepath.Join(folder, "core.sock"), filepath.Join(folder, "core-switch.lock")
	if err := os.WriteFile(lock, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	old, err := listenTestSocket(ctx, socket)
	if err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	go func() {
		if reached, acceptErr := old.Accept(); acceptErr == nil {
			_ = reached.Close()
			done <- errors.New("the call reached the core that is being stopped")
			return
		}
		next, listenErr := listenTestSocket(ctx, socket)
		if listenErr == nil {
			defer func() { _ = next.Close() }()
			listenErr = os.Remove(lock)
		}
		if listenErr != nil {
			done <- listenErr
			return
		}
		done <- answerOnce(next)
	}()
	time.AfterFunc(700*time.Millisecond, func() { _ = old.Close() })
	reply, err := local.Client{Socket: socket, Switch: lock}.Call(ctx, tapCall(), nil, local.Streams{Stderr: io.Discard}, nil, nil)
	if serverErr := <-done; serverErr != nil {
		t.Fatal(serverErr)
	}
	if err != nil || reply.Code != 0 {
		t.Errorf("exit=%d, err=%v", reply.Code, err)
	}
}

// TestAnUpdateCutsACallOff is a call that ran when the installer stopped the core: the person hears why, and a cut call without an update
// keeps its own words.
func TestAnUpdateCutsACallOff(t *testing.T) {
	for name, update := range map[string]bool{"an update": true, "no update": false} {
		t.Run(name, func(t *testing.T) {
			folder := t.TempDir()
			socket, lock := filepath.Join(folder, "core.sock"), filepath.Join(folder, "core-switch.lock")
			listener, err := listenTestSocket(t.Context(), socket)
			if err != nil {
				t.Fatal(err)
			}
			defer func() { _ = listener.Close() }()
			go func() {
				if reached, acceptErr := listener.Accept(); acceptErr == nil {
					if update {
						_ = os.WriteFile(lock, nil, 0o600) //nolint:errcheck // the assertion below notices
					}
					_ = reached.Close()
				}
			}()
			_, err = local.Client{Socket: socket, Switch: lock}.Call(t.Context(), tapCall(), nil, local.Streams{Stderr: io.Discard}, nil, nil)
			if err == nil || strings.Contains(err.Error(), "an update of Frostline cut this command off") != update {
				t.Errorf("err = %v", err)
			}
		})
	}
}

// TestAnInterruptEndsTheWaitForTheNewCore is a person's Ctrl-C while an installer holds the core down: nothing was sent, so the first
// one is enough. The front catches the signal (cmd/frostline), so nothing else would end the command.
func TestAnInterruptEndsTheWaitForTheNewCore(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second)
	defer cancel()
	folder := t.TempDir()
	lock := filepath.Join(folder, "core-switch.lock")
	if err := os.WriteFile(lock, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	interrupts := make(chan os.Signal, 1)
	interrupts <- os.Interrupt
	client := local.Client{Socket: filepath.Join(folder, "core.sock"), Switch: lock}
	_, err := client.Call(ctx, tapCall(), nil, local.Streams{Stderr: io.Discard}, interrupts, nil)
	if !errors.Is(err, local.ErrInterrupted) || ctx.Err() != nil {
		t.Fatalf("err = %v, want the interrupt, at once", err)
	}
}

// TestAnInstallThatDidNotFinish is a call that meets a lock nobody releases: no wait, and the way out. One is too old, the other is from
// before the machine was switched off in the middle of the update.
func TestAnInstallThatDidNotFinish(t *testing.T) {
	for name, c := range map[string]struct{ age, up time.Duration }{
		"too old":              {3 * time.Minute, time.Hour},
		"older than the start": {90 * time.Second, time.Minute},
	} {
		t.Run(name, func(t *testing.T) {
			folder := t.TempDir()
			lock := filepath.Join(folder, "core-switch.lock")
			if err := os.WriteFile(lock, nil, 0o600); err != nil {
				t.Fatal(err)
			}
			old := time.Now().Add(-c.age)
			if err := os.Chtimes(lock, old, old); err != nil {
				t.Fatal(err)
			}
			var stderr bytes.Buffer
			client := local.Client{Socket: filepath.Join(folder, "core.sock"), Switch: lock, Booted: func() time.Time { return time.Now().Add(-c.up) }}
			_, err := client.Call(t.Context(), tapCall(), nil, local.Streams{Stderr: &stderr}, nil, nil)
			if !errors.Is(err, local.ErrSwitching) || !strings.Contains(err.Error(), "run the installer again") {
				t.Errorf("err = %v, want the way out of an unfinished install", err)
			}
			if stderr.Len() != 0 {
				t.Errorf("said %q before the refusal", &stderr)
			}
		})
	}
}

// TestTheSwitchLockIsTheInstallers holds the path to the one the installer makes.
func TestTheSwitchLockIsTheInstallers(t *testing.T) {
	installer, err := os.ReadFile("../../../stack/kit/install.sh")
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Contains(installer, []byte("install -o root -g root -m 0644 /dev/null "+local.SwitchLock+"'")) {
		t.Errorf("install.sh does not make %s", local.SwitchLock)
	}
	front := local.DefaultClient()
	if front.Switch != local.SwitchLock {
		t.Errorf("the front looks for a switch at %q, want %s", front.Switch, local.SwitchLock)
	}
	if at := front.Booted(); at.IsZero() || at.After(time.Now()) {
		t.Errorf("the front says that the machine started at %v", at)
	}
}

func tapCall() *wire.Call {
	return &wire.Call{
		V: wire.Version, ID: "test", Verb: "tap", Cwd: "/", Args: json.RawMessage("{}"),
		Reply: wire.ReplyText, Output: wire.OutputJSON,
	}
}

func answerOnce(listener net.Listener) error {
	socket, err := listener.Accept()
	if err != nil {
		return err
	}
	defer func() { _ = socket.Close() }()
	unix, ok := socket.(*net.UnixConn)
	if !ok {
		return errors.New("expected Unix socket")
	}
	conn, err := wire.NewServerConn(unix, time.Now().Add(3*time.Second))
	if err != nil {
		return err
	}
	for _, expected := range []wire.Type{wire.TCall, wire.TStdinEOF} {
		frame, _, readErr := conn.Recv()
		if readErr != nil {
			return readErr
		}
		if frame.Type() != expected {
			return fmt.Errorf("frame %s, want %s", frame.Type(), expected)
		}
	}
	if err := conn.Send(wire.Accepted{Call: "test"}); err != nil {
		return err
	}
	return conn.Send(wire.Exit{})
}

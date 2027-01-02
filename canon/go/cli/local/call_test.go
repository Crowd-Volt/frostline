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
	"slices"
	"strings"
	"testing"
	"time"

	boxapi "frostline/api/local"
	"frostline/api/wire"
	"frostline/cli/local"
	"frostline/schema"
)

// socketFolder is a folder for this test's sockets: a socket's path holds 108 bytes, and a checkout's own temporary folder with a
// test's long name in it is longer than that.
func socketFolder(t *testing.T) string {
	t.Helper()
	folder, err := os.MkdirTemp("/tmp", "flc") //nolint:usetesting // sun_path is shorter than long CI worktree paths.
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(folder) })
	return folder
}

func TestCallStreamsAndPassesDescriptors(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	socket := filepath.Join(socketFolder(t), "core.sock")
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
func TestAnotherVersionSaysTheWayOn(t *testing.T) {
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
		reply, err := (&local.Client{Socket: socket}).Call(t.Context(), call, nil, local.Streams{Stdout: io.Discard, Stderr: &stderr}, nil, nil)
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
func TestAnotherVersionOnlyForUsage(t *testing.T) {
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
	if _, err = (&local.Client{Socket: socket}).Call(t.Context(), call, nil, local.Streams{Stdout: io.Discard, Stderr: &stderr}, nil, nil); err != nil {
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
	socket := filepath.Join(socketFolder(t), "core.sock")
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
	folder := socketFolder(t)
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
	folder := socketFolder(t)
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
	reply, err := (&local.Client{Socket: socket, Switch: lock}).Call(ctx, tapCall(), nil, local.Streams{Stderr: io.Discard}, nil, nil)
	if serverErr := <-done; serverErr != nil {
		t.Fatal(serverErr)
	}
	if err != nil || reply.Code != 0 {
		t.Errorf("exit=%d, err=%v", reply.Code, err)
	}
}

// lockedCore is a core that answers one call while an installer's lock is there. The lock belongs to the account of the test.
func lockedCore(t *testing.T, age time.Duration) (socket, lock string, answered <-chan error) {
	t.Helper()
	folder := socketFolder(t)
	socket, lock = filepath.Join(folder, "core.sock"), filepath.Join(folder, "core-switch.lock")
	if err := os.WriteFile(lock, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	since := time.Now().Add(-age)
	if err := os.Chtimes(lock, since, since); err != nil {
		t.Fatal(err)
	}
	listener, err := listenTestSocket(t.Context(), socket)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = listener.Close() })
	done := make(chan error, 1)
	go func() { done <- answerOnce(listener) }()
	return socket, lock, done
}

// TestALockThatStopsNoCoreOfThisCall is a call whose own core answers although a lock is there: an update by another account of the box, which
// leaves this account's core running, and an install that ended without taking its lock away. MEASURED 12-23: they waited 8 to 15 s, and 2 minutes.
func TestALockThatStopsNoCoreOfThisCall(t *testing.T) {
	runs := func(context.Context) bool { return true }
	for name, c := range map[string]struct {
		client      local.Client
		age, within time.Duration
		says        bool
	}{
		"another account's update":  {local.Client{Account: os.Getuid() + 1, Runs: runs}, 0, 400 * time.Millisecond, false},
		"an install long dead":      {local.Client{Account: os.Getuid()}, 3 * time.Minute, 400 * time.Millisecond, false},
		"an install that died now ": {local.Client{Account: os.Getuid()}, 2*time.Minute - time.Second, 4 * time.Second, true},
	} {
		t.Run(name, func(t *testing.T) {
			ctx, cancel := context.WithTimeout(t.Context(), 20*time.Second)
			defer cancel()
			socket, lock, answered := lockedCore(t, c.age)
			c.client.Socket, c.client.Switch = socket, lock
			var stderr bytes.Buffer
			began := time.Now()
			reply, err := c.client.Call(ctx, tapCall(), nil, local.Streams{Stderr: &stderr}, nil, nil)
			if took := time.Since(began); err != nil || reply.Code != 0 || took > c.within {
				t.Fatalf("exit=%d, err=%v after %v", reply.Code, err, took)
			}
			if serverErr := <-answered; serverErr != nil {
				t.Error(serverErr)
			}
			if (stderr.Len() != 0) != c.says {
				t.Errorf("said %q", &stderr)
			}
		})
	}
}

// TestALockThatStopsThisCallsCore is the other side: the core still listens and the call must not reach it.
func TestALockThatStopsThisCallsCore(t *testing.T) {
	runs := func(context.Context) bool { return true }
	for name, client := range map[string]local.Client{
		"this account's update": {Account: os.Getuid(), Runs: runs},
		"another account's update, and this account's core does not run": {Account: os.Getuid() + 1, Runs: func(context.Context) bool { return false }},
	} {
		t.Run(name, func(t *testing.T) {
			socket, lock, answered := lockedCore(t, 0)
			client.Socket, client.Switch = socket, lock
			ctx, cancel := context.WithTimeout(t.Context(), 700*time.Millisecond)
			defer cancel()
			if _, err := client.Call(ctx, tapCall(), nil, local.Streams{Stderr: io.Discard}, nil, nil); err == nil {
				t.Error("the call went through under the lock")
			}
			select {
			case err := <-answered:
				t.Errorf("the call reached the core that is being stopped (%v)", err)
			default:
			}
		})
	}
}

// endsAtFirstWord ends a call that waits as soon as it says so.
type endsAtFirstWord struct {
	end func()
	bytes.Buffer
}

func (w *endsAtFirstWord) Write(said []byte) (int, error) {
	defer w.end()
	return w.Buffer.Write(said) //nolint:wrapcheck // a buffer never fails
}

// besideAnUpdate says for every command of the box's service whether it goes on while another account's update runs. A new command fails the
// test until it is put on one side: only one that cannot start a phone, by no argument and no detour, may go on.
var besideAnUpdate = map[bool][]string{
	true: {
		"app list", "autopsy", "device accessibility", "device appearance", "device ask", "device at", "device background-task", "device bluetooth", "device camera",
		"device clipboard", "device conditions", "device face-id", "device foreground", "device haptics", "device hold", "device home", "device keyboard", "device list",
		"device location", "device lock", "device media", "device memory", "device motion", "device posture", "device privacy", "device profile", "device push", "device release",
		"device rotate", "device shake", "device types", "device unlock", "device web", "expect", "gesture", "key", "live", "logs", "look", "record",
		"scene", "state list", "status", "swipe", "tap", "type", "version", "wait",
	},
	false: {
		"up", "down", "fork", "relaunch", "test", "run", "setup", "update", "wait --for cache-ready", "wait --for cache", "a command nobody knows",
		"app", "app add", "app remove", "artifacts", "device", "device claim", "device open-url", "device pause", "device resume",
		"device spawn", "device trust", "device untrust", "doctor", "frame", "gc", "help", "mcp", "net", "report", "state", "state clear",
		"state push", "state restore", "state rm", "state save", "token",
		"_admit", "_blob", "_cache-build", "_cache-kick", "_enroll", "_evidence", "_forward-agent", "_forward-ended", "_ls-prep", "_ocr",
		"_order-check", "_pool-refill", "_prewarm", "_ps", "_read-run", "_record-capture", "_runtime", "_scrub", "_session", "_shot",
		"_supervise", "_test-step", "_views-gc", "_warm-app", "_warm-wait",
	},
}

// TestAnotherAccountsUpdateHoldsWhatStartsAPhone is each of them beside another account's update, with this account's own core up.
func TestAnotherAccountsUpdateHoldsWhatStartsAPhone(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	for verb := range catalog.Verbs {
		if _, known := schema.CoreRoute(verb); known && slices.Contains(besideAnUpdate[true], verb) == slices.Contains(besideAnUpdate[false], verb) {
			t.Errorf("%s has to stand on one side of besideAnUpdate: can it start a phone?", verb)
		}
	}
	for goesOn, verbs := range besideAnUpdate {
		for _, verb := range verbs {
			t.Run(verb, func(t *testing.T) {
				socket, lock, answered := lockedCore(t, 0)
				client := local.Client{Socket: socket, Switch: lock, Account: os.Getuid() + 1, Runs: func(context.Context) bool { return true }}
				ctx, cancel := context.WithTimeout(t.Context(), 20*time.Second)
				defer cancel()
				call := tapCall()
				name, condition, _ := strings.Cut(verb, " --for ")
				call.Verb = wire.VerbName(name)
				if condition != "" {
					call.Args = json.RawMessage(`{"cond":["` + condition + `"]}`)
				}
				told := &endsAtFirstWord{end: cancel}
				_, err := client.Call(ctx, call, nil, local.Streams{Stderr: told}, nil, nil)
				if (err == nil) != goesOn {
					t.Fatalf("goes on: %v, want %v (%v)", err == nil, goesOn, err)
				}
				if !goesOn && !strings.Contains(told.String(), "Frostline is updating") {
					t.Errorf("waits without a reason: %q, %v", told, err)
				}
				if goesOn {
					if serverErr := <-answered; serverErr != nil {
						t.Error(serverErr)
					}
				}
			})
		}
	}
}

// TestAnInstallerThatDiesWhileACallWaits is a call that came while the lock was young. Once no installer can hold it, and no core answers, the
// call ends: nothing takes the lock away, and no core starts under it. MEASURED 12-23: it waited two minutes more.
func TestAnInstallerThatDiesWhileACallWaits(t *testing.T) {
	lock := filepath.Join(socketFolder(t), "core-switch.lock")
	if err := os.WriteFile(lock, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	since := time.Now().Add(-2*time.Minute + time.Second)
	if err := os.Chtimes(lock, since, since); err != nil {
		t.Fatal(err)
	}
	client := local.Client{
		Socket: filepath.Join(filepath.Dir(lock), "core.sock"), Switch: lock, Account: os.Getuid(),
		Wake: func(context.Context) error { return errors.New("the unit's condition is not met") },
	}
	ctx, cancel := context.WithTimeout(t.Context(), 20*time.Second)
	defer cancel()
	began := time.Now()
	_, err := client.Call(ctx, tapCall(), nil, local.Streams{Stderr: io.Discard}, nil, nil)
	if took := time.Since(began); !errors.Is(err, local.ErrSwitching) || took < 500*time.Millisecond || took > 5*time.Second {
		t.Errorf("after %v: %v", took, err)
	}
}

// TestTheWaitWakesTheNewCore is a switch that ended without the socket started: the call that waits starts it. Its channel for Ctrl-C is
// closed, as after a front's own end, and that is no Ctrl-C.
func TestTheWaitWakesTheNewCore(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 20*time.Second)
	defer cancel()
	folder := socketFolder(t)
	socket, lock := filepath.Join(folder, "core.sock"), filepath.Join(folder, "core-switch.lock")
	if err := os.WriteFile(lock, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	time.AfterFunc(300*time.Millisecond, func() { _ = os.Remove(lock) })
	answered := make(chan error, 1)
	client := local.Client{Socket: socket, Switch: lock, Wake: func(context.Context) error {
		listener, err := listenTestSocket(ctx, socket)
		if err != nil {
			return err
		}
		go func() {
			defer func() { _ = listener.Close() }()
			answered <- answerOnce(listener)
		}()
		return nil
	}}
	interrupts := make(chan os.Signal)
	close(interrupts)
	reply, err := client.Call(ctx, tapCall(), nil, local.Streams{Stderr: io.Discard}, interrupts, nil)
	if err != nil || reply.Code != 0 {
		t.Fatalf("exit=%d, err=%v", reply.Code, err)
	}
	if serverErr := <-answered; serverErr != nil {
		t.Error(serverErr)
	}
}

// TestAnUpdateCutsACallOff is a call that ran when the installer stopped the core: the person hears why. A call that ends for another reason
// keeps its own words, also while a lock is there.
func TestAnUpdateCutsACallOff(t *testing.T) {
	for name, c := range map[string]struct {
		answer  wire.Frame    // before the connection ends
		age     time.Duration // of the lock
		account int           // whose client it is; the lock is the test's own
		lock    bool
		says    bool
	}{
		"an update":                      {account: os.Getuid(), lock: true, says: true},
		"no update":                      {account: os.Getuid()},
		"a lock of an install long dead": {account: os.Getuid(), lock: true, age: 10 * time.Minute},
		"another account's update":       {account: os.Getuid() + 1, lock: true},
		"output that nobody takes":       {account: os.Getuid(), lock: true, answer: wire.Out{B64: []byte("x")}},
	} {
		t.Run(name, func(t *testing.T) {
			folder := socketFolder(t)
			socket, lock := filepath.Join(folder, "core.sock"), filepath.Join(folder, "core-switch.lock")
			listener, err := listenTestSocket(t.Context(), socket)
			if err != nil {
				t.Fatal(err)
			}
			defer func() { _ = listener.Close() }()
			go func() {
				reached, acceptErr := listener.Accept()
				if acceptErr != nil {
					return
				}
				if c.lock {
					_ = os.WriteFile(lock, nil, 0o600) //nolint:errcheck // the assertion below notices
					_ = os.Chtimes(lock, time.Now().Add(-c.age), time.Now().Add(-c.age))
				}
				if unix, ok := reached.(*net.UnixConn); ok && c.answer != nil {
					if conn, connErr := wire.NewServerConn(unix, time.Now().Add(3*time.Second)); connErr == nil {
						_, _, _ = conn.Recv()
						_ = conn.Send(c.answer)
					}
				}
				_ = reached.Close()
			}()
			client := local.Client{Socket: socket, Switch: lock, Account: c.account}
			nobody, taken := io.Pipe()
			_ = nobody.Close()
			var stderr bytes.Buffer
			_, err = client.Call(t.Context(), tapCall(), nil, local.Streams{Stdout: taken, Stderr: &stderr}, nil, nil)
			if stderr.Len() != 0 {
				t.Errorf("said %q beside the error", &stderr)
			}
			if err == nil || strings.Contains(err.Error(), "an update of Frostline cut this command off") != c.says {
				t.Errorf("err = %v", err)
			}
			if (c.answer != nil) != errors.Is(err, io.ErrClosedPipe) {
				t.Errorf("err = %v, want the closed output exactly when something was written", err)
			}
		})
	}
}

// TestAKilledUpdateNamesTheWayBack is a core that does not answer, or ends under a call, on a machine where an installer was killed.
func TestAKilledUpdateNamesTheWayBack(t *testing.T) {
	for name, c := range map[string]struct{ killed, answers bool }{
		"no core, and an update was killed":    {killed: true},
		"a core that ends, after such a kill":  {killed: true, answers: true},
		"no core, and nothing was killed":      {},
		"a core that ends, and nothing before": {answers: true},
	} {
		t.Run(name, func(t *testing.T) {
			folder := socketFolder(t)
			socket, lock := filepath.Join(folder, "core.sock"), filepath.Join(folder, "core-switch.lock")
			if c.killed {
				if err := os.Symlink(filepath.Join(folder, "frostline-switch-7-kit"), lock); err != nil {
					t.Fatal(err)
				}
			}
			if c.answers {
				listener, err := listenTestSocket(t.Context(), socket)
				if err != nil {
					t.Fatal(err)
				}
				defer func() { _ = listener.Close() }()
				go func() {
					if reached, acceptErr := listener.Accept(); acceptErr == nil {
						_ = reached.Close()
					}
				}()
			}
			client := local.Client{Socket: socket, Switch: lock, Account: os.Getuid()}
			_, err := client.Call(t.Context(), tapCall(), nil, local.Streams{}, nil, nil)
			if err == nil || strings.Contains(err.Error(), "run frostline update --rollback") != c.killed {
				t.Errorf("err = %v", err)
			}
		})
	}
}

// TestACutInstallIsSaidWithoutItsLock is an install over 0.2.0 that was killed: its unit took the lock away, and only the mark is left. The
// reason comes first, and the error stays the one it was. An answer that arrived says nothing of it.
func TestACutInstallIsSaidWithoutItsLock(t *testing.T) {
	for name, c := range map[string]struct{ listens, answers, cut bool }{
		"no core":                        {cut: true},
		"a core that ends":               {listens: true, cut: true},
		"a core that answers":            {listens: true, answers: true, cut: true},
		"no core, and nothing cut off":   {},
		"a core that ends, nothing else": {listens: true},
	} {
		t.Run(name, func(t *testing.T) {
			folder := socketFolder(t)
			socket := filepath.Join(folder, "core.sock")
			if c.listens {
				listener, err := listenTestSocket(t.Context(), socket)
				if err != nil {
					t.Fatal(err)
				}
				defer func() { _ = listener.Close() }()
				go func() {
					if c.answers {
						_ = answerWith(listener, wire.Exit{Code: 20}, func() error { return nil })
					} else if reached, acceptErr := listener.Accept(); acceptErr == nil {
						_ = reached.Close()
					}
				}()
			}
			client := local.Client{Socket: socket, Switch: filepath.Join(folder, "core-switch.lock"), Account: os.Getuid(), CutInstall: func() (string, string) {
				if !c.cut {
					return "", ""
				}
				return "the last install did not finish", "run it again"
			}, Ended: func(context.Context) string { return "it runs another kit" }}
			_, err := client.Call(t.Context(), tapCall(), nil, local.Streams{}, nil, nil)
			if (err == nil) != c.answers {
				t.Fatalf("err = %v", err)
			}
			if err != nil && strings.HasPrefix(err.Error(), "the last install did not finish. What finishes it: run it again (") != c.cut {
				t.Errorf("err = %v", err)
			}
			if err != nil && strings.HasSuffix(err.Error(), "it runs another kit") == c.cut {
				t.Errorf("err = %v, want the core's own reason exactly when no install was cut off", err)
			}
			if err != nil && !c.listens && !errors.Is(err, os.ErrNotExist) {
				t.Errorf("err = %v lost its cause", err)
			}
		})
	}
	if local.DefaultClient().CutInstall == nil {
		t.Error("the front does not ask the installer's mark")
	}
}

// TestAFaultAfterACutInstallNamesIt is the core of the kit before, that still answers after an install was killed: a failure that reads like a
// fault of Frostline has the reason beside it, an answer of the phone stands alone.
func TestAFaultAfterACutInstallNamesIt(t *testing.T) {
	for code, says := range map[int]bool{0: false, 1: false, 7: false, 8: true, 16: false, 20: true, 21: true, 22: true, 125: false} {
		for _, cut := range []bool{true, false} {
			t.Run(fmt.Sprintf("exit %d, cut off %t", code, cut), func(t *testing.T) {
				folder := socketFolder(t)
				socket := filepath.Join(folder, "core.sock")
				listener, err := listenTestSocket(t.Context(), socket)
				if err != nil {
					t.Fatal(err)
				}
				defer func() { _ = listener.Close() }()
				served := make(chan error, 1)
				go func() { served <- answerWith(listener, wire.Exit{Code: code}, func() error { return nil }) }()
				var stderr bytes.Buffer
				client := local.Client{Socket: socket, Switch: filepath.Join(folder, "core-switch.lock"), Account: os.Getuid(), CutInstall: func() (string, string) {
					if !cut {
						return "", ""
					}
					return "the last install did not finish", "run it again"
				}}
				reply, err := client.Call(t.Context(), tapCall(), nil, local.Streams{Stderr: &stderr}, nil, nil)
				if serverErr := <-served; serverErr != nil {
					t.Fatal(serverErr)
				}
				if err != nil || reply.Code != code {
					t.Errorf("exit=%d, err=%v", reply.Code, err)
				}
				want := ""
				if says && cut {
					want = "frostline: the last install did not finish. What finishes it: run it again\n"
				}
				if stderr.String() != want {
					t.Errorf("said %q, want %q", &stderr, want)
				}
			})
		}
	}
}

// TestACallThatFailsUnderAnUpdateSaysSo is a call that got its answer from a core that is being stopped, in the words of the step that was
// stopped with it. A good answer, and a failure without an update or beside another account's, stand alone.
func TestACallThatFailsUnderAnUpdateSaysSo(t *testing.T) {
	for name, c := range map[string]struct {
		account, code int
		lock, says    bool
	}{
		"it failed":                             {account: os.Getuid(), code: 20, lock: true, says: true},
		"it went well":                          {account: os.Getuid(), lock: true},
		"it failed without an update":           {account: os.Getuid(), code: 20},
		"it failed beside another's own update": {account: os.Getuid() + 1, code: 20, lock: true},
	} {
		t.Run(name, func(t *testing.T) {
			folder := socketFolder(t)
			socket, lock := filepath.Join(folder, "core.sock"), filepath.Join(folder, "core-switch.lock")
			listener, err := listenTestSocket(t.Context(), socket)
			if err != nil {
				t.Fatal(err)
			}
			defer func() { _ = listener.Close() }()
			served := make(chan error, 1)
			go func() {
				served <- answerWith(listener, wire.Exit{Code: c.code}, func() error {
					if !c.lock {
						return nil
					}
					return os.WriteFile(lock, nil, 0o600)
				})
			}()
			var stderr bytes.Buffer
			reply, err := (&local.Client{Socket: socket, Switch: lock, Account: c.account}).Call(t.Context(), tapCall(), nil, local.Streams{Stderr: &stderr}, nil, nil)
			if serverErr := <-served; serverErr != nil {
				t.Fatal(serverErr)
			}
			if err != nil || reply.Code != c.code {
				t.Errorf("exit=%d, err=%v", reply.Code, err)
			}
			if strings.Contains(stderr.String(), "an update of Frostline began while this command ran") != c.says {
				t.Errorf("said %q", &stderr)
			}
		})
	}
}

// TestAnInterruptEndsTheWaitForTheNewCore is a person's Ctrl-C while an installer holds the core down: nothing was sent, so the first
// one is enough. The front catches the signal (cmd/frostline), so nothing else would end the command.
func TestAnInterruptEndsTheWaitForTheNewCore(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second)
	defer cancel()
	folder := socketFolder(t)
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
			folder := socketFolder(t)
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
			if !errors.Is(err, local.ErrSwitching) || !strings.Contains(err.Error(), "run the same install command again") || strings.Contains(err.Error(), "connect to") {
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
	for _, line := range []string{"lock=" + local.SwitchLock + ";", `chown "$3" "/run/$mine"`, `sh -c "$CORE_HOLD_SH" _ "$$" "$PREFIX" "$ACCOUNT_UID"`} {
		if !bytes.Contains(installer, []byte(line)) {
			t.Errorf("install.sh does not make %s for the account whose core it stops: no %s", local.SwitchLock, line)
		}
	}
	front := local.DefaultClient()
	if front.Account != os.Getuid() || front.Runs == nil {
		t.Errorf("the front does not say whose it is (%d), or cannot tell whether its core runs", front.Account)
	}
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
	return answerWith(listener, wire.Exit{}, func() error { return nil })
}

// answerWith serves one call and does MEANWHILE between its acceptance and its EXIT.
func answerWith(listener net.Listener, exit wire.Exit, meanwhile func() error) error {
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
	if err := meanwhile(); err != nil {
		return err
	}
	return conn.Send(exit)
}

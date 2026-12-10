//go:build linux

package main

import (
	"context"
	"crypto/sha256"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/adapters/ctrl"
	"frostline/adapters/hostfacts"
	"frostline/api/local"
	"frostline/api/wire"
)

const (
	testBrokerSession = "agent-test-session"
	testBrokerEpoch   = "0123456789abcdef0123456789abcdef"
)

func brokerCall(verb wire.VerbName, args string) wire.Call {
	return wire.Call{
		V: wire.Version, ID: "broker-test", Verb: verb, Device: "device-1",
		Cwd: "/", Reply: wire.ReplyTyped, Output: wire.OutputJSON, Args: json.RawMessage(args),
	}
}

func TestDeviceBrokerAdmissionGuards(t *testing.T) {
	t.Parallel()
	valid := brokerCall("device-ping", `{"session":"agent-test-session"}`)
	resolveCalls := 0
	b := deviceBroker{
		coreUID: 1001, deviceUID: 1002,
		resolve: func(context.Context, wire.DeviceID, ctrl.SessionKey) (hostfacts.ControlEndpoint, error) {
			resolveCalls++
			return hostfacts.ControlEndpoint{}, ctrl.ErrStale
		},
	}
	for _, sender := range []*wire.Sender{nil, {UID: 1002}, {UID: 0}} {
		requireBrokerFailure(t, b.reply(t.Context(), sender, &valid), wire.CodeDenied)
	}
	for _, test := range []struct {
		alter func(*wire.Call)
		name  string
	}{
		{name: "missing device", alter: func(c *wire.Call) { c.Device = "" }},
		{name: "device path", alter: func(c *wire.Call) { c.Device = "../other" }},
		{name: "device leading hyphen", alter: func(c *wire.Call) { c.Device = "-device" }},
		{name: "device control byte", alter: func(c *wire.Call) { c.Device = "device\n" }},
		{name: "oversized device", alter: func(c *wire.Call) { c.Device = wire.DeviceID(strings.Repeat("a", 17)) }},
		{name: "oversized args", alter: func(c *wire.Call) { c.Args = append(c.Args, strings.Repeat(" ", brokerArgsMax)...) }},
		{name: "fd", alter: func(c *wire.Call) { c.FDs = []wire.FDSpec{{Name: "payload", Kind: wire.FDInFile}} }},
		{name: "env", alter: func(c *wire.Call) { c.Env = map[string]string{"PATH": "/tmp"} }},
		{name: "flow env", alter: func(c *wire.Call) { c.FlowEnv = map[string]string{"TOKEN": "test"} }},
		{name: "launch secrets", alter: func(c *wire.Call) { c.LaunchSecrets = map[string]string{"TOKEN": "test"} }},
		{name: "cwd", alter: func(c *wire.Call) { c.Cwd = "/tmp" }},
		{name: "origin", alter: func(c *wire.Call) { c.Origin = "mcp" }},
		{name: "deadline", alter: func(c *wire.Call) { c.DeadlineMS = 100 }},
		{name: "run owner only", alter: func(c *wire.Call) { c.RunOwnerOnly = true }},
		{name: "tty", alter: func(c *wire.Call) { c.TTY.Stdout = true }},
		{name: "reply mode", alter: func(c *wire.Call) { c.Reply = wire.ReplyText }},
		{name: "output mode", alter: func(c *wire.Call) { c.Output = wire.OutputHuman }},
		{name: "arbitrary method", alter: func(c *wire.Call) { c.Verb = "device-exec" }},
		{name: "path field", alter: func(c *wire.Call) { c.Args = json.RawMessage(`{"session":"agent-test-session","path":"/tmp"}`) }},
		{name: "null field", alter: func(c *wire.Call) { c.Args = json.RawMessage(`{"session":null}`) }},
		{name: "escaped duplicate", alter: func(c *wire.Call) { c.Args = json.RawMessage(`{"session":"a","sessio\u006e":"b"}`) }},
		{name: "key casing", alter: func(c *wire.Call) { c.Args = json.RawMessage(`{"Session":"agent-test-session"}`) }},
		{name: "session path", alter: func(c *wire.Call) { c.Args = json.RawMessage(`{"session":"../other"}`) }},
		{name: "wrong field type", alter: func(c *wire.Call) { c.Args = json.RawMessage(`{"session":7}`) }},
		{name: "zero generation", alter: func(c *wire.Call) {
			*c = brokerCall("device-tree", `{"session":"agent-test-session","epoch":"`+testBrokerEpoch+`","generation":0,"all_nodes":false,"hit":false}`)
		}},
		{name: "invalid epoch", alter: func(c *wire.Call) {
			*c = brokerCall("device-tree", `{"session":"agent-test-session","epoch":"stale","generation":1,"all_nodes":false,"hit":false}`)
		}},
		{name: "null boolean", alter: func(c *wire.Call) {
			*c = brokerCall("device-tree", `{"session":"agent-test-session","epoch":"`+testBrokerEpoch+`","generation":1,"all_nodes":null,"hit":false}`)
		}},
		{name: "mistyped boolean", alter: func(c *wire.Call) {
			*c = brokerCall("device-tree", `{"session":"agent-test-session","epoch":"`+testBrokerEpoch+`","generation":1,"all_nodes":7,"hit":false}`)
		}},
		{name: "wait below floor", alter: func(c *wire.Call) {
			*c = brokerCall("device-present-wait", `{"session":"agent-test-session","epoch":"`+testBrokerEpoch+`","generation":1,"after":0,"timeout_ms":0}`)
		}},
		{name: "wait above cap", alter: func(c *wire.Call) {
			*c = brokerCall("device-present-wait", `{"session":"agent-test-session","epoch":"`+testBrokerEpoch+`","generation":1,"after":0,"timeout_ms":1001}`)
		}},
	} {
		t.Run(test.name, func(t *testing.T) {
			call := valid
			test.alter(&call)
			requireBrokerFailure(t, b.reply(t.Context(), &wire.Sender{UID: b.coreUID}, &call), wire.CodeUsage)
		})
	}
	if resolveCalls != 0 {
		t.Fatal("an inadmissible request resolved a device")
	}
}

type retryTestAcceptor struct {
	*net.UnixListener
	accept func() (*net.UnixConn, error)
}

func (l retryTestAcceptor) AcceptUnix() (*net.UnixConn, error) { return l.accept() }

func TestDeviceBrokerRetriesResourcePressure(t *testing.T) {
	t.Parallel()
	uid := uint32(os.Getuid()) //nolint:gosec // nonnegative kernel UID
	listener := brokerListener(t)
	b := deviceBroker{coreUID: uid, resolve: func(context.Context, wire.DeviceID, ctrl.SessionKey) (hostfacts.ControlEndpoint, error) {
		return hostfacts.ControlEndpoint{}, ctrl.ErrStale
	}}
	transient := []error{syscall.EMFILE, syscall.ENFILE, syscall.ENOBUFS, syscall.ENOMEM, syscall.ECONNABORTED}
	attempts := 0
	var failedAt time.Time
	serveTestBroker(t, b, retryTestAcceptor{UnixListener: listener, accept: func() (*net.UnixConn, error) {
		if attempts > 0 && attempts <= len(transient) && time.Since(failedAt) < brokerRetryFirst<<(attempts-1) {
			t.Error("transient accept failure did not back off")
		}
		if attempts < len(transient) {
			errno := transient[attempts]
			attempts++
			failedAt = time.Now()
			return nil, &net.OpError{Op: "accept", Err: os.NewSyscallError("accept4", errno)}
		}
		attempts++
		return listener.AcceptUnix()
	}})
	call := brokerCall("device-ping", `{"session":"agent-test-session"}`)
	requireBrokerFailure(t, brokerRoundTrip(t, listener, &call), wire.CodeStaleSession)
}

func TestDeviceBrokerPreparesListenerCredentials(t *testing.T) {
	t.Parallel()
	if os.Getuid() == 0 {
		t.Skip("the production broker refuses to run as root")
	}
	uid := uint32(os.Getuid()) //nolint:gosec // nonnegative kernel UID
	listener := testUnixListener(t, shortSocket(t))
	raw, err := listener.SyscallConn()
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(t.Context())
	done := make(chan error, 1)
	go func() {
		done <- ServeDeviceBroker(ctx, listener, uid+1, uid, func(context.Context, wire.DeviceID, ctrl.SessionKey) (hostfacts.ControlEndpoint, error) {
			return hostfacts.ControlEndpoint{}, ctrl.ErrStale
		})
	}()
	t.Cleanup(func() {
		cancel()
		if err := <-done; !errors.Is(err, context.Canceled) {
			t.Errorf("broker shutdown: %v", err)
		}
	})
	deadline := time.Now().Add(time.Second)
	for time.Now().Before(deadline) {
		var creds, pidfd int
		if err := raw.Control(func(fd uintptr) {
			creds, _ = syscall.GetsockoptInt(int(fd), syscall.SOL_SOCKET, syscall.SO_PASSCRED)
			pidfd, _ = syscall.GetsockoptInt(int(fd), syscall.SOL_SOCKET, 76) // SO_PASSPIDFD, Linux 6.5
		}); err != nil {
			t.Fatal(err)
		}
		if creds == 1 && pidfd == 1 {
			return
		}
		time.Sleep(time.Millisecond)
	}
	t.Fatal("broker did not enable sender credentials on the inherited listener")
}

func TestDeviceBrokerStopsOnTerminalAcceptError(t *testing.T) {
	t.Parallel()
	listener := brokerListener(t)
	b := deviceBroker{}
	ctx, cancel := context.WithTimeout(t.Context(), time.Second)
	defer cancel()
	if err := b.serve(ctx, retryTestAcceptor{UnixListener: listener, accept: func() (*net.UnixConn, error) {
		return nil, net.ErrClosed
	}}); !errors.Is(err, net.ErrClosed) {
		t.Fatalf("terminal accept error: %v", err)
	}
}

func TestDeviceBrokerCancellationClosesInFlightRead(t *testing.T) {
	t.Parallel()
	uid := uint32(os.Getuid()) //nolint:gosec // nonnegative kernel UID
	listener := brokerListener(t)
	_ = dialTestBroker(t, listener)
	conn, err := listener.AcceptUnix()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	done := make(chan struct{})
	go func() {
		defer close(done)
		deviceBroker{coreUID: uid}.serveConn(ctx, conn)
	}()
	cancel()
	select {
	case <-done:
	case <-time.After(500 * time.Millisecond):
		t.Fatal("cancellation left the broker waiting for the first frame")
	}
}

func TestDeviceBrokerRejectsInvalidActivation(t *testing.T) {
	t.Parallel()
	listener := brokerListener(t)
	uid := uint32(os.Getuid()) //nolint:gosec // nonnegative kernel UID
	resolver := func(context.Context, wire.DeviceID, ctrl.SessionKey) (hostfacts.ControlEndpoint, error) {
		return hostfacts.ControlEndpoint{}, ctrl.ErrStale
	}
	for _, test := range []struct {
		listener     *net.UnixListener
		resolver     DeviceBrokerResolver
		name         string
		core, device uint32
	}{
		{name: "root core", core: 0, device: uid, listener: listener, resolver: resolver},
		{name: "root device", core: uid, device: 0, listener: listener, resolver: resolver},
		{name: "same UID", core: uid, device: uid, listener: listener, resolver: resolver},
		{name: "wrong device UID", core: uid, device: uid + 1, listener: listener, resolver: resolver},
		{name: "missing resolver", core: uid + 1, device: uid, listener: listener, resolver: nil},
		{name: "missing listener", core: uid + 1, device: uid, listener: nil, resolver: resolver},
	} {
		t.Run(test.name, func(t *testing.T) {
			ctx, cancel := context.WithCancel(t.Context())
			cancel()
			if err := ServeDeviceBroker(ctx, test.listener, test.core, test.device, test.resolver); !errors.Is(err, errBrokerConfig) {
				t.Fatalf("activation got %v, want invalid configuration", err)
			}
		})
	}
}

func TestDeviceBrokerIdentityRequiresDistinctUnprivilegedUIDs(t *testing.T) {
	t.Parallel()
	for _, test := range []struct {
		uid, effective int
		core, device   uint32
		ok             bool
	}{
		{1001, 1001, 1002, 1001, true},
		{0, 0, 1002, 0, false},
		{1001, 1001, 0, 1001, false},
		{1001, 1001, 1001, 1001, false},
		{1001, 1001, 1003, 1002, false},
		{1001, 0, 1002, 1001, false},
	} {
		if got := brokerCredentialsMatch(test.uid, test.effective, test.core, test.device); got != test.ok {
			t.Errorf("broker identity check for %+v = %v", test, got)
		}
	}
}

func TestDeviceBrokerConnectionRequiresCoreUID(t *testing.T) {
	t.Parallel()
	uid := uint32(os.Getuid()) //nolint:gosec // nonnegative kernel UID
	listener := brokerListener(t)
	want := deviceBroker{coreUID: uid + 1}
	serveTestBroker(t, want, listener)
	client := dialTestBroker(t, listener)
	// A missing response means the connection closed before broker framing.
	if err := client.SetReadDeadline(time.Now().Add(500 * time.Millisecond)); err != nil {
		t.Fatal(err)
	}
	var first [1]byte
	if _, err := client.Unix().Read(first[:]); !errors.Is(err, io.EOF) {
		t.Fatalf("connection from wrong UID stayed open: %v", err)
	}
}

func TestDeviceBrokerAdmissionDeadline(t *testing.T) {
	t.Parallel()
	uid := uint32(os.Getuid()) //nolint:gosec // nonnegative kernel UID
	listener := brokerListener(t)
	serveTestBroker(t, deviceBroker{coreUID: uid}, listener)
	client := dialTestBroker(t, listener)
	var first [1]byte
	if _, err := client.Unix().Read(first[:]); !errors.Is(err, io.EOF) {
		t.Fatalf("idle admitted connection did not close: %v", err)
	}
}

func TestDeviceBrokerRejectsInputDescriptors(t *testing.T) {
	t.Parallel()
	uid := uint32(os.Getuid()) //nolint:gosec // nonnegative kernel UID
	listener := brokerListener(t)
	serveTestBroker(t, deviceBroker{
		coreUID: uid, deviceUID: uid,
		resolve: func(context.Context, wire.DeviceID, ctrl.SessionKey) (hostfacts.ControlEndpoint, error) {
			t.Error("a descriptor-bearing request reached the resolver")
			return hostfacts.ControlEndpoint{}, ctrl.ErrStale
		},
	}, listener)
	file, err := os.CreateTemp(t.TempDir(), "payload")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = file.Close() })
	call := brokerCall("device-ping", `{"session":"agent-test-session"}`)
	call.FDs = []wire.FDSpec{{Name: "payload", Kind: wire.FDInFile}}
	client := dialTestBroker(t, listener)
	if sendErr := client.Send(call, file); sendErr != nil {
		t.Fatal(sendErr)
	}
	frame, files, err := client.Recv()
	for _, received := range files {
		_ = received.Close()
	}
	exit, ok := frame.(wire.Exit)
	if err != nil || !ok || len(files) != 0 {
		t.Fatalf("expected a descriptor-free refusal, got %T, %d descriptors, %v", frame, len(files), err)
	}
	requireBrokerFailure(t, exit, wire.CodeUsage)
	entries, err := os.ReadDir("/proc/self/fd")
	if err != nil {
		t.Fatal(err)
	}
	opened := 0
	for _, entry := range entries {
		if name, readErr := os.Readlink("/proc/self/fd/" + entry.Name()); readErr == nil && name == file.Name() {
			opened++
		}
	}
	if opened != 1 {
		t.Fatalf("open handles to the payload = %d, want just the caller handle", opened)
	}
}

func TestDeviceBrokerBoundsConcurrentAdmission(t *testing.T) {
	t.Parallel()
	uid := uint32(os.Getuid()) //nolint:gosec // nonnegative kernel UID
	listener := brokerListener(t)
	admitted := make(chan struct{}, brokerConcurrency+1)
	release := make(chan struct{}, 1)
	resolver := func(ctx context.Context, _ wire.DeviceID, _ ctrl.SessionKey) (hostfacts.ControlEndpoint, error) {
		admitted <- struct{}{}
		select {
		case <-ctx.Done():
		case <-release:
		}
		return hostfacts.ControlEndpoint{}, ctrl.ErrStale
	}
	serveTestBroker(t, deviceBroker{coreUID: uid, deviceUID: uid, resolve: resolver}, listener)
	ping := brokerCall("device-ping", `{"session":"agent-test-session"}`)
	waitForAdmission := func() {
		t.Helper()
		select {
		case <-admitted:
		case <-time.After(3 * time.Second):
			t.Fatal("device call did not reach the resolver within its admission window")
		}
	}
	for range brokerConcurrency {
		if err := dialTestBroker(t, listener).Send(ping); err != nil {
			t.Fatal(err)
		}
		waitForAdmission()
	}
	if err := dialTestBroker(t, listener).Send(ping); err != nil {
		t.Fatal(err)
	}
	select {
	case <-admitted:
		t.Fatal("broker admitted an extra concurrent connection")
	case <-time.After(150 * time.Millisecond):
	}
	release <- struct{}{}
	waitForAdmission()
}

func TestDeviceBrokerTransportAndResidentFence(t *testing.T) {
	t.Parallel()
	uid := uint32(os.Getuid()) //nolint:gosec // nonnegative kernel UID
	resident := brokerResident(t)
	methods := make(chan string, 16)
	replies := make(chan string, 16)
	go serveTestResident(resident, methods, replies)
	endpoint := hostfacts.ControlEndpoint{
		Root: filepath.Dir(filepath.Dir(resident.Addr().String())),
		Key:  testBrokerSession, UID: uid,
		PID: hostfacts.SupervisorPID(os.Getpid()), //nolint:gosec // Linux process IDs fit an int32
	}
	resolver := func(ctx context.Context, device wire.DeviceID, session ctrl.SessionKey) (hostfacts.ControlEndpoint, error) {
		if deadline, ok := ctx.Deadline(); !ok || time.Until(deadline) > 10*time.Second ||
			device != "device-1" || session != testBrokerSession {
			return hostfacts.ControlEndpoint{}, errors.New("unfenced lookup")
		}
		return endpoint, nil
	}
	// A production listener requires two different UIDs. Exercise kernel framing
	// here using this test process as both ends and test the production guard separately.
	listener := brokerListener(t)
	serveTestBroker(t, deviceBroker{coreUID: uid, deviceUID: uid, resolve: resolver}, listener)
	ping := brokerCall("device-ping", `{"session":"agent-test-session"}`)
	identity := `{"session":"agent-test-session","epoch":"` + testBrokerEpoch + `","generation":1,"v":2}`
	replies <- identity
	if got := brokerRoundTrip(t, listener, &ping); got.Code != 0 || string(got.Result) != identity || <-methods != "ping" {
		t.Fatalf("unexpected identity reply: %+v", got)
	}
	replies <- strings.Replace(identity, testBrokerSession, "other-session", 1)
	requireBrokerFailure(t, brokerRoundTrip(t, listener, &ping), wire.CodeStaleSession)
	<-methods

	const fence = `{"session":"agent-test-session","epoch":"` + testBrokerEpoch + `","generation":1,`
	tree := brokerCall("device-tree", fence+`"all_nodes":true,"hit":false}`)
	wait := brokerCall("device-present-wait", fence+`"after":0,"timeout_ms":100}`)
	for _, test := range []struct {
		call   *wire.Call
		method string
		result string
	}{{&tree, "tree", `{"nodes":[]}`}, {&wait, "present_wait", `{"count":2}`}, {&wait, "present_wait", `{"count":null}`}} {
		replies <- identity
		replies <- test.result
		replies <- identity
		if got := brokerRoundTrip(t, listener, test.call); got.Code != 0 || string(got.Result) != test.result {
			t.Fatalf("unexpected %s reply: %+v", test.method, got)
		}
		if first, action, last := <-methods, <-methods, <-methods; first != "ping" || action != test.method || last != "ping" {
			t.Fatalf("wrong dispatch sequence: %q %q %q", first, action, last)
		}
	}
	changed := strings.Replace(identity, `"generation":1`, `"generation":2`, 1)
	replies <- changed
	requireBrokerFailure(t, brokerRoundTrip(t, listener, &tree), wire.CodeStaleSession)
	if action := <-methods; action != "ping" || len(methods) != 0 {
		t.Fatalf("stale request reached the resident operation: %q", action)
	}
	replies <- identity
	replies <- `{"nodes":"` + strings.Repeat("a", brokerResultMax) + `"}`
	replies <- identity
	requireBrokerFailure(t, brokerRoundTrip(t, listener, &tree), wire.CodeDeviceFailure)
	<-methods
	<-methods
	<-methods

	for _, endpointChange := range []func(*hostfacts.ControlEndpoint){
		func(e *hostfacts.ControlEndpoint) { e.Key = "other-session" },
		func(e *hostfacts.ControlEndpoint) { e.UID++ },
	} {
		other := endpoint
		endpointChange(&other)
		b := deviceBroker{coreUID: uid, deviceUID: uid, resolve: func(context.Context, wire.DeviceID, ctrl.SessionKey) (hostfacts.ControlEndpoint, error) {
			return other, nil
		}}
		requireBrokerFailure(t, b.reply(t.Context(), &wire.Sender{UID: uid}, &ping), wire.CodeStaleSession)
	}
	b := deviceBroker{coreUID: uid, deviceUID: uid, resolve: func(context.Context, wire.DeviceID, ctrl.SessionKey) (hostfacts.ControlEndpoint, error) {
		return endpoint, ctrl.ErrStale
	}}
	requireBrokerFailure(t, b.reply(t.Context(), &wire.Sender{UID: uid}, &ping), wire.CodeStaleSession)
	b.resolve = resolver
	expired, cancel := context.WithDeadline(t.Context(), time.Now())
	defer cancel()
	requireBrokerFailure(t, b.reply(expired, &wire.Sender{UID: uid}, &ping), wire.CodeDeadline)
}

// A core that never reads its reply cannot hold a broker connection: the broker sets a write deadline just before it
// encodes and sends. Both clocks start at events, not at the request. Under -race on the loaded check runner, beside
// parallel tests that fault in fresh memory (12-10, main 6dbdda195), the resident calls and the reply's encoding took up
// to 3.4 s after the third call, and main's 3 s from the request failed 2 runs of 6; alone, idle or loaded, they take
// 30-300 ms. A first write to the race detector's shadow memory is a page fault whose TLB flush cost up to 100 times its
// idle cost there. Those calls are bounded by brokerOperation, not by the write deadline this test is about. From the
// reply's first bytes, or its end when encoding outlasted the deadline, to the broker's return took at most 0.8 s.
func TestDeviceBrokerWriteDeadline(t *testing.T) {
	t.Parallel()
	uid := uint32(os.Getuid()) //nolint:gosec // nonnegative kernel UID
	resident := brokerResident(t)
	methods := make(chan string, 3)
	replies := make(chan string, 3)
	go serveTestResident(resident, methods, replies)
	identity := `{"session":"agent-test-session","epoch":"` + testBrokerEpoch + `","generation":1,"v":2}`
	replies <- identity
	replies <- `{"nodes":"` + strings.Repeat("x", 128<<10) + `"}`
	replies <- identity
	listener := brokerListener(t)
	client := dialTestBroker(t, listener)
	conn, err := listener.AcceptUnix()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	if err := conn.SetWriteBuffer(4096); err != nil {
		t.Fatal(err)
	}
	b := deviceBroker{coreUID: uid, deviceUID: uid, resolve: func(context.Context, wire.DeviceID, ctrl.SessionKey) (hostfacts.ControlEndpoint, error) {
		return hostfacts.ControlEndpoint{
			Root: filepath.Dir(filepath.Dir(resident.Addr().String())),
			Key:  testBrokerSession, UID: uid,
			PID: hostfacts.SupervisorPID(os.Getpid()), //nolint:gosec // Linux process IDs fit an int32
		}, nil
	}}
	done := make(chan struct{})
	go func() {
		b.serveConn(t.Context(), conn)
		close(done)
	}()
	query := brokerCall("device-tree", `{"session":"agent-test-session","epoch":"`+testBrokerEpoch+`","generation":1,"all_nodes":false,"hit":false}`)
	if err := client.Send(query); err != nil {
		t.Fatal(err)
	}
	for range 3 { // identity, tree, identity: the broker writes its reply after the third
		select {
		case <-methods:
		case <-done:
			t.Fatal("broker closed before completing the resident call")
		case <-time.After(2 * brokerOperation):
			t.Fatal("the resident calls did not finish")
		}
	}
	waitReadable(t, client.Unix()) // the reply's first bytes, or its end: either way the write deadline is set
	select {
	case <-done:
	case <-time.After(brokerWrite + 2*time.Second): // the deadline ends the write within brokerWrite of now
		t.Fatal("broker stayed blocked on the unread reply")
	}
	if frame, _, err := client.Recv(); err == nil {
		t.Fatalf("the core got a whole reply it never read, through a 4 KiB send buffer: %#v", frame)
	}
}

// waitReadable waits until conn has bytes to read, without reading them.
func waitReadable(t *testing.T, conn *net.UnixConn) {
	t.Helper()
	raw, err := conn.SyscallConn()
	if err != nil {
		t.Fatal(err)
	}
	guard := time.Now().Add(2 * brokerOperation)
	var ready bool
	if err := raw.Control(func(fd uintptr) {
		for !ready && time.Now().Before(guard) {
			fds := []unix.PollFd{{Fd: int32(fd), Events: unix.POLLIN}} //nolint:gosec // a socket descriptor fits an int32
			n, pollErr := unix.Poll(fds, int(time.Until(guard).Milliseconds())+1)
			if pollErr != nil && !errors.Is(pollErr, unix.EINTR) {
				return
			}
			ready = n > 0
		}
	}); err != nil || !ready {
		t.Fatalf("the broker never began its reply: %v", err)
	}
}

func brokerListener(t *testing.T) *net.UnixListener {
	t.Helper()
	listener := testUnixListener(t, shortSocket(t))
	if err := local.PassSenders(listener); err != nil {
		t.Fatal(err)
	}
	return listener
}

func testUnixListener(t *testing.T, path string) *net.UnixListener {
	t.Helper()
	listener, err := net.ListenUnix("unix", &net.UnixAddr{Name: path, Net: "unix"})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = listener.Close() })
	return listener
}

func serveTestBroker(t *testing.T, broker deviceBroker, listener brokerAcceptor) {
	t.Helper()
	ctx, cancel := context.WithCancel(t.Context())
	done := make(chan error, 1)
	go func() { done <- broker.serve(ctx, listener) }()
	t.Cleanup(func() {
		cancel()
		if err := <-done; !errors.Is(err, context.Canceled) {
			t.Errorf("broker shutdown: %v", err)
		}
	})
}

// brokerGuard is the hang guard of the test's own two sockets. The broker bounds each operation itself; a guard of three
// seconds was shorter than that, and a reply of the largest size passed it under -race on a loaded runner (12-03, 5 runs).
func brokerGuard() time.Time { return time.Now().Add(2 * brokerOperation) }

func dialTestBroker(t *testing.T, listener *net.UnixListener) *wire.Conn {
	t.Helper()
	addr, ok := listener.Addr().(*net.UnixAddr)
	if !ok {
		t.Fatal("expected a Unix listener")
	}
	conn, err := net.DialUnix("unix", nil, addr)
	if err != nil {
		t.Fatal(err)
	}
	if deadlineErr := conn.SetDeadline(brokerGuard()); deadlineErr != nil {
		_ = conn.Close()
		t.Fatal(deadlineErr)
	}
	client := wire.NewClientConn(conn)
	t.Cleanup(func() { _ = client.Close() })
	return client
}

func brokerRoundTrip(t *testing.T, listener *net.UnixListener, call *wire.Call) wire.Exit {
	t.Helper()
	client := dialTestBroker(t, listener)
	if err := client.Send(*call); err != nil {
		t.Fatal(err)
	}
	frame, files, err := client.Recv()
	for _, file := range files {
		_ = file.Close()
	}
	exit, ok := frame.(wire.Exit)
	if err != nil || !ok || len(files) != 0 {
		t.Fatalf("broker reply = %T, %d descriptors, %v", frame, len(files), err)
	}
	return exit
}

func requireBrokerFailure(t *testing.T, got wire.Exit, code wire.Code) {
	t.Helper()
	if got.Code == 0 || got.Error == nil || got.Error.Code != code || len(got.Result) != 0 {
		t.Fatalf("broker reply for %s = %+v", code, got)
	}
}

func brokerResident(t *testing.T) *net.UnixListener {
	t.Helper()
	dir := filepath.Join(filepath.Dir(shortSocket(t)), "control-socket")
	if err := os.Mkdir(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	key := sha256.Sum256([]byte(testBrokerSession))
	path := filepath.Join(dir, fmt.Sprintf("%x.sock", key[:12]))
	listener := testUnixListener(t, path)
	if err := os.Chmod(path, 0o600); err != nil {
		t.Fatal(err)
	}
	return listener
}

func serveTestResident(listener *net.UnixListener, methods chan<- string, replies <-chan string) {
	for {
		conn, err := listener.AcceptUnix()
		if err != nil {
			return
		}
		func() {
			defer conn.Close() //nolint:errcheck // one reply per connection
			_ = conn.SetDeadline(brokerGuard())
			var header [4]byte
			if _, err = io.ReadFull(conn, header[:]); err != nil {
				return
			}
			size := binary.BigEndian.Uint32(header[:])
			if size > 4096 {
				return
			}
			message := make([]byte, size)
			if _, err = io.ReadFull(conn, message); err != nil {
				return
			}
			var request struct {
				Method string `json:"method"`
			}
			if json.Unmarshal(message, &request) != nil {
				return
			}
			methods <- request.Method
			select {
			case result := <-replies:
				payload := []byte(`{"jsonrpc":"2.0","id":1,"result":` + result + `}`)
				binary.BigEndian.PutUint32(header[:], uint32(len(payload))) //nolint:gosec // bounded test result
				_, _ = conn.Write(append(header[:], payload...))
			case <-time.After(3 * time.Second):
			}
		}()
	}
}

package devicehub

import (
	"bufio"
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/cli/agentdevice"
	"frostline/cli/local"
)

// lockedBuffer is the hub's stderr, read while it runs.
type lockedBuffer struct {
	b  bytes.Buffer
	mu sync.Mutex
}

func (l *lockedBuffer) Write(p []byte) (int, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.b.Write(p)
}

func (l *lockedBuffer) String() string {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.b.String()
}

// runHub runs Run with send as the front's call path and returns its base URL, its token and its exit code.
func runHub(ctx context.Context, t *testing.T, send agentdevice.Send, admit agentdevice.Admitter) (string, string, <-chan int, *lockedBuffer) {
	t.Helper()
	return startRun(ctx, t, &Options{Send: send, Admit: admit, ConfigDir: filepath.Join(t.TempDir(), "device-hub")})
}

// startRun runs Run with o (on a port the kernel picks, with the test's stderr) and waits until it serves. Its start line
// must name 127.0.0.1, the address it listens on, and never the token.
func startRun(ctx context.Context, t *testing.T, o *Options) (string, string, <-chan int, *lockedBuffer) {
	t.Helper()
	stderr := &lockedBuffer{}
	o.Stderr, o.Origin, o.Port = stderr, wire.OriginCLI, 0
	code := make(chan int, 1)
	go func() { code <- Run(ctx, o) }()
	serving := regexp.MustCompile(`serving (http://127\.0\.0\.1:\d+) `)
	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) {
		if m := serving.FindStringSubmatch(stderr.String()); m != nil {
			raw, err := os.ReadFile(filepath.Join(o.ConfigDir, "token")) //nolint:gosec // the test's own folder
			if err != nil {
				t.Fatal(err)
			}
			if strings.Contains(stderr.String(), strings.TrimSpace(string(raw))) {
				t.Fatal("the hub printed its token")
			}
			return m[1], strings.TrimSpace(string(raw)), code, stderr
		}
		select {
		case c := <-code:
			t.Fatalf("the hub ended %d: %s", c, stderr.String())
		case <-time.After(5 * time.Millisecond):
		}
	}
	t.Fatalf("the hub did not start: %s", stderr.String())
	return "", "", nil, nil
}

func allow(net.Conn, string) error { return nil }

// boxSend answers device list and plays live through the streams the hub hands the call.
func boxSend(calls chan<- *wire.Call) agentdevice.Send {
	return func(ctx context.Context, call *wire.Call, streams local.Streams, _ local.ArtifactSink) (wire.Exit, error) {
		calls <- call
		switch call.Verb {
		case "device list":
			_, _ = io.WriteString(streams.Stdout, twoDevices)
		case "live":
			_, _ = fmt.Fprintln(streams.Stdout, `{"live":1,"w":402,"h":874}`)
			_, _ = fmt.Fprintf(streams.Stdout, `{"frame":1,"w":402,"h":874,"type":"image/jpeg","bytes":4}`+"\nJPEG")
			lines := bufio.NewScanner(streams.Stdin)
			for lines.Scan() {
			}
		}
		return wire.Exit{}, nil
	}
}

func TestRunServesTheCallersDevicesThroughTheFrontsCallPath(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	calls := make(chan *wire.Call, 16)
	base, token, code, _ := runHub(ctx, t, boxSend(calls), allow)
	req := getRequest(ctx, t, base+"/vendor/serve-sim/helper/"+deviceUUID("alpha")+"/stream.avcc")
	req.Header.Set("Authorization", "Bearer "+token)
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = resp.Body.Close() }()
	kind, payload := readAvcc(t, resp.Body)
	if kind != kindSeed || string(payload) != "JPEG" {
		t.Fatalf("message %d %q", kind, payload)
	}
	list, live := <-calls, <-calls
	if list.Verb != "device list" || list.Device != "" || list.Origin != wire.OriginCLI || list.Cwd != "/" {
		t.Fatalf("list call %+v", list)
	}
	if live.Verb != "live" || live.Device != "alpha" || string(live.Args) != "{}" || live.Origin != wire.OriginCLI {
		t.Fatalf("live call %+v", live)
	}
	cancel()
	select {
	case c := <-code:
		if c != 0 {
			t.Fatalf("exit %d", c)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("the hub did not end with its context")
	}
}

func TestATokenOnACommandLineEndsTheHubAndItsTokenFile(t *testing.T) {
	leaked := func(net.Conn, string) error { return agentdevice.ErrSecretLeaked }
	dir := filepath.Join(t.TempDir(), "device-hub")
	o := &Options{Send: boxSend(make(chan *wire.Call, 16)), Admit: leaked, ConfigDir: dir}
	base, token, code, stderr := startRun(context.Background(), t, o)
	req := getRequest(context.Background(), t, base+"/readyz")
	if resp, err := http.DefaultClient.Do(req); err == nil {
		_ = resp.Body.Close()
	}
	select {
	case c := <-code:
		if c != 1 || !strings.Contains(stderr.String(), "its file is removed") {
			t.Fatalf("exit %d: %s", c, stderr.String())
		}
	case <-time.After(5 * time.Second):
		t.Fatal("the hub went on after its token leaked")
	}
	if _, err := os.Lstat(filepath.Join(dir, "token")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("the leaked token's file is still there: %v", err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	_, again, _, _ := startRun(ctx, t, &Options{Send: boxSend(make(chan *wire.Call, 16)), Admit: allow, ConfigDir: dir})
	if again == token {
		t.Fatal("a plain restart kept the leaked token")
	}
}

func TestABoxOthersLogInToTakesOnlyAPortTheCommandNames(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "device-hub")
	var stderr lockedBuffer
	o := &Options{Send: boxSend(make(chan *wire.Call, 16)), Admit: allow, Stderr: &stderr, ConfigDir: dir,
		Port: DefaultPort, Shared: "this is a team box"}
	if code := Run(context.Background(), o); code != 2 || !strings.Contains(stderr.String(), "this is a team box") ||
		!strings.Contains(stderr.String(), "--port") {
		t.Fatalf("exit %d: %s", code, stderr.String())
	}
	if _, err := os.Lstat(dir); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("a refused hub made its token folder")
	}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	o = &Options{Send: boxSend(make(chan *wire.Call, 16)), Admit: allow, ConfigDir: dir, Shared: "this is a team box", PortGiven: true}
	startRun(ctx, t, o) // --port given: it serves
	if o, problem := ParseArgs([]string{"--port", "17390"}); problem != "" || !o.PortGiven || o.Port != 17390 {
		t.Fatalf("--port: %+v %q", o, problem)
	}
	if o, _ := ParseArgs(nil); o.PortGiven || o.Port != DefaultPort {
		t.Fatalf("no --port: %+v", o)
	}
}

func TestARefusedConnectionIsClosedBeforeAnyByte(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	refused := func(net.Conn, string) error { return errors.New("another account") }
	base, _, _, _ := runHub(ctx, t, boxSend(make(chan *wire.Call, 16)), refused)
	conn, err := new(net.Dialer).DialContext(ctx, "tcp4", strings.TrimPrefix(base, "http://"))
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = conn.Close() }()
	// Nothing is sent: admission on the listener refuses before the first byte, well inside the 3 s header deadline.
	if err = conn.SetReadDeadline(time.Now().Add(2 * time.Second)); err != nil {
		t.Fatal(err)
	}
	n, err := conn.Read(make([]byte, 1))
	var timeout net.Error
	if n != 0 || err == nil || (errors.As(err, &timeout) && timeout.Timeout()) {
		t.Fatalf("read %d bytes, %v: the connection was not closed at admission", n, err)
	}
}

func TestTheHubHoldsAtMost16Connections(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	base, _, _, _ := runHub(ctx, t, boxSend(make(chan *wire.Call, 16)), allow)
	host := strings.TrimPrefix(base, "http://")
	dial := func() net.Conn {
		conn, err := new(net.Dialer).DialContext(ctx, "tcp4", host)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = conn.Close() })
		return conn
	}
	idle := make([]net.Conn, 16) // agentdevice's cap: each holds a slot until it closes or its header deadline
	for i := range idle {
		idle[i] = dial()
	}
	extra := dial()
	if _, err := io.WriteString(extra, "GET /readyz HTTP/1.1\r\nHost: "+host+"\r\nConnection: close\r\n\r\n"); err != nil {
		t.Fatal(err)
	}
	r := bufio.NewReader(extra)
	if err := extra.SetReadDeadline(time.Now().Add(300 * time.Millisecond)); err != nil {
		t.Fatal(err)
	}
	if line, err := r.ReadString('\n'); err == nil {
		t.Fatalf("a 17th connection was served: %q", line)
	}
	_ = idle[0].Close()
	if err := extra.SetReadDeadline(time.Now().Add(2 * time.Second)); err != nil {
		t.Fatal(err)
	}
	if line, err := r.ReadString('\n'); err != nil || !strings.HasPrefix(line, "HTTP/1.1 200") {
		t.Fatalf("after a slot freed: %q %v", line, err)
	}
}

func TestARevokedTokenEndsTheHub(t *testing.T) {
	revoked := func(context.Context, *wire.Call, local.Streams, local.ArtifactSink) (wire.Exit, error) {
		return wire.Exit{}, fmt.Errorf("serve refused the token: %w", https.ErrAuth)
	}
	base, token, code, _ := runHub(context.Background(), t, revoked, allow)
	req := getRequest(context.Background(), t, base+"/api/devices")
	req.Header.Set("Authorization", "Bearer "+token)
	if resp, err := http.DefaultClient.Do(req); err == nil {
		_ = resp.Body.Close()
	}
	select {
	case c := <-code:
		if c != 1 {
			t.Fatalf("exit %d", c)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("the hub went on after the box refused it")
	}
}

func TestAFailedLiveCallEndsItsStreams(t *testing.T) {
	failing := func(_ context.Context, call *wire.Call, streams local.Streams, _ local.ArtifactSink) (wire.Exit, error) {
		if call.Verb == "device list" {
			_, _ = io.WriteString(streams.Stdout, twoDevices)
			return wire.Exit{}, nil
		}
		_, _ = io.WriteString(streams.Stderr, "no such device")
		return wire.Exit{Code: 3}, nil
	}
	err := liveCall(&Options{Send: failing}, func(error) { t.Fatal("not fatal") })(context.Background(), "alpha", strings.NewReader(""), io.Discard)
	if err == nil || !strings.Contains(err.Error(), "live exited 3: no such device") {
		t.Fatalf("%v", err)
	}
	var fatal error
	revoked := func(context.Context, *wire.Call, local.Streams, local.ArtifactSink) (wire.Exit, error) {
		return wire.Exit{}, https.ErrScope
	}
	_ = liveCall(&Options{Send: revoked}, func(err error) { fatal = err })(context.Background(), "alpha", strings.NewReader(""), io.Discard)
	if !errors.Is(fatal, agentdevice.ErrFatal) {
		t.Fatalf("fatal %v", fatal)
	}
}

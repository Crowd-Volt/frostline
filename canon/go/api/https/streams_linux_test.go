package https

import (
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/tls"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptrace"
	"net/url"
	"os"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"frostline/api/wire"
)

// burstHarness runs calls that each echo their stdin back once release closes. It records the most streams serve saw on
// one connection.
type burstHarness struct {
	*harness
	release chan struct{}
	active  map[string]int
	mu      sync.Mutex
	peak    int
}

func newBurstHarness(t *testing.T, limit int) *burstHarness {
	t.Helper()
	b := &burstHarness{release: make(chan struct{}), active: map[string]int{}}
	b.harness = newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, limits: Limits{PerToken: limit, Total: limit, Member: limit},
		wrap: func(next http.Handler) http.Handler {
			return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path == "/v2/call" {
					b.mu.Lock()
					b.active[r.RemoteAddr]++ // one TCP connection per remote address
					b.peak = max(b.peak, b.active[r.RemoteAddr])
					b.mu.Unlock()
					defer func() { b.mu.Lock(); b.active[r.RemoteAddr]--; b.mu.Unlock() }()
				}
				next.ServeHTTP(w, r)
			})
		},
		script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			mustSend(t, conn, wire.Accepted{Call: "srv"})
			var in []byte
			for {
				frame, _, err := conn.Recv()
				if err != nil {
					return // the client went away: the test reports the failed call
				}
				if s, ok := frame.(wire.Stdin); ok {
					in = append(in, s.B64...)
				}
				if _, ok := frame.(wire.StdinEOF); ok {
					break
				}
			}
			<-b.release
			mustSend(t, conn, wire.Out{B64: in})
			mustSend(t, conn, wire.Exit{Code: 0})
		}})
	return b
}

// burst starts n calls at once, each with its own stdin, and returns a channel of their results.
func (b *burstHarness) burst(n int) <-chan error {
	errs := make(chan error, n)
	for i := range n {
		go func() {
			want := fmt.Sprintf("input of call %d", i)
			var out bytes.Buffer
			_, err := b.client.Call(context.Background(), testCall("alice"), nil,
				Streams{Stdin: strings.NewReader(want), Stdout: &out}, nil, nil)
			if err == nil && out.String() != want {
				err = fmt.Errorf("call %d echoed %q", i, out.String())
			}
			errs <- err
		}()
	}
	return errs
}

func (b *burstHarness) waitDials(n int) {
	for deadline := time.Now().Add(10 * time.Second); b.core.dialled() < n && time.Now().Before(deadline); {
		time.Sleep(10 * time.Millisecond)
	}
	time.Sleep(300 * time.Millisecond) // give one more stream every chance to open
}

func collect(t *testing.T, errs <-chan error, n int) {
	t.Helper()
	var failed []error
	for range n {
		if err := <-errs; err != nil {
			failed = append(failed, err)
		}
	}
	if len(failed) > 0 {
		t.Fatalf("%d of %d calls failed, first: %v", len(failed), n, failed[0])
	}
}

// A Client keeps at most MaxStreams requests open: the rest wait for a slot instead of opening streams serve refuses.
func TestClientKeepsAtMostMaxStreamsOpen(t *testing.T) {
	const n = 2 * MaxStreams
	b := newBurstHarness(t, 4*MaxStreams)
	errs := b.burst(n)
	b.waitDials(MaxStreams)
	if got := b.core.dialled(); got != MaxStreams {
		t.Fatalf("%d calls reached the core at once, want %d (the client's stream slots)", got, MaxStreams)
	}
	close(b.release)
	collect(t, errs, n)
	if b.core.dialled() != n {
		t.Fatalf("%d calls ran, want %d", b.core.dialled(), n)
	}
}

// With the client's slots lifted, a burst on a new connection opens streams before serve's SETTINGS arrive, and serve
// refuses those (REFUSED_STREAM). The transport retries them through GetBody: no call is lost, none runs twice, and every
// call's stdin arrives whole. Run with -count=200 to stress it.
func TestRefusedStreamsAreRetried(t *testing.T) {
	const n = 3 * MaxStreams
	b := newBurstHarness(t, 4*MaxStreams)
	b.client.streams = make(chan struct{}, 4*MaxStreams) // the old client: no slots
	errs := b.burst(n)
	b.waitDials(n)
	close(b.release)
	collect(t, errs, n)
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.peak > MaxStreams || b.core.dialled() != n {
		t.Fatalf("peak %d streams on one connection (serve allows %d), %d calls ran, want %d", b.peak, MaxStreams,
			b.core.dialled(), n)
	}
	t.Logf("%d attempts retried after a refused stream", b.client.refusals.Load())
}

// readFrames reads n client frames; withCall says the first is the call frame.
func readFrames(t *testing.T, r io.Reader, n int, withCall bool) []wire.Frame {
	t.Helper()
	frames := make([]wire.Frame, n)
	for i := range frames {
		f, err := wire.ReadFrame(r, wire.FromClient, withCall && i == 0)
		if err != nil {
			t.Fatalf("frame %d: %v", i, err)
		}
		frames[i] = f
	}
	return frames
}

// A retried attempt replays the call frame and a cancel sent before the retry, in order, including a cancel whose write
// the refused attempt's close cut off.
func TestCallBodyReplaysOnRetry(t *testing.T) {
	first, err := wire.AppendFrame(nil, *testCall("alice"))
	if err != nil {
		t.Fatal(err)
	}
	var refusals atomic.Int64
	b := newCallBody(first, &refusals)
	one := b.attempt()
	if f := readFrames(t, one, 1, true); f[0].Type() != wire.TCall {
		t.Fatalf("first frame %s", f[0].Type())
	}
	sent := make(chan error, 1)
	go func() { sent <- b.send(wire.Cancel{Reason: "interrupted"}) }()
	time.Sleep(50 * time.Millisecond) // the cancel blocks on the unread attempt
	two, err := b.retry()
	if err != nil {
		t.Fatal(err)
	}
	if err := <-sent; err != nil {
		t.Fatalf("a frame cut off by a retry is kept for the replay, got %v", err)
	}
	if _, err := one.Read(make([]byte, 1)); !errors.Is(err, io.ErrClosedPipe) {
		t.Fatalf("the refused attempt reads %v", err)
	}
	if f := readFrames(t, two, 2, true); f[0].Type() != wire.TCall || f[1].Type() != wire.TCancel {
		t.Fatalf("replay %s, %s", f[0].Type(), f[1].Type())
	}
	go func() { sent <- b.send(wire.Cancel{Reason: "again"}) }()
	if f := readFrames(t, two, 1, false); f[0].Type() != wire.TCancel {
		t.Fatalf("a later frame %s", f[0].Type())
	}
	if err := <-sent; err != nil || refusals.Load() != 1 {
		t.Fatalf("send %v, refusals %d", err, refusals.Load())
	}
	b.close(nil)
	if _, err := two.Read(make([]byte, 1)); !errors.Is(err, io.EOF) {
		t.Fatalf("a closed body reads %v", err)
	}
}

// Nothing is retried once the response started (stdin may be flowing) or once the call ended.
func TestCallBodyRefusesLateRetries(t *testing.T) {
	var refusals atomic.Int64
	started := newCallBody([]byte("x"), &refusals)
	started.started()
	if _, err := started.retry(); err == nil {
		t.Fatal("a retry after the response started")
	}
	ended := newCallBody([]byte("x"), &refusals)
	ended.close(ErrInterrupted)
	if _, err := ended.retry(); !errors.Is(err, ErrInterrupted) {
		t.Fatalf("a retry after the call ended: %v", err)
	}
	if refusals.Load() != 0 {
		t.Fatalf("refusals %d", refusals.Load())
	}
}

// A stream slot is held until the response body is closed, and a caller waiting for one stops with its context.
func TestStreamSlotWaitEndsWithContext(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"},
		script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			mustSend(t, conn, wire.Accepted{Call: "srv"})
			mustSend(t, conn, wire.Exit{Code: 0})
		}})
	for range MaxStreams {
		h.client.streams <- struct{}{}
	}
	ctx, cancel := context.WithTimeout(context.Background(), 200*time.Millisecond)
	defer cancel()
	start := time.Now()
	_, err := h.client.Call(ctx, testCall("alice"), nil, Streams{}, nil, nil)
	if !errors.Is(err, context.DeadlineExceeded) || time.Since(start) > 2*time.Second || h.core.dialled() != 0 {
		t.Fatalf("waiting for a slot: %v after %v, %d calls ran", err, time.Since(start), h.core.dialled())
	}
	<-h.client.streams
	exit, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil, nil)
	if err != nil || len(h.client.streams) != MaxStreams-1 {
		t.Fatalf("with one free slot: %+v %v, %d slots taken after the call", exit, err, len(h.client.streams))
	}
}

// stampReader records when stdin is first read.
type stampReader struct {
	io.Reader
	first atomic.Int64
}

func (s *stampReader) Read(p []byte) (int, error) {
	s.first.CompareAndSwap(0, time.Now().UnixNano())
	return s.Reader.Read(p) //nolint:wrapcheck // test reader
}

// stdin is read only after serve answered: until then the stream may still be refused and retried.
func TestStdinWaitsForTheResponse(t *testing.T) {
	const delay = 300 * time.Millisecond
	var answered atomic.Int64
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"},
		wrap: func(next http.Handler) http.Handler {
			return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				time.Sleep(delay)
				answered.Store(time.Now().UnixNano())
				next.ServeHTTP(w, r)
			})
		},
		script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			mustSend(t, conn, wire.Accepted{Call: "srv"})
			for {
				frame, _, err := conn.Recv()
				if _, eof := frame.(wire.StdinEOF); err != nil || eof {
					break
				}
			}
			mustSend(t, conn, wire.Exit{Code: 0})
		}})
	in := &stampReader{Reader: strings.NewReader("input")}
	if _, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{Stdin: in}, nil, nil); err != nil {
		t.Fatal(err)
	}
	if in.first.Load() == 0 || in.first.Load() < answered.Load() {
		t.Fatalf("stdin was read %v before serve started answering", time.Duration(answered.Load()-in.first.Load()))
	}
}

// A PUT whose stream serve refused is resent by the transport at once, without spending the upload's retry budget.
//
// Serve's SETTINGS (32 streams) are held back from the client until it has written the request headers of the whole burst
// (HEADERS are not flow-controlled, and before SETTINGS the client allows HTTP/2's initial 100 streams), so serve refuses every
// stream past 32: REFUSED_STREAM, or PROTOCOL_ERROR once the client has acknowledged. Go's transport resends a refused request that has a body only through Request.GetBody: without
// it the PUT fails with "define Request.GetBody". The request headers written count every attempt, so the test also proves
// the refusals happened. (Unheld, the client usually reads serve's SETTINGS before its first stream: MEASURED, no
// RST_STREAM at all in traced idle runs, and the test passed with GetBody removed.)
//
// Go's HTTP/2 server also closes a connection whose first SETTINGS frame it has not read within 2 s (firstSettingsTimeout,
// not configurable). Before any stream is read, so no PUT on that connection reached serve. The PUTs already written on it
// fail with "unexpected EOF" or "connection reset", which the transport cannot tell from a lost answer; in use the upload's
// retry budget covers them. MEASURED on an 8-CPU lab at load 263: 2 of 960 runs failed, each with exactly one such line
// in the server log. Such a round says nothing about refused streams, so it is run again (at most twice); any other
// failed PUT fails the test.
func TestRefusedPutIsResent(t *testing.T) {
	const n = 3 * MaxStreams
	for try := 1; ; try++ {
		b := newBurstHarness(t, 4*MaxStreams)
		burst := make(chan struct{})
		c := heldSettingsClient(t, b.harness, burst)
		c.streams = make(chan struct{}, 4*MaxStreams) // no slots: the client's own cap would keep the burst under serve's
		c.retry = nil                                 // no budget: only the transport's own resend can save a PUT
		var wrote atomic.Int64
		ctx := httptrace.WithClientTrace(context.Background(), &httptrace.ClientTrace{WroteHeaders: func() {
			if wrote.Add(1) == n {
				close(burst)
			}
		}})
		dir := t.TempDir()
		errs := make(chan error, n)
		for i := range n {
			data := randomBytes(t, 4096)
			f, err := os.Create(fmt.Sprintf("%s/blob%d", dir, i))
			if err != nil {
				t.Fatal(err)
			}
			if _, err := f.Write(data); err != nil {
				t.Fatal(err)
			}
			go func() {
				_, err := c.put(ctx, f, Digest(sha256.Sum256(data)), int64(len(data)), 0)
				errs <- err
			}()
		}
		var failed []error
		for range n {
			if err := <-errs; err != nil {
				failed = append(failed, err)
			}
		}
		if len(failed) == 0 {
			if wrote.Load() <= n {
				t.Fatalf("%d request headers for %d PUTs: serve refused no stream, so nothing was resent", wrote.Load(), n)
			}
			return
		}
		if try < 3 && b.httpLog.contains("timeout waiting for SETTINGS frames") {
			t.Logf("try %d: %d of %d PUTs failed after Go's server dropped a connection it had not read (first: %v); again",
				try, len(failed), n, failed[0])
			continue
		}
		t.Fatalf("%d of %d calls failed, first: %v", len(failed), n, failed[0])
	}
}

// settingsHold bounds how long serve's first frames wait for the burst. Serve still reads meanwhile, so its own 2 s wait for the
// client's SETTINGS is not involved.
const settingsHold = 10 * time.Second

// heldSettingsClient serves h's server on a second listener whose connections hold back serve's first write after the TLS
// handshake (its SETTINGS, and every refusal queued behind them) until release closes, and returns a client of that listener.
func heldSettingsClient(t *testing.T, h *harness, release <-chan struct{}) *Client {
	t.Helper()
	var lc net.ListenConfig
	raw, err := lc.Listen(context.Background(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	ln := &heldListener{Listener: raw, tls: h.server.TLS, release: release}
	cfg := h.server.Config // serve's handler, HTTP/2 settings, timeouts and log; its own server, apart from httptest's
	srv := &http.Server{Handler: cfg.Handler, HTTP2: cfg.HTTP2, ReadHeaderTimeout: cfg.ReadHeaderTimeout, IdleTimeout: cfg.IdleTimeout,
		MaxHeaderBytes: cfg.MaxHeaderBytes, ErrorLog: cfg.ErrorLog, ConnContext: WithConn, TLSConfig: h.server.TLS}
	served := make(chan struct{})
	go func() { defer close(served); _ = srv.Serve(ln) }()
	t.Cleanup(func() { _ = srv.Close(); <-served })
	c, err := NewClient("https://"+raw.Addr().String(), h.pin, "secret-token", Build{}, t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	return c
}

// heldListener hands net/http connections whose TLS handshake is done, so that the first write after it is HTTP/2's.
type heldListener struct {
	net.Listener
	tls     *tls.Config
	release <-chan struct{}
}

func (l *heldListener) Accept() (net.Conn, error) {
	for {
		raw, err := l.Listener.Accept()
		if err != nil {
			return nil, err //nolint:wrapcheck // the listener's own error, which http.Server inspects
		}
		held := &heldConn{Conn: raw, release: l.release}
		conn := tls.Server(held, l.tls)
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		err = conn.HandshakeContext(ctx)
		cancel()
		if err != nil { // the client dials one connection per waiting request and closes the ones it does not need
			_ = conn.Close()
			continue
		}
		held.armed.Store(true)
		return conn, nil
	}
}

// heldConn holds its first write once armed until release closes (at most settingsHold).
type heldConn struct {
	net.Conn
	release <-chan struct{}
	once    sync.Once
	armed   atomic.Bool
}

func (c *heldConn) Write(b []byte) (int, error) {
	if c.armed.Load() {
		c.once.Do(func() {
			select {
			case <-c.release:
			case <-time.After(settingsHold): // the burst never came: the count below says so
			}
		})
	}
	return c.Conn.Write(b) //nolint:wrapcheck // the connection's own error
}

// A frame sent while an attempt's replay is pending goes after the replay, never ahead of the call frame.
func TestCallBodyReplayComesFirst(t *testing.T) {
	first, err := wire.AppendFrame(nil, *testCall("alice"))
	if err != nil {
		t.Fatal(err)
	}
	var refusals atomic.Int64
	for range 200 {
		b := newCallBody(first, &refusals)
		go func() { _ = b.send(wire.Cancel{Reason: "one"}) }()
		if f := readFrames(t, b.attempt(), 2, true); f[1].Type() != wire.TCancel {
			t.Fatalf("second frame %s", f[1].Type())
		}
		two, err := b.retry()
		if err != nil {
			t.Fatal(err)
		}
		go func() { _ = b.send(wire.Cancel{Reason: "two"}) }()
		if f := readFrames(t, two, 3, true); f[1].Type() != wire.TCancel || f[2].Type() != wire.TCancel {
			t.Fatalf("frames %s, %s after the call", f[1].Type(), f[2].Type())
		}
		b.close(nil)
	}
}

// A request that fails frees its stream slot.
func TestFailedRequestFreesItsSlot(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}})
	dead := newClient(&url.URL{Scheme: "https", Host: "127.0.0.1:1"}, h.client.http, "secret-token", Build{}, t.TempDir())
	for range MaxStreams + 1 {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		_, err := dead.Call(ctx, testCall("alice"), nil, Streams{}, nil, nil)
		cancel()
		if err == nil || errors.Is(err, context.DeadlineExceeded) {
			t.Fatalf("a call to a closed port: %v", err)
		}
	}
	if len(dead.streams) != 0 {
		t.Fatalf("%d slots held after failed requests", len(dead.streams))
	}
}

func acceptThenWait(release <-chan struct{}) func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
	return func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
		mustSend(t, conn, wire.Accepted{Call: "srv"})
		select {
		case <-release:
			_ = conn.Send(wire.Exit{Code: 0}) // a cancelled call has closed the stream already
		case <-time.After(10 * time.Second):
		}
	}
}

// A call queued behind MaxStreams open calls stops at the first interrupt: the verb has not run, so there is nothing to
// cancel remotely (review r1 note B).
func TestQueuedCallAbortsOnTheFirstInterrupt(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, script: acceptThenWait(nil)})
	for range MaxStreams {
		h.client.streams <- struct{}{}
	}
	interrupts := make(chan os.Signal, 1)
	go func() { time.Sleep(100 * time.Millisecond); interrupts <- os.Interrupt }()
	start := time.Now()
	_, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, interrupts, nil)
	if !errors.Is(err, ErrInterrupted) || time.Since(start) > 2*time.Second || h.core.dialled() != 0 {
		t.Fatalf("a queued call after one interrupt: %v after %v, %d calls ran", err, time.Since(start), h.core.dialled())
	}
}

// A call that waits for a slot says so on its stderr instead of waiting silently (review r1 note C).
func TestQueuedCallSaysItIsWaiting(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, script: acceptThenWait(nil)})
	h.client.slotNotice = 50 * time.Millisecond
	for range MaxStreams {
		h.client.streams <- struct{}{}
	}
	var stderr bytes.Buffer
	ctx, cancel := context.WithTimeout(context.Background(), 300*time.Millisecond)
	defer cancel()
	if _, err := h.client.Call(ctx, testCall("alice"), nil, Streams{Stderr: &stderr}, nil, nil); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("a call that never got a slot: %v", err)
	}
	if !strings.Contains(stderr.String(), "waiting for one of the 32 open calls") {
		t.Fatalf("stderr while queued: %q", stderr.String())
	}
}

// Every request frees its slot: a refused answer (a wrong token, for a call and for a blob HEAD) and a call cancelled
// while it runs (review r1 note D).
func TestSlotsAreFreedOnRefusalAndCancel(t *testing.T) {
	release := make(chan struct{})
	defer close(release)
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, script: acceptThenWait(release)})
	wrong := newClient(h.client.base, h.client.http, "wrong-token", h.client.build, t.TempDir())
	if _, err := wrong.Call(context.Background(), testCall("alice"), nil, Streams{}, nil, nil); err == nil {
		t.Fatal("a call with a wrong token ran")
	}
	if _, err := wrong.stat(context.Background(), Digest{}, wrong.retries()); err == nil {
		t.Fatal("a HEAD with a wrong token answered")
	}
	if n := len(wrong.streams); n != 0 {
		t.Fatalf("%d slots held after refused requests", n)
	}
	ctx, cancel := context.WithCancel(context.Background())
	go func() {
		for h.core.dialled() == 0 {
			time.Sleep(10 * time.Millisecond)
		}
		time.Sleep(100 * time.Millisecond)
		cancel()
	}()
	if _, err := h.client.Call(ctx, testCall("alice"), nil, Streams{}, nil, nil); !errors.Is(err, context.Canceled) {
		t.Fatalf("a call cancelled while it ran: %v", err)
	}
	if n := len(h.client.streams); n != 0 {
		t.Fatalf("%d slots held after a cancelled call", n)
	}
}

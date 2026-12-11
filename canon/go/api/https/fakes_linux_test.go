package https

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"io"
	"log"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"frostline/api/wire"
)

type fakeAuth map[string]Grant

func (a fakeAuth) Authenticate(_ context.Context, token string) (Grant, error) {
	g, ok := a[token]
	if !ok {
		return Grant{}, ErrAuth
	}
	return g, nil
}

// countingAuth counts every Authenticate call.
type countingAuth struct {
	tokens fakeAuth
	n      atomic.Int32
}

func (a *countingAuth) Authenticate(ctx context.Context, token string) (Grant, error) {
	a.n.Add(1)
	return a.tokens.Authenticate(ctx, token)
}

type allowAll struct{}

func (allowAll) Admit(context.Context, Grant, *wire.Call) error { return nil }

type denyVerb wire.VerbName

func (d denyVerb) Admit(_ context.Context, _ Grant, call *wire.Call) error {
	if call.Verb == wire.VerbName(d) {
		return ErrScope
	}
	return nil
}

// memBlobs is an in-memory BlobStore that counts the bytes it was sent.
type memBlobs struct {
	blobs    map[Digest]*memBlob
	dir      string
	received int64
	mu       sync.Mutex
}

type memBlob struct {
	data      []byte
	size      int64
	committed bool
}

func newMemBlobs(t *testing.T) *memBlobs {
	t.Helper()
	return &memBlobs{dir: t.TempDir(), blobs: make(map[Digest]*memBlob)}
}

func (m *memBlobs) Stat(_ context.Context, d Digest) (BlobState, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	b, ok := m.blobs[d]
	if !ok {
		return BlobState{}, nil
	}
	if !b.committed && int64(len(b.data)) == b.size {
		// The contract's recovery: a whole blob left uncommitted by a crash is verified and committed, or dropped.
		if sha256.Sum256(b.data) != d {
			delete(m.blobs, d)
			return BlobState{}, nil
		}
		b.committed = true
	}
	return BlobState{Offset: int64(len(b.data)), Size: b.size, Committed: b.committed}, nil
}

func (m *memBlobs) Write(_ context.Context, d Digest, size, offset int64, body io.Reader) (BlobState, error) {
	data, err := io.ReadAll(body) // outside the lock: a stalled body must not block Stat
	if err != nil {
		return BlobState{}, err
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	b, ok := m.blobs[d]
	if !ok {
		b = &memBlob{size: size}
		m.blobs[d] = b
	}
	if b.committed || b.size != size || offset != int64(len(b.data)) {
		return BlobState{}, ErrBlobRange
	}
	m.received += int64(len(data))
	b.data = append(b.data, data...)
	if int64(len(b.data)) == size {
		if sha256.Sum256(b.data) != d {
			delete(m.blobs, d)
			return BlobState{}, ErrDigestMismatch
		}
		b.committed = true
	}
	return BlobState{Offset: int64(len(b.data)), Size: size, Committed: b.committed}, nil
}

func (m *memBlobs) Open(_ context.Context, d Digest) (*os.File, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	b, ok := m.blobs[d]
	if !ok || !b.committed {
		return nil, ErrBlobMissing
	}
	path := filepath.Join(m.dir, d.String())
	if err := os.WriteFile(path, b.data, 0o600); err != nil {
		return nil, err
	}
	return os.Open(path) // #nosec G304 -- test directory
}

// fakeCore answers each dialled call with script, run on the server end of a socket pair.
type fakeCore struct {
	t      *testing.T
	script func(t *testing.T, conn *wire.Conn, call *wire.Call, fds []*os.File)
	wg     sync.WaitGroup
	dials  int
	mu     sync.Mutex
}

// wait reports whether every dialled call's script finished within d.
func (c *fakeCore) wait(d time.Duration) bool {
	done := make(chan struct{})
	go func() { c.wg.Wait(); close(done) }()
	select {
	case <-done:
		return true
	case <-time.After(d):
		return false
	}
}

func (c *fakeCore) Dial(context.Context) (*wire.Conn, error) {
	c.mu.Lock()
	c.dials++
	c.wg.Add(1)
	c.mu.Unlock()
	client, server := socketPair(c.t)
	go func() {
		defer c.wg.Done()
		defer func() { _ = server.Close() }()
		frame, fds, err := server.Recv()
		if err != nil {
			c.t.Errorf("core: first frame: %v", err)
			return
		}
		decoded, ok := frame.(wire.Call)
		call := &decoded
		if !ok {
			c.t.Errorf("core: first frame is %s", frame.Type())
			return
		}
		_ = server.SetReadDeadline(time.Now().Add(10 * time.Second))
		c.script(c.t, server, call, fds)
		closeAll(fds)
	}()
	return client, nil
}

func (c *fakeCore) dialled() int {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.dials
}

func socketPair(t *testing.T) (*wire.Conn, *wire.Conn) {
	t.Helper()
	fds, err := sysSocketpair()
	if err != nil {
		t.Fatal(err)
	}
	conv := func(fd int) *net.UnixConn {
		f := os.NewFile(uintptr(fd), "sp")
		c, ferr := net.FileConn(f)
		if ferr != nil {
			t.Fatal(ferr)
		}
		_ = f.Close()
		u, ok := c.(*net.UnixConn)
		if !ok {
			t.Fatal("not a unix connection")
		}
		return u
	}
	server, err := wire.NewServerConn(conv(fds[1]), time.Now().Add(10*time.Second))
	if err != nil {
		t.Fatal(err)
	}
	return wire.NewClientConn(conv(fds[0])), server
}

type harness struct {
	srv    *Server
	core   *fakeCore
	blobs  *memBlobs
	client *Client
	server *httptest.Server
	log    *bytes.Buffer
	// httpLog is what Go's HTTP server logged (TLS handshakes, HTTP/2 connection errors), as httptest would print it.
	httpLog *lockedLog
	pin     Pin
}

type harnessOpts struct {
	policy   Policy
	auth     Authenticator
	dialer   Dialer
	audit    Auditor
	journal  UploadJournal
	enroller Enroller
	kit      ClientKit
	store    BlobStore // replaces the in-memory store when set
	wrap     func(http.Handler) http.Handler
	builds   map[Target]Digest
	script   func(t *testing.T, conn *wire.Conn, call *wire.Call, fds []*os.File)
	conn     func(net.Conn) // sees each accepted server connection (TLS) before it is served
	token    string
	grant    Grant
	build    Build
	limits   Limits
	// writeByte shortens serve's HTTP/2 connection write timeout for a test, only where serve sets one.
	writeByte time.Duration
}

// testTokens are the tokens a harness accepts unless the test brings its own authenticator.
func testTokens(grant Grant) fakeAuth {
	return fakeAuth{"secret-token": grant, "other-token": Grant{Name: "other"}}
}

func newHarness(t *testing.T, o *harnessOpts) *harness {
	t.Helper()
	dir := filepath.Join(t.TempDir(), "tls")
	if err := os.Mkdir(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	id, err := LoadIdentity(context.Background(), dir, time.Now())
	if err != nil {
		t.Fatal(err)
	}
	if o.policy == nil {
		o.policy = allowAll{}
	}
	if o.token == "" {
		o.token = "secret-token"
	}
	h := &harness{core: &fakeCore{t: t, script: o.script}, blobs: newMemBlobs(t), log: &bytes.Buffer{}, httpLog: &lockedLog{}, pin: id.Pin}
	if o.auth == nil {
		o.auth = testTokens(o.grant)
	}
	var core Dialer = h.core
	if o.dialer != nil {
		core = o.dialer
	}
	var blobs BlobStore = h.blobs
	if o.store != nil {
		blobs = o.store
	}
	srv, err := NewServer(&Config{
		Auth: o.auth, Policy: o.policy, Blobs: blobs, Core: core, Builds: o.builds, Unpinned: o.builds == nil,
		Log: slog.New(slog.NewTextHandler(&lockedWriter{w: h.log}, nil)), Limits: o.limits, Audit: o.audit, Journal: o.journal, Enroller: o.enroller, ClientKit: o.kit, Pin: id.Pin,
	})
	if err != nil {
		t.Fatal(err)
	}
	h.srv = srv
	hs := srv.HTTPServer(&id)
	handler := hs.Handler
	if o.wrap != nil {
		handler = o.wrap(handler)
	}
	h.server = httptest.NewUnstartedServer(handler)
	h.server.Config.ErrorLog = log.New(io.MultiWriter(os.Stderr, h.httpLog), "", log.LstdFlags)
	// Run serve's own HTTP/2 settings and timeouts, not httptest's defaults. Protocols stays open to HTTP/1 here so the
	// handler's own HTTP/2 guard can be tested (TestHTTP1Refused).
	h.server.Config.HTTP2 = hs.HTTP2
	if o.writeByte > 0 && hs.HTTP2 != nil && hs.HTTP2.WriteByteTimeout > 0 {
		h2 := *hs.HTTP2
		h2.WriteByteTimeout = o.writeByte
		h.server.Config.HTTP2 = &h2
	}
	h.server.Config.ReadHeaderTimeout, h.server.Config.IdleTimeout = hs.ReadHeaderTimeout, hs.IdleTimeout
	h.server.Config.MaxHeaderBytes = hs.MaxHeaderBytes
	if o.conn != nil {
		h.server.Config.ConnContext = func(ctx context.Context, c net.Conn) context.Context {
			o.conn(c)
			return WithConn(ctx, c)
		}
	} else {
		h.server.Config.ConnContext = WithConn
	}
	h.server.EnableHTTP2 = true
	h.server.TLS = ServerTLS(&id.Cert)
	h.server.StartTLS()
	t.Cleanup(h.server.Close)
	t.Cleanup(func() { // the fake core reports through t, so it must finish before the test does
		if !h.core.wait(10 * time.Second) {
			t.Error("the fake core did not finish")
		}
	})
	h.client, err = NewClient(h.server.URL, id.Pin, o.token, o.build, t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	h.client.retry = []time.Duration{time.Millisecond}
	return h
}

type lockedWriter struct {
	w  io.Writer
	mu sync.Mutex
}

func (l *lockedWriter) Write(b []byte) (int, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.w.Write(b)
}

// lockedLog is a log that a test reads while the server still writes it.
type lockedLog struct {
	b  bytes.Buffer
	mu sync.Mutex
}

func (l *lockedLog) Write(b []byte) (int, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.b.Write(b) //nolint:wrapcheck // a bytes.Buffer never fails
}

func (l *lockedLog) contains(s string) bool {
	l.mu.Lock()
	defer l.mu.Unlock()
	return bytes.Contains(l.b.Bytes(), []byte(s))
}

func testCall(device wire.DeviceID, fds ...wire.FDSpec) *wire.Call {
	if fds == nil {
		fds = []wire.FDSpec{}
	}
	return &wire.Call{V: wire.Version, ID: wire.CallID(rand.Text()), Verb: "tap", Args: []byte(`{}`), Device: device, Reply: wire.ReplyText,
		Output: wire.OutputHuman, Env: map[string]string{}, Cwd: "/", FDs: fds, Origin: wire.OriginCLI}
}

func mustSend(t *testing.T, conn *wire.Conn, f wire.Frame, files ...*os.File) {
	t.Helper()
	if err := conn.Send(f, files...); err != nil {
		t.Errorf("core send %s: %v", f.Type(), err)
	}
}

func tempFile(t *testing.T, data []byte) *os.File {
	t.Helper()
	path := filepath.Join(t.TempDir(), "f")
	if err := os.WriteFile(path, data, 0o600); err != nil {
		t.Fatal(err)
	}
	f, err := os.Open(path) // #nosec G304 -- test directory
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = f.Close() })
	return f
}

package https

import (
	"bytes"
	"context"
	"crypto/tls"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/url"
	"os"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"frostline/api/wire"
)

// revocable is an authenticator whose grants can be withdrawn, as serve's token store's can.
type revocable struct {
	fakeAuth
	revoked atomic.Bool
	checks  atomic.Int32
	denied  atomic.Int32 // the checks that answered false
}

func (r *revocable) Valid(context.Context, Grant) bool {
	r.checks.Add(1)
	if r.revoked.Load() {
		r.denied.Add(1)
		return false
	}
	return true
}

type auditLog struct {
	events []Event
	mu     sync.Mutex
}

func (a *auditLog) Record(ev *Event) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.events = append(a.events, *ev)
}

func (a *auditLog) only(t *testing.T) Event {
	t.Helper()
	a.mu.Lock()
	defer a.mu.Unlock()
	if len(a.events) != 1 {
		t.Fatalf("%d audit events: %+v", len(a.events), a.events)
	}
	return a.events[0]
}

// waitAudit waits for the handler's deferred record, which runs after the response ended.
func (a *auditLog) wait(t *testing.T) {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for {
		a.mu.Lock()
		n := len(a.events)
		a.mu.Unlock()
		if n > 0 {
			return
		}
		if time.Now().After(deadline) {
			t.Fatal("no audit event")
		}
		time.Sleep(5 * time.Millisecond)
	}
}

func newRevocable(grant Grant) *revocable {
	return &revocable{fakeAuth: testTokens(grant)}
}

// A revoked token's live call stream ends at the first revalidation that sees the revoke, the core's call is cancelled, and the
// audit line says why. The first denial is the measure, not the wall clock: the cut used to be bound at 2 s from the revoke, and
// a stalled process (a loaded check, or a 1-3 s SIGSTOP of the test process) overran that with the cut still on the first denial.
func TestRevokeCutsALiveCall(t *testing.T) {
	auth, log := newRevocable(Grant{Name: "laptop"}), &auditLog{}
	started, coreClosed := make(chan struct{}), make(chan struct{})
	h := newHarness(t, &harnessOpts{auth: auth, audit: log, limits: Limits{Revalidate: 50 * time.Millisecond},
		script: func(_ *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			_ = conn.Send(wire.Accepted{Call: "srv"})
			close(started)
			for { // a long call: it ends only when serve closes its connection
				if _, _, err := conn.Recv(); err != nil {
					close(coreClosed)
					return
				}
			}
		}})
	done := make(chan error, 1)
	go func() {
		_, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{Stdout: io.Discard, Stderr: io.Discard}, nil, nil)
		done <- err
	}()
	select { // a call that fails before the core has it ends the test; it must not wait on started for ever
	case <-started:
	case err := <-done:
		t.Fatalf("the call ended before the core took it: %v", err)
	}
	begin := time.Now()
	auth.revoked.Store(true)
	select {
	case err := <-done:
		if err == nil {
			t.Fatal("a revoked token's call finished normally")
		}
	case <-time.After(5 * time.Second):
		t.Fatal("a revoked token's call stream is still open after 5 s")
	}
	select {
	case <-coreClosed:
	case <-time.After(5 * time.Second):
		t.Fatal("the core's call was not cancelled")
	}
	if n := auth.denied.Load(); n != 1 {
		t.Fatalf("the call was cut after %d denials, not at the first (%s)", n, time.Since(begin))
	}
	log.wait(t)
	ev := log.only(t)
	if ev.Outcome != "revoked" || ev.Token != "laptop" || ev.Verb != "tap" || ev.Device != "alice" || ev.Route != "call" {
		t.Fatalf("audit event %+v", ev)
	}
}

// The default interval keeps serve's promise: a revoke cuts a live stream within 5 s.
func TestRevokeWithTheDefaultIntervalCutsWithinFiveSeconds(t *testing.T) {
	auth := newRevocable(Grant{Name: "laptop"})
	started := make(chan struct{})
	h := newHarness(t, &harnessOpts{auth: auth,
		script: func(_ *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			_ = conn.Send(wire.Accepted{Call: "srv"})
			close(started)
			for {
				if _, _, err := conn.Recv(); err != nil {
					return
				}
			}
		}})
	done := make(chan error, 1)
	go func() {
		_, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{Stdout: io.Discard, Stderr: io.Discard}, nil, nil)
		done <- err
	}()
	select { // as in TestRevokeCutsALiveCall: a call that fails before the core has it must not hang the test
	case <-started:
	case err := <-done:
		t.Fatalf("the call ended before the core took it: %v", err)
	}
	begin := time.Now()
	auth.revoked.Store(true)
	select {
	case err := <-done:
		if err == nil {
			t.Fatal("finished normally")
		}
	case <-time.After(5 * time.Second):
		t.Fatal("still open after 5 s")
	}
	if took := time.Since(begin); took >= 5*time.Second {
		t.Fatalf("the cut took %s", took)
	}
}

// A revoked token's client that has stopped reading cannot hold the stream open until the stall deadline.
func TestRevokeCutsAClientThatStoppedReading(t *testing.T) {
	auth := newRevocable(Grant{Name: "laptop"})
	accepted := make(chan struct{})
	small := func(c net.Conn) {
		if tc, ok := c.(*tls.Conn); ok {
			if tcp, ok := tc.NetConn().(*net.TCPConn); ok {
				_ = tcp.SetWriteBuffer(32 << 10)
			}
		}
	}
	left := make(chan struct{})
	h := newHarness(t, &harnessOpts{auth: auth, conn: small, limits: Limits{Revalidate: 50 * time.Millisecond, Stall: time.Minute},
		writeByte: time.Minute,
		wrap: func(next http.Handler) http.Handler {
			return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Method == http.MethodPost {
					defer close(left)
				}
				next.ServeHTTP(w, r)
			})
		},
		script: func(_ *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			_ = conn.Send(wire.Accepted{Call: "srv"})
			close(accepted)
			big := bytes.Repeat([]byte("x"), 64<<10)
			for range 4096 {
				if conn.Send(wire.Out{B64: big}) != nil {
					return
				}
			}
		}})
	f := newFreezer(t, strings.TrimPrefix(h.server.URL, "https://"))
	u, err := url.Parse("https://" + f.ln.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	tr := clientTransport(h.pin, time.Hour, time.Hour)
	tr.HTTP2.MaxReceiveBufferPerStream, tr.HTTP2.MaxReceiveBufferPerConnection = 1<<30, 1<<30
	c := newClient(u, &http.Client{Transport: tr}, "secret-token", Build{}, t.TempDir())
	ctx, stop := context.WithCancel(context.Background())
	defer stop()
	go func() { _, _ = c.Call(ctx, testCall("alice"), nil, Streams{Stdout: io.Discard}, nil, nil) }()
	<-accepted
	close(f.frozen)
	begin := time.Now()
	auth.revoked.Store(true)
	select {
	case <-left: // the handler itself returned: it was not left blocked in a write to the dead client
	case <-time.After(8 * time.Second):
		t.Fatal("a revoked token whose client stopped reading still holds its stream (the write was not woken)")
	}
	if !h.core.wait(8 * time.Second) {
		t.Fatal("a revoked token whose client stopped reading still holds the core call")
	}
	if took := time.Since(begin); took > 5*time.Second {
		t.Fatalf("the cut took %s", took)
	}
}

// A revoked token's blob upload ends too: a body that is still arriving is not read further.
func TestRevokeCutsABlobUpload(t *testing.T) {
	auth := newRevocable(Grant{Name: "laptop"})
	entered, left := make(chan struct{}), make(chan struct{})
	h := newHarness(t, &harnessOpts{auth: auth, limits: Limits{Revalidate: 50 * time.Millisecond},
		wrap: func(next http.Handler) http.Handler {
			return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Method == http.MethodPut {
					close(entered)
					defer close(left)
				}
				next.ServeHTTP(w, r)
			})
		}})
	pr, pw := io.Pipe()
	defer func() { _ = pw.Close() }()
	req, err := h.client.request(context.Background(), http.MethodPut, "/v2/blob/"+someDigest.String(), pr)
	if err != nil {
		t.Fatal(err)
	}
	req.ContentLength = 100
	req.Header.Set("Content-Range", "bytes 0-99/100")
	done := make(chan struct{})
	go func() {
		defer close(done)
		if resp, derr := h.client.http.Do(req); derr == nil {
			_ = resp.Body.Close()
		}
	}()
	if _, err = pw.Write(make([]byte, 10)); err != nil {
		t.Fatal(err)
	}
	<-entered
	auth.revoked.Store(true)
	select {
	case <-left:
	case <-time.After(5 * time.Second):
		t.Fatal("a revoked token's upload body is still being read after 5 s")
	}
	_ = pw.Close()
	<-done
}

// A call that ends on its own is not a revoke: the audit line carries its exit code, and the watcher stops with the call.
func TestAuditRecordsAnExitAndAScopeRefusal(t *testing.T) {
	for _, c := range []struct {
		name    string
		policy  Policy
		outcome string
		exit    int
	}{{"an exit", allowAll{}, "exit", 7}, {"a refusal", denyVerb("tap"), "refused:scope", 0}} {
		auth, log := newRevocable(Grant{Name: "laptop"}), &auditLog{}
		h := newHarness(t, &harnessOpts{auth: auth, audit: log, policy: c.policy, limits: Limits{Revalidate: 20 * time.Millisecond},
			script: func(_ *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
				mustSend(t, conn, wire.Accepted{Call: "srv"})
				mustSend(t, conn, wire.Exit{Code: 7})
			}})
		exit, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{Stdout: io.Discard, Stderr: io.Discard}, nil, nil)
		if c.exit != 0 && (err != nil || exit.Code != c.exit) {
			t.Fatalf("%s: %v %+v", c.name, err, exit)
		}
		log.wait(t)
		ev := log.only(t)
		if ev.Outcome != c.outcome || ev.Exit != c.exit || ev.Token != "laptop" || ev.Verb != "tap" || ev.Elapsed <= 0 || ev.At.IsZero() {
			t.Errorf("%s: audit event %+v", c.name, ev)
		}
	}
}

// A grant that is never withdrawn is never cut, and an authenticator without Valid is never asked.
func TestNoRevokeNoCut(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, limits: Limits{Revalidate: 20 * time.Millisecond},
		script: func(_ *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			mustSend(t, conn, wire.Accepted{Call: "srv"})
			time.Sleep(200 * time.Millisecond) // ten revalidation intervals
			mustSend(t, conn, wire.Exit{Code: 0})
		}})
	if _, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{Stdout: io.Discard, Stderr: io.Discard}, nil, nil); err != nil {
		t.Fatal(err)
	}
	auth := newRevocable(Grant{Name: "x"})
	h2 := newHarness(t, &harnessOpts{auth: auth, limits: Limits{Revalidate: 20 * time.Millisecond},
		script: func(_ *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			mustSend(t, conn, wire.Accepted{Call: "srv"})
			time.Sleep(200 * time.Millisecond)
			mustSend(t, conn, wire.Exit{Code: 0})
		}})
	if _, err := h2.client.Call(context.Background(), testCall("alice"), nil, Streams{Stdout: io.Discard, Stderr: io.Discard}, nil, nil); err != nil {
		t.Fatal(err)
	}
	if auth.checks.Load() < 3 {
		t.Fatalf("a live call was revalidated %d times in 10 intervals", auth.checks.Load())
	}
}

func TestRevalidateIntervalIsBounded(t *testing.T) {
	_, err := NewServer(&Config{Auth: fakeAuth{}, Policy: allowAll{}, Blobs: newMemBlobs(t), Core: &fakeCore{t: t}, Unpinned: true,
		Log: slog.New(slog.NewTextHandler(io.Discard, nil)), Limits: Limits{Revalidate: MaxRevalidate + time.Second}})
	if err == nil {
		t.Fatal("an interval that cannot keep the 5 s promise is accepted")
	}
}

// A revoked token's output fetch ends too: the route is under the same guard, and a write blocked on a client that stopped
// reading is woken and not re-armed.
func TestRevokeCutsAnOutFetch(t *testing.T) {
	auth := newRevocable(Grant{Name: "laptop"})
	left := make(chan struct{})
	h := newHarness(t, &harnessOpts{auth: auth, limits: Limits{Revalidate: 50 * time.Millisecond, Stall: time.Minute},
		wrap: func(next http.Handler) http.Handler {
			return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Method == http.MethodGet {
					defer close(left)
				}
				next.ServeHTTP(w, r)
			})
		}, script: parkedScript()})
	d := h.parkOn(outBytes(t, 32<<20))
	req, err := h.client.request(t.Context(), http.MethodGet, "/v2/out/"+d.String(), http.NoBody)
	if err != nil {
		t.Fatal(err)
	}
	resp, err := h.client.do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = resp.Body.Close() }() // never read: flow control stops serve's writes
	begin := time.Now()
	auth.revoked.Store(true)
	select {
	case <-left:
	case <-time.After(5 * time.Second):
		t.Fatal("a revoked token's output fetch is still being served after 5 s")
	}
	if took := time.Since(begin); took > 5*time.Second {
		t.Fatalf("the cut took %s", took)
	}
}

// wakingRevocable says when its grants changed, as serve's token store does when another process replaces the token file.
type wakingRevocable struct {
	*revocable
	changed chan struct{}
	mu      sync.Mutex
}

func (w *wakingRevocable) Changed() <-chan struct{} {
	w.mu.Lock()
	defer w.mu.Unlock()
	return w.changed
}

func (w *wakingRevocable) revoke() {
	w.revoked.Store(true)
	w.mu.Lock()
	close(w.changed)
	w.changed = make(chan struct{})
	w.mu.Unlock()
}

// With a wake source a revoke cuts the call at once, not at the next periodic check (here the check is three seconds away).
func TestRevokeIsSeenAtOnceWhenTheStoreSaysItChanged(t *testing.T) {
	auth, log := &wakingRevocable{revocable: newRevocable(Grant{Name: "laptop"}), changed: make(chan struct{})}, &auditLog{}
	started := make(chan struct{})
	h := newHarness(t, &harnessOpts{auth: auth, audit: log, limits: Limits{Revalidate: MaxRevalidate},
		script: func(_ *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			_ = conn.Send(wire.Accepted{Call: "srv"})
			close(started)
			for {
				if _, _, err := conn.Recv(); err != nil {
					return
				}
			}
		}})
	done := make(chan error, 1)
	go func() {
		_, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{Stdout: io.Discard, Stderr: io.Discard}, nil, nil)
		done <- err
	}()
	select { // as in TestRevokeCutsALiveCall: a call that fails before the core has it must not hang the test
	case <-started:
	case err := <-done:
		t.Fatalf("the call ended before the core took it: %v", err)
	}
	begin := time.Now()
	auth.revoke()
	select {
	case err := <-done:
		if err == nil {
			t.Fatal("a revoked token's call finished normally")
		}
	case <-time.After(2 * time.Second):
		t.Fatal("the revoke was not seen before the periodic check")
	}
	if took := time.Since(begin); took > time.Second {
		t.Fatalf("the cut took %s although the store said it changed", took)
	}
}

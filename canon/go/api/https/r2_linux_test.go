package https

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"crypto/tls"
	"errors"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	"frostline/api/wire"
)

// slowConn throttles what the client sends to bps bytes per second (from the round 2 review's probes).
type slowConn struct {
	net.Conn
	bps int
}

func (c slowConn) Write(b []byte) (int, error) {
	total := 0
	for len(b) > 0 {
		n := min(len(b), 4096)
		w, err := c.Conn.Write(b[:n])
		total += w
		if err != nil {
			return total, err //nolint:wrapcheck // a conn passes its errors through
		}
		time.Sleep(time.Duration(n) * time.Second / time.Duration(c.bps))
		b = b[n:]
	}
	return total, nil
}

func throttle(t *testing.T, c *Client, bps int) {
	t.Helper()
	tr, ok := c.http.Transport.(*http.Transport)
	if !ok {
		t.Fatal("not an http.Transport")
	}
	var d net.Dialer
	tr.DialContext = func(ctx context.Context, network, addr string) (net.Conn, error) {
		conn, err := d.DialContext(ctx, network, addr)
		if err != nil {
			return nil, err //nolint:wrapcheck // test dialer
		}
		return slowConn{Conn: conn, bps: bps}, nil
	}
}

func randomBytes(t *testing.T, n int) []byte {
	t.Helper()
	b := make([]byte, n)
	if _, err := rand.Read(b); err != nil {
		t.Fatal(err)
	}
	return b
}

// F1: the body deadline is a no-progress limit. A body sent far slower than the whole 512 KB over that limit, but
// steadily, is accepted in one PUT.
func TestSlowSteadyBodyIsAccepted(t *testing.T) {
	// The idle limit is long next to the 40 ms between writes, so a stall of this whole process (client and serve alike) does not
	// read as a stalled body (12-09: 300 ms failed at load ~370); the body still takes 2.5 times the limit in all.
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, limits: Limits{Body: 2 * time.Second}})
	data := randomBytes(t, 512<<10)
	d := Digest(sha256.Sum256(data))
	pr, pw := io.Pipe()
	go func() {
		for b := data; len(b) > 0; b = b[min(len(b), 4096):] { // 100 KB/s: about 5 s, 2.5 times the limit
			if _, err := pw.Write(b[:min(len(b), 4096)]); err != nil {
				return
			}
			time.Sleep(40 * time.Millisecond)
		}
		_ = pw.Close()
	}()
	req, err := h.client.request(context.Background(), http.MethodPut, "/v2/blob/"+d.String(), pr)
	if err != nil {
		t.Fatal(err)
	}
	req.ContentLength = int64(len(data))
	req.Header.Set("Content-Range", "bytes 0-524287/524288")
	if st, err := h.client.blobAnswer(req); err != nil || !st.Committed {
		t.Fatalf("a slow but steady body was refused: %+v %v", st, err)
	}
}

// F1: a body that stalls is refused as retryable, so the client re-reads the state and continues.
func TestStalledBodyIsRetryable(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, limits: Limits{Body: 300 * time.Millisecond}})
	pr, pw := io.Pipe()
	defer func() { _ = pw.Close() }()
	req, err := h.client.request(context.Background(), http.MethodPut, "/v2/blob/"+someDigest.String(), pr)
	if err != nil {
		t.Fatal(err)
	}
	req.ContentLength = 100
	req.Header.Set("Content-Range", "bytes 0-99/100")
	go func() { _, _ = pw.Write(make([]byte, 10)) }()
	_, err = h.client.blobAnswer(req)
	if err != nil && !isTransient(err) {
		t.Fatalf("a stalled body must be retryable, got %v", err)
	}
	if err == nil {
		t.Fatal("a stalled body was accepted")
	}
	if !strings.Contains(err.Error(), "(no data for 300ms)") { // the refusal says it was the box's own limit
		t.Fatalf("a stalled body's refusal: %v", err)
	}
}

// A body still arriving when the whole-body limit runs out is refused for that limit, not as a stall: the read
// deadline is the earlier of the two, so both expire the same way.
func TestABodyPastTheWholeLimitSaysSo(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, limits: Limits{Body: time.Minute, BodyCap: 500 * time.Millisecond}})
	pr, pw := io.Pipe()
	defer func() { _ = pw.Close() }()
	req, err := h.client.request(context.Background(), http.MethodPut, "/v2/blob/"+someDigest.String(), pr)
	if err != nil {
		t.Fatal(err)
	}
	req.ContentLength = 1000
	req.Header.Set("Content-Range", "bytes 0-999/1000")
	go func() { // 10 bytes each 50 ms: 5 s for the body, never a minute without data
		for range 100 {
			if _, werr := pw.Write(make([]byte, 10)); werr != nil {
				return
			}
			time.Sleep(50 * time.Millisecond)
		}
	}()
	_, err = h.client.blobAnswer(req)
	if err == nil || !isTransient(err) {
		t.Fatalf("a body past the whole limit must be refused as retryable, got %v", err)
	}
	if !strings.Contains(err.Error(), "(the body took longer than 500ms)") {
		t.Fatalf("a body past the whole limit's refusal: %v", err)
	}
}

// F2: two uploads of one blob both finish: progress by either refills the other's budget.
func TestConcurrentUploadersBothFinish(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}})
	data := randomBytes(t, 5*MaxBlobRequest)
	want := Digest(sha256.Sum256(data))
	for round := range 1 { // the review reproduced the failure in 2 of 2 rounds
		h.blobs.mu.Lock()
		delete(h.blobs.blobs, want)
		h.blobs.mu.Unlock()
		var wg sync.WaitGroup
		errs := make([]error, 2)
		for i := range 2 {
			c, err := NewClient(h.server.URL, h.pin, "secret-token", Build{}, t.TempDir())
			if err != nil {
				t.Fatal(err)
			}
			c.retry = []time.Duration{50 * time.Millisecond, 100 * time.Millisecond, 200 * time.Millisecond, 400 * time.Millisecond}
			throttle(t, c, 8<<20) // one 8 MiB PUT a second: the race the review measured
			f := tempFile(t, data)
			wg.Go(func() { _, errs[i] = c.Upload(context.Background(), f) })
		}
		wg.Wait()
		for i, err := range errs {
			if err != nil {
				t.Errorf("round %d uploader %d: %v", round, i, err)
			}
		}
	}
}

// F2: a server that moves the offset forward and back cannot keep the client uploading forever.
func TestUploadEndsAgainstAnOscillatingServer(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, wrap: func(http.Handler) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			switch {
			case r.Method == http.MethodHead:
				blobHeaders(w, BlobState{Offset: 0, Size: 3})
			case strings.HasPrefix(r.Header.Get("Content-Range"), "bytes 0-"):
				blobHeaders(w, BlobState{Offset: 1, Size: 3}) // "advance by one"
			default:
				refuse(w, KindBlobRange, "back to the start")
				return
			}
			w.WriteHeader(http.StatusOK)
		})
	}})
	ctx, stop := context.WithTimeout(context.Background(), 5*time.Second)
	defer stop()
	if _, err := h.client.Upload(ctx, tempFile(t, []byte("abc"))); !errors.Is(err, ErrBlobRange) || errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("want the upload to give up with blob_range, got %v", err)
	}
}

// F3: Ctrl-C during the uploads cancels them at once and never starts the call.
func TestInterruptDuringUploadNeverStartsTheCall(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"},
		script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			t.Error("the call reached the core after an interrupt during its upload")
			mustSend(t, conn, wire.Exit{Code: 130})
		}})
	throttle(t, h.client, 200<<10)
	interrupts := make(chan os.Signal, 1)
	go func() { time.Sleep(300 * time.Millisecond); interrupts <- syscall.SIGINT }()
	start := time.Now()
	call := testCall("alice", wire.FDSpec{Name: "app", Kind: wire.FDInFile})
	_, err := h.client.Call(context.Background(), call, []*os.File{tempFile(t, randomBytes(t, 600<<10))}, Streams{}, interrupts, nil)
	if !errors.Is(err, ErrInterrupted) || time.Since(start) > 2*time.Second || h.core.dialled() != 0 {
		t.Fatalf("after %v: err %v, dials %d", time.Since(start).Round(time.Millisecond), err, h.core.dialled())
	}
}

// F4: a call frame that starts and stalls is cut off by CallHead and frees its slot. The handler's entry and exit are
// observed directly, so the test does not race the short CallHead.
func TestStalledCallHeadFreesItsSlot(t *testing.T) {
	entered, left := make(chan struct{}), make(chan struct{})
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, limits: Limits{PerToken: 1, CallHead: 300 * time.Millisecond},
		wrap: func(next http.Handler) http.Handler {
			return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path == "/v2/call" {
					close(entered)
					defer close(left) // after the guard's deferred release of the slot
				}
				next.ServeHTTP(w, r)
			})
		}})
	pr, pw := io.Pipe()
	defer func() { _ = pw.Close() }()
	req, err := h.client.request(context.Background(), http.MethodPost, "/v2/call", pr)
	if err != nil {
		t.Fatal(err)
	}
	go func() {
		if resp, derr := h.client.http.Do(req); derr == nil {
			_ = resp.Body.Close()
		}
	}()
	_, _ = pw.Write([]byte{0, 0}) // two bytes of a frame, then nothing
	<-entered
	select {
	case <-left:
	case <-time.After(5 * time.Second):
		t.Fatal("a stalled call frame still holds its slot")
	}
	if got := h.headStatus(t, someDigest); got != http.StatusOK {
		t.Fatalf("the slot was not freed: HEAD answered %d", got)
	}
}

// F4: an idle interactive call outlives Stall and CallHead: output after a quiet gap, stdin after CallHead.
func TestIdleCallSurvivesDeadlines(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, limits: Limits{Stall: 200 * time.Millisecond, CallHead: 200 * time.Millisecond},
		script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			mustSend(t, conn, wire.Accepted{Call: "srv"})
			time.Sleep(700 * time.Millisecond) // quiet: no frame for longer than Stall
			mustSend(t, conn, wire.Out{B64: []byte("late\n")})
			for { // stdin arrives after CallHead
				f, _, err := conn.Recv()
				if err != nil {
					t.Errorf("core lost the stream: %v", err)
					return
				}
				if _, ok := f.(wire.StdinEOF); ok {
					break
				}
			}
			mustSend(t, conn, wire.Exit{Code: 0})
		}})
	pr, pw := io.Pipe()
	go func() {
		time.Sleep(1200 * time.Millisecond)
		_, _ = pw.Write([]byte("hi"))
		_ = pw.Close()
	}()
	var out bytes.Buffer
	exit, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{Stdin: pr, Stdout: &out}, nil, nil)
	if err != nil || out.String() != "late\n" {
		t.Fatalf("idle call: exit=%v err=%v out=%q", exit, err, out.String())
	}
}

// A 5xx answer is retried.
func TestServerErrorIsRetried(t *testing.T) {
	var heads atomic.Int32
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, wrap: func(next http.Handler) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.Method == http.MethodHead && heads.Add(1) == 1 {
				refuse(w, KindUnavailable, "briefly down")
				return
			}
			next.ServeHTTP(w, r)
		})
	}})
	if _, err := h.client.Upload(context.Background(), tempFile(t, []byte("x"))); err != nil {
		t.Fatalf("a 503 was not retried: %v", err)
	}
}

// A malformed client frame after the call closes the core connection at once.
func TestMalformedClientFrameClosesTheCore(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"},
		script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			if _, _, err := conn.Recv(); err == nil {
				t.Error("the core got a frame from a malformed stream")
			}
		}})
	body, err := wire.AppendFrame(nil, *testCall("alice"))
	if err != nil {
		t.Fatal(err)
	}
	body = append(body, 0, 0, 0, 5, '{', 'b', 'a', 'd', '!')
	pr, pw := io.Pipe()
	defer func() { _ = pw.Close() }() // the body stays open: only the pump can end the call
	go func() { _, _ = pw.Write(body) }()
	req, err := h.client.request(context.Background(), http.MethodPost, "/v2/call", pr)
	if err != nil {
		t.Fatal(err)
	}
	resp, err := h.client.http.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = resp.Body.Close() }()
	if !h.core.wait(3 * time.Second) {
		t.Fatal("a malformed client frame left the core connection open")
	}
}

// An unauthenticated stale client learns to update but not which build the kit pins.
func TestStaleClientWithoutTokenLearnsNoDigest(t *testing.T) {
	want := Digest(sha256.Sum256([]byte("kit build")))
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, token: "wrong", builds: map[Target]Digest{"darwin-arm64": want},
		build: Build{Target: "darwin-arm64", Digest: sha256.Sum256([]byte("old"))}})
	req, err := h.client.request(context.Background(), http.MethodHead, "/v2/blob/"+someDigest.String(), http.NoBody)
	if err != nil {
		t.Fatal(err)
	}
	resp, err := h.client.http.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	_ = resp.Body.Close()
	if resp.StatusCode != http.StatusConflict || resp.Header.Get(HeaderUpdateWant) != "" {
		t.Fatalf("answer %d, Want %q: the pinned digest reached an unauthenticated peer", resp.StatusCode, resp.Header.Get(HeaderUpdateWant))
	}
}

// After the exit frame the stream must end soon; a server that holds it open does not hang the client.
func TestStreamHeldOpenAfterExitIsBounded(t *testing.T) {
	exitFrame, err := wire.AppendFrame(nil, wire.Exit{Code: 0})
	if err != nil {
		t.Fatal(err)
	}
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, wrap: func(next http.Handler) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.URL.Path != "/v2/call" {
				next.ServeHTTP(w, r)
				return
			}
			w.WriteHeader(http.StatusOK)
			_, _ = w.Write(exitFrame)
			_ = http.NewResponseController(w).Flush()
			<-r.Context().Done()
		})
	}})
	h.client.exitGrace = 200 * time.Millisecond
	ctx, stop := context.WithTimeout(context.Background(), 5*time.Second)
	defer stop()
	start := time.Now()
	if _, err := h.client.Call(ctx, testCall("alice"), nil, Streams{}, nil, nil); !errors.Is(err, wire.ErrProtocol) || time.Since(start) > 2*time.Second {
		t.Fatalf("after %v: %v", time.Since(start).Round(time.Millisecond), err)
	}
}

// F5 (contract, in the fake): a whole blob left uncommitted by a crash is recovered, not refused as malformed.
func TestWholeUncommittedBlobIsRecovered(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}})
	data := []byte("whole but not committed")
	d := Digest(sha256.Sum256(data))
	h.blobs.mu.Lock()
	h.blobs.blobs[d] = &memBlob{data: append([]byte(nil), data...), size: int64(len(data))}
	h.blobs.mu.Unlock()
	if _, err := h.client.Upload(context.Background(), tempFile(t, data)); err != nil || h.blobs.received != 0 {
		t.Fatalf("recovery: %v (resent %d bytes)", err, h.blobs.received)
	}
}

// F5: a mismatch drops the partial at once; the next correct upload starts clean.
func TestMismatchDropsThePartial(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}})
	req, err := h.client.request(context.Background(), http.MethodPut, "/v2/blob/"+someDigest.String(), strings.NewReader("abc"))
	if err != nil {
		t.Fatal(err)
	}
	req.Header.Set("Content-Range", "bytes 0-2/3")
	if _, err := h.client.blobAnswer(req); !errors.Is(err, ErrDigestMismatch) {
		t.Fatalf("want a mismatch, got %v", err)
	}
	if st, _ := h.blobs.Stat(context.Background(), someDigest); st != (BlobState{}) {
		t.Fatalf("a mismatched partial was kept: %+v", st)
	}
}

// R1: a real file upload over a slow link: progress is seen per small DATA frame, so a no-progress limit shorter than one
// 512 KiB frame on that link still passes.
func TestRealFileUploadOnASlowLink(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, limits: Limits{Body: time.Second}})
	throttle(t, h.client, 200<<10) // a 512 KiB frame would take 2.6 s
	h.client.retry = nil
	data := randomBytes(t, 1<<20)
	if got, err := h.client.Upload(context.Background(), tempFile(t, data)); err != nil || got != Digest(sha256.Sum256(data)) {
		t.Fatalf("a steady 200 KB/s file upload failed: %v", err)
	}
}

// R2: serve's HTTP/2 stream cap holds per connection: 33 concurrent calls never share one connection beyond 32 streams.
// The overflow call may fail on the client (its body pipe cannot be replayed onto a new connection); a real client stays
// far below 32 streams because a token runs at most 8 requests.
func TestStreamCapPerConnection(t *testing.T) {
	release := make(chan struct{})
	var mu sync.Mutex
	active, peak := map[string]int{}, 0
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, limits: Limits{PerToken: 64, Total: 64, Member: 64},
		wrap: func(next http.Handler) http.Handler {
			return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path == "/v2/call" {
					mu.Lock()
					active[r.RemoteAddr]++ // one TCP connection per remote address
					peak = max(peak, active[r.RemoteAddr])
					mu.Unlock()
					defer func() { mu.Lock(); active[r.RemoteAddr]--; mu.Unlock() }()
				}
				next.ServeHTTP(w, r)
			})
		},
		script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			mustSend(t, conn, wire.Accepted{Call: "srv"})
			<-release
			mustSend(t, conn, wire.Exit{Code: 0})
		}})
	errs := make(chan error, 33)
	for range 33 {
		go func() {
			_, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil, nil)
			errs <- err
		}()
	}
	for deadline := time.Now().Add(10 * time.Second); h.core.dialled() < 32 && time.Now().Before(deadline); {
		time.Sleep(10 * time.Millisecond)
	}
	time.Sleep(300 * time.Millisecond) // give a 33rd stream every chance to open
	close(release)
	failed := 0
	for range 33 {
		if err := <-errs; err != nil {
			failed++
		}
	}
	mu.Lock()
	defer mu.Unlock()
	if peak > 32 || h.core.dialled() < 32 || failed > 0 {
		t.Fatalf("peak %d streams on one connection (serve allows 32), %d calls ran, %d failed", peak, h.core.dialled(), failed)
	}
}

// R3: the overall body cap ends an upload that keeps trickling.
func TestBodyCapEndsATrickle(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, limits: Limits{Body: 300 * time.Millisecond, BodyCap: 800 * time.Millisecond}})
	data := randomBytes(t, 200<<10)
	d := Digest(sha256.Sum256(data))
	pr, pw := io.Pipe()
	defer func() { _ = pw.Close() }()
	go func() {
		for b := data; len(b) > 0; b = b[min(len(b), 4096):] { // steady, about 2 s in all
			if _, err := pw.Write(b[:min(len(b), 4096)]); err != nil {
				return
			}
			time.Sleep(40 * time.Millisecond)
		}
		_ = pw.Close()
	}()
	req, err := h.client.request(context.Background(), http.MethodPut, "/v2/blob/"+d.String(), pr)
	if err != nil {
		t.Fatal(err)
	}
	req.ContentLength = int64(len(data))
	req.Header.Set("Content-Range", "bytes 0-204799/204800")
	if st, err := h.client.blobAnswer(req); err == nil || !isTransient(err) {
		t.Fatalf("a body past the overall cap: %+v %v", st, err)
	}
}

// freezer forwards TCP both ways until frozen, then holds both connections open and silent: a dead path.
type freezer struct {
	ln     net.Listener
	frozen chan struct{}
	conns  []net.Conn
	mu     sync.Mutex
}

func newFreezer(t *testing.T, target string) *freezer {
	t.Helper()
	var lc net.ListenConfig
	ln, err := lc.Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	f := &freezer{ln: ln, frozen: make(chan struct{})}
	go func() {
		for {
			in, err := ln.Accept()
			if err != nil {
				return
			}
			var d net.Dialer
			out, err := d.DialContext(context.Background(), "tcp", target)
			if err != nil {
				_ = in.Close()
				continue
			}
			if tcp, ok := out.(*net.TCPConn); ok {
				_ = tcp.SetReadBuffer(32 << 10) // a frozen path holds little
			}
			f.mu.Lock()
			f.conns = append(f.conns, in, out)
			f.mu.Unlock()
			go f.copy(out, in)
			go f.copy(in, out)
		}
	}()
	t.Cleanup(func() {
		_ = ln.Close()
		f.mu.Lock()
		defer f.mu.Unlock()
		for _, c := range f.conns {
			_ = c.Close()
		}
	})
	return f
}

func (f *freezer) copy(dst, src net.Conn) {
	buf := make([]byte, 32<<10)
	for {
		n, err := src.Read(buf)
		select {
		case <-f.frozen:
			return // keep both open, forward nothing
		default:
		}
		if n > 0 {
			if _, werr := dst.Write(buf[:n]); werr != nil {
				return
			}
		}
		if err != nil {
			return
		}
	}
}

// R3: client pings end a quiet call whose path went dead, instead of waiting for the caller's context.
func TestClientPingsEndADeadPath(t *testing.T) {
	accepted := make(chan struct{})
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"},
		script: func(_ *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			_ = conn.Send(wire.Accepted{Call: "srv"})
			close(accepted)
			_, _, _ = conn.Recv() // quiet until serve drops the call
		}})
	f := newFreezer(t, strings.TrimPrefix(h.server.URL, "https://"))
	u, err := url.Parse("https://" + f.ln.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	c := newClient(u, &http.Client{Transport: clientTransport(h.pin, 200*time.Millisecond, 200*time.Millisecond)}, "secret-token",
		Build{}, t.TempDir())
	go func() { <-accepted; close(f.frozen) }()
	ctx, stop := context.WithTimeout(context.Background(), 8*time.Second)
	defer stop()
	start := time.Now()
	var sink strings.Builder
	_, err = c.Call(ctx, testCall("alice"), nil, Streams{Stdout: &sink}, nil, nil)
	if err == nil || errors.Is(err, context.DeadlineExceeded) || time.Since(start) > 4*time.Second {
		t.Fatalf("after %v: %v", time.Since(start).Round(time.Millisecond), err)
	}
}

// N2: a client whose connection goes dead (the path stops carrying bytes) is dropped by serve's connection write timeout,
// which frees the call and the core even though no single stream deadline has fired yet.
func TestServerWriteTimeoutDropsADeadClient(t *testing.T) {
	accepted := make(chan struct{})
	small := func(c net.Conn) { // small socket buffers: serve blocks on the dead path after a few frames
		if tc, ok := c.(*tls.Conn); ok {
			if tcp, ok := tc.NetConn().(*net.TCPConn); ok {
				_ = tcp.SetWriteBuffer(32 << 10)
			}
		}
	}
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, writeByte: 300 * time.Millisecond, conn: small,
		script: func(_ *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			_ = conn.Send(wire.Accepted{Call: "srv"})
			close(accepted)
			big := bytes.Repeat([]byte("x"), 64<<10)
			for range 4096 { // fill every buffer between serve and the frozen path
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
	// A window larger than the socket buffers: serve blocks on the dead TCP path, not on HTTP/2 flow control.
	tr.HTTP2.MaxReceiveBufferPerStream, tr.HTTP2.MaxReceiveBufferPerConnection = 1<<30, 1<<30
	c := newClient(u, &http.Client{Transport: tr}, "secret-token", Build{}, t.TempDir())
	ctx, stop := context.WithCancel(context.Background())
	defer stop()
	go func() { _, _ = c.Call(ctx, testCall("alice"), nil, Streams{Stdout: io.Discard}, nil, nil) }()
	<-accepted
	close(f.frozen)
	// The write timeout fires at 300 ms; closing the TLS connection then waits up to 5 s to send close_notify on the
	// dead path (crypto/tls). Without the timeout only the 30 s per-frame stall deadline would end the call.
	if !h.core.wait(12 * time.Second) {
		t.Fatal("serve kept a dead client's connection: the core call is still running")
	}
}

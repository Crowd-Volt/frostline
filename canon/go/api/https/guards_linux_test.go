package https

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"os"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"frostline/api/wire"
)

// headStatus sends one HEAD for d and returns the status, or 0 when the request failed.
func (h *harness) headStatus(t *testing.T, d Digest) int {
	t.Helper()
	ctx, stop := context.WithTimeout(context.Background(), 2*time.Second)
	defer stop()
	req, err := h.client.request(ctx, http.MethodHead, "/v2/blob/"+d.String(), http.NoBody)
	if err != nil {
		t.Fatal(err)
	}
	resp, err := h.client.http.Do(req)
	if err != nil {
		return 0
	}
	_ = resp.Body.Close()
	return resp.StatusCode
}

// waitStatus polls HEAD until it answers want, and reports whether it did within d.
func (h *harness) waitStatus(t *testing.T, digest Digest, want int, d time.Duration) bool {
	t.Helper()
	for deadline := time.Now().Add(d); time.Now().Before(deadline); time.Sleep(20 * time.Millisecond) {
		if h.headStatus(t, digest) == want {
			return true
		}
	}
	return false
}

var someDigest = Digest(sha256.Sum256([]byte("probe")))

// Blocker 1: a PUT whose body stalls is cut off by the body deadline, and its slot is freed.
func TestStalledUploadFreesItsSlot(t *testing.T) {
	entered, left := make(chan struct{}), make(chan struct{})
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, limits: Limits{PerToken: 1, Body: 300 * time.Millisecond},
		wrap: func(next http.Handler) http.Handler {
			return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Method == http.MethodPut {
					close(entered)
					defer close(left) // after the guard's deferred release of the slot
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
	if _, err := pw.Write(make([]byte, 10)); err != nil { // a few bytes, then nothing
		t.Fatal(err)
	}
	<-entered
	select {
	case <-left:
	case <-time.After(5 * time.Second):
		t.Fatal("a stalled upload body still holds its slot")
	}
	if got := h.headStatus(t, someDigest); got != http.StatusOK {
		t.Fatalf("the slot was not freed: HEAD answered %d", got)
	}
	_ = pw.Close()
	<-done
}

// Blocker 1: a client that stops reading its response frees the slot and the core connection.
func TestNonReadingClientFreesItsSlot(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, limits: Limits{PerToken: 1, Stall: 300 * time.Millisecond},
		script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			big := bytes.Repeat([]byte("x"), 64<<10)
			for range 4096 {
				if conn.Send(wire.Out{B64: big}) != nil {
					return // serve closed the core connection
				}
			}
			t.Error("serve kept reading the core for a client that stopped reading")
		}})
	// A small receive window makes serve block after a few frames rather than after the default megabytes.
	transport, ok := h.client.http.Transport.(*http.Transport)
	if !ok {
		t.Fatal("not an http.Transport")
	}
	transport.HTTP2 = &http.HTTP2Config{MaxReceiveBufferPerStream: 64 << 10, MaxReceiveBufferPerConnection: 1 << 20}
	first, err := wire.AppendFrame(nil, *testCall("alice"))
	if err != nil {
		t.Fatal(err)
	}
	req, err := h.client.request(context.Background(), http.MethodPost, "/v2/call", bytes.NewReader(first))
	if err != nil {
		t.Fatal(err)
	}
	resp, err := h.client.http.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = resp.Body.Close() }() // never read
	if !h.core.wait(10 * time.Second) {
		t.Fatal("the core connection outlived a client that stopped reading")
	}
	if !h.waitStatus(t, someDigest, http.StatusOK, 5*time.Second) {
		t.Fatal("a non-reading client still holds its slot")
	}
}

// Blocker 1: the total cap is taken before the token, so it bounds unauthenticated work and spans grants.
func TestTotalLimitBeforeTheToken(t *testing.T) {
	release := make(chan struct{})
	auth := &countingAuth{tokens: testTokens(Grant{Name: "x"})}
	h := newHarness(t, &harnessOpts{auth: auth, limits: Limits{Total: 1},
		script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			mustSend(t, conn, wire.Accepted{Call: "srv"})
			<-release
			mustSend(t, conn, wire.Exit{Code: 0})
		}})
	errs := make(chan error, 1)
	go func() {
		_, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil, nil)
		errs <- err
	}()
	for deadline := time.Now().Add(10 * time.Second); h.core.dialled() < 1 && time.Now().Before(deadline); {
		time.Sleep(10 * time.Millisecond)
	}
	for _, token := range []string{"other-token", "nobody"} {
		c, err := NewClient(h.server.URL, h.pin, token, Build{}, t.TempDir())
		if err != nil {
			t.Fatal(err)
		}
		c.retry = nil
		_, err = c.Upload(context.Background(), tempFile(t, []byte("x")))
		var remote *RemoteError
		if !errors.As(err, &remote) || remote.Kind != KindLimit {
			t.Errorf("token %s at the total cap: want limit, got %v", token, err)
		}
	}
	if n := auth.n.Load(); n != 1 {
		t.Errorf("the token store was asked %d times; requests over the total cap must not reach it", n)
	}
	close(release)
	if err := <-errs; err != nil {
		t.Fatal(err)
	}
}

// discardWriter runs a handler but loses its answer, as a dropped connection would after the store committed.
type discardWriter struct {
	http.ResponseWriter
	h http.Header
}

func (d *discardWriter) Header() http.Header         { return d.h }
func (d *discardWriter) WriteHeader(int)             {}
func (d *discardWriter) Write(b []byte) (int, error) { return len(b), nil }
func (d *discardWriter) Unwrap() http.ResponseWriter { return d.ResponseWriter }

// dropPut loses the answer to the nth PUT after the handler ran.
func dropPut(n int32) func(http.Handler) http.Handler {
	var puts atomic.Int32
	return func(next http.Handler) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.Method == http.MethodPut && puts.Add(1) == n {
				next.ServeHTTP(&discardWriter{ResponseWriter: w, h: http.Header{}}, r)
				panic(http.ErrAbortHandler) // resets the stream: the client sees a lost connection
			}
			next.ServeHTTP(w, r)
		})
	}
}

// Blocker 2: a PUT that committed but lost its answer is reconciled from the durable state, for interim and final PUTs.
func TestLostPutAckResumes(t *testing.T) {
	data := make([]byte, 2*MaxBlobRequest+12345) // three PUTs
	if _, err := rand.Read(data); err != nil {
		t.Fatal(err)
	}
	d := Digest(sha256.Sum256(data))
	for _, n := range []int32{1, 3} {
		t.Run(fmt.Sprintf("put%d", n), func(t *testing.T) {
			h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, wrap: dropPut(n)})
			got, err := h.client.Upload(context.Background(), tempFile(t, data))
			if err != nil || got != d {
				t.Fatalf("upload after a lost answer to PUT %d: %v", n, err)
			}
			if h.blobs.received != int64(len(data)) {
				t.Fatalf("the store received %d bytes, want each byte once (%d)", h.blobs.received, len(data))
			}
		})
	}
}

// Another upload of the same blob moved it on: the client's PUT is out of range, and it continues from the durable state.
func TestUploadContinuesAfterAnotherUploaderMovedTheBlob(t *testing.T) {
	data := make([]byte, MaxBlobRequest+100)
	if _, err := rand.Read(data); err != nil {
		t.Fatal(err)
	}
	d := Digest(sha256.Sum256(data))
	var blobs *memBlobs
	var puts atomic.Int32
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, wrap: func(next http.Handler) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.Method == http.MethodPut && puts.Add(1) == 1 { // the other uploader lands first
				if _, err := blobs.Write(r.Context(), d, int64(len(data)), 0, bytes.NewReader(data[:MaxBlobRequest])); err != nil {
					panic(err)
				}
			}
			next.ServeHTTP(w, r)
		})
	}})
	blobs = h.blobs
	if got, err := h.client.Upload(context.Background(), tempFile(t, data)); err != nil || got != d {
		t.Fatalf("upload after a concurrent uploader moved the blob: %v", err)
	}
}

// A store that answers a PUT without moving the blob on fails the upload instead of looping.
func TestUploadRefusesAPutThatDoesNotAdvance(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, wrap: func(next http.Handler) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.Method != http.MethodPut {
				next.ServeHTTP(w, r)
				return
			}
			blobHeaders(w, BlobState{Offset: 0, Size: 3})
			w.WriteHeader(http.StatusOK)
		})
	}})
	ctx, stop := context.WithTimeout(context.Background(), 5*time.Second)
	defer stop()
	if _, err := h.client.Upload(ctx, tempFile(t, []byte("abc"))); !errors.Is(err, ErrBlobRange) {
		t.Fatalf("want ErrBlobRange for a PUT that did not advance, got %v", err)
	}
}

func TestCheckProgress(t *testing.T) {
	var d Digest
	for _, tc := range []struct {
		want string
		st   BlobState
	}{
		{"ok", BlobState{}},
		{"ok", BlobState{Offset: 5, Size: 10}},
		{"ok", BlobState{Offset: 10, Size: 10, Committed: true}},
		{"range", BlobState{Offset: 5, Size: 20}},
		{"protocol", BlobState{Offset: 20, Size: 20, Committed: true}},
	} {
		err := checkProgress(tc.st, 10, d)
		var remote *RemoteError
		switch {
		case tc.want == "ok" && err != nil:
			t.Errorf("%+v: %v", tc.st, err)
		case tc.want == "range" && !errors.Is(err, ErrBlobRange):
			t.Errorf("%+v: want ErrBlobRange, got %v", tc.st, err)
		case tc.want == "protocol" && (!errors.As(err, &remote) || remote.Kind != KindProtocol):
			t.Errorf("%+v: want a protocol error, got %v", tc.st, err)
		}
	}
}

// Blocker 3: a stale client learns it must update even when the first refused request is a HEAD.
func TestStaleClientWithAFileGetsUpdateRequired(t *testing.T) {
	want := Digest(sha256.Sum256([]byte("kit build")))
	old := Build{Target: "darwin-arm64", Digest: sha256.Sum256([]byte("old build"))}
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, builds: map[Target]Digest{"darwin-arm64": want}, build: old})
	call := testCall("alice", wire.FDSpec{Name: "app", Kind: wire.FDInFile})
	_, err := h.client.Call(context.Background(), call, []*os.File{tempFile(t, []byte("bundle"))}, Streams{}, nil, nil)
	var update *UpdateRequired
	if !errors.As(err, &update) || update.Want != want || update.Target != "darwin-arm64" {
		t.Fatalf("want UpdateRequired from the upload HEAD, got %v", err)
	}
}

// Blocker 3: a wrong token on HEAD is an auth refusal, not an unexplained answer.
func TestWrongTokenOnHeadIsAuth(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, token: "wrong"})
	_, err := h.client.Upload(context.Background(), tempFile(t, []byte("x")))
	var remote *RemoteError
	if !errors.As(err, &remote) || remote.Kind != KindAuth || !errors.Is(err, ErrAuth) {
		t.Fatalf("want an auth refusal on HEAD, got %v", err)
	}
}

func TestRefusalHeadersAreValidated(t *testing.T) {
	want := Digest(sha256.Sum256([]byte("w")))
	answer := func(status int, h map[string]string) error {
		resp := &http.Response{StatusCode: status, Status: http.StatusText(status), Header: http.Header{}, Body: http.NoBody}
		for k, v := range h {
			resp.Header.Set(k, v)
		}
		return refused(resp)
	}
	unexpected := func(err error) bool {
		var remote *RemoteError
		return errors.As(err, &remote) && remote.Kind == KindUnavailable && strings.Contains(remote.Message, "unexpected")
	}
	if err := answer(401, nil); !unexpected(err) {
		t.Errorf("no kind header: %v", err)
	}
	if err := answer(403, map[string]string{HeaderError: "auth"}); !unexpected(err) {
		t.Errorf("a kind whose status differs: %v", err)
	}
	if err := answer(400, map[string]string{HeaderError: "bogus"}); !unexpected(err) {
		t.Errorf("an unknown kind: %v", err)
	}
	if err := answer(409, map[string]string{HeaderError: "client_update", HeaderUpdateWant: "nothex"}); !unexpected(err) {
		t.Errorf("a malformed wanted digest: %v", err)
	}
	if err := answer(409, map[string]string{HeaderError: "client_update", HeaderUpdateTarget: "plan9-mips"}); !unexpected(err) {
		t.Errorf("an unknown target: %v", err)
	}
	var update *UpdateRequired
	err := answer(409, map[string]string{HeaderError: "client_update", HeaderUpdateTarget: "linux-arm64", HeaderUpdateWant: want.String()})
	if !errors.As(err, &update) || update.Target != "linux-arm64" || update.Want != want {
		t.Errorf("a valid update refusal: %v", err)
	}
}

func TestBlobErrorsAreDistinct(t *testing.T) {
	//exhaustive:ignore // only the blob kinds have sentinels of their own
	sentinels := map[Kind]error{KindBlobMissing: ErrBlobMissing, KindBlobMismatch: ErrDigestMismatch, KindBlobRange: ErrBlobRange}
	for kind, own := range sentinels {
		err := &RemoteError{Kind: kind}
		for other, sentinel := range sentinels {
			if errors.Is(err, sentinel) != (other == kind) {
				t.Errorf("%s matches %v: %v", kind, sentinel, errors.Is(err, sentinel))
			}
		}
		if !errors.Is(err, own) {
			t.Errorf("%s does not match its sentinel", kind)
		}
	}
}

func TestBlobStateValidation(t *testing.T) {
	for _, tc := range []struct {
		state, offset, size string
		ok                  bool
	}{
		{"absent", "0", "0", true},
		{"partial", "5", "10", true},
		{"partial", "0", "10", true},
		{"committed", "10", "10", true},
		{"committed", "0", "0", true},
		{"bogus", "0", "10", false},
		{"", "0", "10", false},
		{"absent", "1", "10", false},
		{"partial", "11", "10", false},
		{"partial", "10", "10", false},
		{"committed", "5", "10", false},
		{"partial", "-1", "10", false},
		{"partial", "x", "10", false},
	} {
		h := http.Header{}
		h.Set(HeaderBlob, tc.state)
		h.Set(HeaderOffset, tc.offset)
		h.Set(HeaderSize, tc.size)
		if _, ok := parseBlobState(h); ok != tc.ok {
			t.Errorf("state %q offset %s size %s: ok %v", tc.state, tc.offset, tc.size, ok)
		}
	}
}

// mutate is a policy that edits the call it admits.
type mutate func(*wire.Call)

func (m mutate) Admit(_ context.Context, _ Grant, call *wire.Call) error {
	m(call)
	return nil
}

// A policy cannot undo the transport's origin, device or descriptor checks.
func TestPolicyCannotUndoTransportChecks(t *testing.T) {
	for name, policy := range map[string]mutate{
		"origin": func(c *wire.Call) { c.Origin = wire.OriginCLI },
		"device": func(c *wire.Call) { c.Device = "bob" },
		"fds":    func(c *wire.Call) { c.FDs[0], c.FDs[1] = c.FDs[1], c.FDs[0] },
	} {
		t.Run(name, func(t *testing.T) {
			h := newHarness(t, &harnessOpts{grant: Grant{Name: "x", Devices: []wire.DeviceID{"alice-2"}}, policy: policy})
			call := testCall("", wire.FDSpec{Name: "a", Kind: wire.FDInFile}, wire.FDSpec{Name: "b", Kind: wire.FDInFile})
			files := []*os.File{tempFile(t, []byte("a")), tempFile(t, []byte("b"))}
			_, err := h.client.Call(context.Background(), call, files, Streams{}, nil, nil)
			var remote *RemoteError
			if !errors.As(err, &remote) || remote.Kind != KindUnavailable || h.core.dialled() != 0 {
				t.Fatalf("a policy that changed the %s: got %v (dials %d)", name, err, h.core.dialled())
			}
		})
	}
}

// grabGrant is a policy that scribbles on the grant's device list.
type grabGrant struct{}

func (grabGrant) Admit(_ context.Context, g Grant, _ *wire.Call) error {
	if len(g.Devices) > 0 {
		g.Devices[0] = "evil"
	}
	return nil
}

// The policy's grant is a copy: the authenticator's device list survives it.
func TestPolicyGetsItsOwnGrant(t *testing.T) {
	devices := make(chan wire.DeviceID, 2)
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x", Devices: []wire.DeviceID{"alice-2"}}, policy: grabGrant{},
		script: func(t *testing.T, conn *wire.Conn, call *wire.Call, _ []*os.File) {
			devices <- call.Device
			mustSend(t, conn, wire.Exit{Code: 0})
		}})
	for range 2 {
		if _, err := h.client.Call(context.Background(), testCall(""), nil, Streams{}, nil, nil); err != nil {
			t.Fatal(err)
		}
	}
	if a, b := <-devices, <-devices; a != "alice-2" || b != "alice-2" {
		t.Fatalf("devices %q then %q: a policy changed the token's scope", a, b)
	}
}

func TestBuildsAreRequiredAndSnapshotted(t *testing.T) {
	base := Config{Auth: fakeAuth{}, Policy: allowAll{}, Blobs: newMemBlobs(t), Core: &fakeCore{t: t},
		Log: slog.New(slog.DiscardHandler)}
	if _, err := NewServer(nil); !errors.Is(err, ErrConfig) {
		t.Errorf("nil config: %v", err)
	}
	for name, builds := range map[string]map[Target]Digest{
		"nil": nil, "empty": {}, "bad target": {"plan9-mips": {1}}, "zero digest": {"linux-arm64": {}},
	} {
		cfg := base
		cfg.Builds = builds
		if _, err := NewServer(&cfg); !errors.Is(err, ErrConfig) {
			t.Errorf("%s builds: %v", name, err)
		}
	}
	// The server keeps its own copy: changing the caller's map later changes nothing.
	want := Digest(sha256.Sum256([]byte("kit build")))
	builds := map[Target]Digest{"darwin-arm64": want}
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, builds: builds, build: Build{Target: "darwin-arm64", Digest: want},
		script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			mustSend(t, conn, wire.Exit{Code: 0})
		}})
	builds["darwin-arm64"] = Digest(sha256.Sum256([]byte("other")))
	if _, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil, nil); err != nil {
		t.Fatalf("the server read the caller's map after NewServer: %v", err)
	}
}

// A stale client is refused before the body is read or the core dialled.
func TestStaleClientRefusedBeforeBodyAndToken(t *testing.T) {
	want := Digest(sha256.Sum256([]byte("kit build")))
	auth := &countingAuth{tokens: testTokens(Grant{Name: "x"})}
	h := newHarness(t, &harnessOpts{auth: auth, builds: map[Target]Digest{"darwin-arm64": want},
		build: Build{Target: "darwin-arm64", Digest: sha256.Sum256([]byte("old"))}})
	pr, pw := io.Pipe()
	defer func() { _ = pw.Close() }()
	ctx, stop := context.WithTimeout(context.Background(), 5*time.Second)
	defer stop()
	req, err := h.client.request(ctx, http.MethodPost, "/v2/call", pr) // the body never arrives
	if err != nil {
		t.Fatal(err)
	}
	resp, err := h.client.http.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = resp.Body.Close() }()
	var update *UpdateRequired
	if err := refused(resp); !errors.As(err, &update) {
		t.Fatalf("want UpdateRequired, got %v", err)
	}
	// The token is checked (only an authenticated stale client learns the pinned digest); the body and core are not reached.
	if h.core.dialled() != 0 {
		t.Fatalf("a stale client reached the core (%d)", h.core.dialled())
	}
}

func TestHTTP1Refused(t *testing.T) {
	auth := &countingAuth{tokens: testTokens(Grant{Name: "x"})}
	h := newHarness(t, &harnessOpts{auth: auth})
	tlsConfig := ClientTLS(h.pin)
	tlsConfig.NextProtos = nil
	protocols := new(http.Protocols)
	protocols.SetHTTP1(true)
	hc := &http.Client{Transport: &http.Transport{TLSClientConfig: tlsConfig, Protocols: protocols}}
	defer hc.CloseIdleConnections()
	req, err := h.client.request(context.Background(), http.MethodHead, "/v2/blob/"+someDigest.String(), http.NoBody)
	if err != nil {
		t.Fatal(err)
	}
	resp, err := hc.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	_ = resp.Body.Close()
	if resp.ProtoMajor != 1 || resp.StatusCode != http.StatusBadRequest || resp.Header.Get(HeaderError) != string(KindProtocol) {
		t.Fatalf("HTTP/%d answer %d %q", resp.ProtoMajor, resp.StatusCode, resp.Header.Get(HeaderError))
	}
	if auth.n.Load() != 0 {
		t.Fatal("an HTTP/1 request reached the token store")
	}
}

// A PUT whose body length is not its range, or whose range is over the request cap, never reaches the store. The bodies
// are sent in full, so only the header checks can refuse them.
func TestPutLengthAndCapRefused(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}})
	for name, tc := range map[string]struct {
		rng  string
		body []byte
	}{
		"length mismatch": {"bytes 0-9/10", []byte("abcde")},
		"over the cap":    {fmt.Sprintf("bytes 0-%d/%d", MaxBlobRequest, MaxBlobRequest+1), make([]byte, MaxBlobRequest+1)},
	} {
		req, err := h.client.request(context.Background(), http.MethodPut, "/v2/blob/"+someDigest.String(), bytes.NewReader(tc.body))
		if err != nil {
			t.Fatal(err)
		}
		req.Header.Set("Content-Range", tc.rng)
		resp, err := h.client.http.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		_ = resp.Body.Close()
		if resp.StatusCode != http.StatusBadRequest || resp.Header.Get(HeaderError) != string(KindProtocol) {
			t.Errorf("%s: answer %d %q", name, resp.StatusCode, resp.Header.Get(HeaderError))
		}
	}
	if st, _ := h.blobs.Stat(context.Background(), someDigest); st != (BlobState{}) || h.blobs.received != 0 {
		t.Fatalf("a refused PUT reached the store: %+v, %d bytes", st, h.blobs.received)
	}
}

// Bytes that do not hash to the digest are blob_mismatch, distinct from an offset conflict.
func TestDigestMismatchIsItsOwnKind(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}})
	req, err := h.client.request(context.Background(), http.MethodPut, "/v2/blob/"+someDigest.String(), strings.NewReader("abc"))
	if err != nil {
		t.Fatal(err)
	}
	req.Header.Set("Content-Range", "bytes 0-2/3")
	_, err = h.client.blobAnswer(req)
	var remote *RemoteError
	if !errors.As(err, &remote) || remote.Kind != KindBlobMismatch || !errors.Is(err, ErrDigestMismatch) || errors.Is(err, ErrBlobRange) {
		t.Fatalf("want blob_mismatch, got %v", err)
	}
}

// Two descriptors named in the reverse order, with the same count, are refused.
func TestReversedSlotHeaderRefused(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}})
	a, err := h.client.Upload(context.Background(), tempFile(t, []byte("a")))
	if err != nil {
		t.Fatal(err)
	}
	b, err := h.client.Upload(context.Background(), tempFile(t, []byte("b")))
	if err != nil {
		t.Fatal(err)
	}
	call := testCall("alice", wire.FDSpec{Name: "a", Kind: wire.FDInFile}, wire.FDSpec{Name: "b", Kind: wire.FDInFile})
	first, err := wire.AppendFrame(nil, *call)
	if err != nil {
		t.Fatal(err)
	}
	req, err := h.client.request(context.Background(), http.MethodPost, "/v2/call", bytes.NewReader(first))
	if err != nil {
		t.Fatal(err)
	}
	req.Header.Set(HeaderSlots, formatSlots([]Slot{{Name: "b", Blob: b}, {Name: "a", Blob: a}}))
	resp, err := h.client.http.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = resp.Body.Close() }()
	var remote *RemoteError
	if err := refused(resp); !errors.As(err, &remote) || remote.Kind != KindProtocol || h.core.dialled() != 0 {
		t.Fatalf("want a protocol refusal before the core, got %v", err)
	}
}

// stuckDialer hands out a core connection whose send buffer is already full and whose peer never reads.
type stuckDialer struct {
	conn *wire.Conn
	peer *wire.Conn
}

func newStuckDialer(t *testing.T) *stuckDialer {
	t.Helper()
	client, server := socketPair(t)
	u := client.Unix()
	if err := u.SetWriteDeadline(time.Now().Add(200 * time.Millisecond)); err != nil {
		t.Fatal(err)
	}
	junk := make([]byte, 64<<10)
	for {
		if _, err := u.Write(junk); err != nil {
			break
		}
	}
	if err := u.SetWriteDeadline(time.Time{}); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = server.Close(); _ = client.Close() })
	return &stuckDialer{conn: client, peer: server}
}

func (d *stuckDialer) Dial(context.Context) (*wire.Conn, error) { return d.conn, nil }

func (d *stuckDialer) closed() bool {
	return errors.Is(d.conn.Unix().SetReadDeadline(time.Time{}), net.ErrClosed)
}

// The initial send to the core is bounded by the stall limit.
func TestInitialSendIsBounded(t *testing.T) {
	stuck := newStuckDialer(t)
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, dialer: stuck, limits: Limits{Stall: 300 * time.Millisecond}})
	ctx, stop := context.WithTimeout(context.Background(), 5*time.Second)
	defer stop()
	_, err := h.client.Call(ctx, testCall("alice"), nil, Streams{}, nil, nil)
	var remote *RemoteError
	if !errors.As(err, &remote) || remote.Kind != KindUnavailable {
		t.Fatalf("a core that takes no frame: want unavailable within the stall limit, got %v", err)
	}
}

// A stream reset while the call frame is still being sent closes the core connection at once.
func TestResetDuringInitialSendClosesTheCore(t *testing.T) {
	stuck := newStuckDialer(t)
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, dialer: stuck, limits: Limits{Stall: 10 * time.Second}})
	ctx, stop := context.WithTimeout(context.Background(), 300*time.Millisecond)
	defer stop()
	if _, err := h.client.Call(ctx, testCall("alice"), nil, Streams{}, nil, nil); err == nil {
		t.Fatal("a call into a stuck core succeeded")
	}
	for deadline := time.Now().Add(3 * time.Second); !stuck.closed(); time.Sleep(20 * time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatal("a reset stream left the core connection open during the initial send")
		}
	}
}

// pipe returns an os.Pipe closed after the harness made later in the test has waited for its fake core.
func pipe(t *testing.T) (*os.File, *os.File) {
	t.Helper()
	pr, pw, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = pw.Close(); _ = pr.Close() })
	return pr, pw
}

func artifactScript(name string, size int64, src *os.File) func(*testing.T, *wire.Conn, *wire.Call, []*os.File) {
	return func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
		mustSend(t, conn, wire.Artifact{Name: wire.SlotName(name), Kind: wire.ArtifactFile, Size: size, Mode: 0o644}, src)
		_ = conn.Send(wire.Exit{Code: 0}) // serve may already have dropped the call
		_, _, _ = conn.Recv()             // until serve closes the connection
	}
}

func sinkCalled(called *atomic.Bool) ArtifactSink {
	return func(context.Context, wire.Artifact, *os.File) error {
		called.Store(true)
		return nil
	}
}

// An artifact pipe that produces nothing ends the stream within the stall limit.
func TestStalledArtifactPipeEndsTheStream(t *testing.T) {
	pr, _ := pipe(t) // the writer stays open and silent
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, limits: Limits{Stall: 300 * time.Millisecond},
		script: artifactScript("rec", 5, pr)})
	ctx, stop := context.WithTimeout(context.Background(), 5*time.Second)
	defer stop()
	var called atomic.Bool
	_, err := h.client.Call(ctx, testCall("alice"), nil, Streams{}, nil, sinkCalled(&called))
	if err == nil || errors.Is(err, context.DeadlineExceeded) || called.Load() {
		t.Fatalf("a stalled artifact pipe: want the stream ended by serve, got %v (sink %v)", err, called.Load())
	}
}

// A reset stream stops a relay blocked reading an artifact pipe.
func TestResetDuringArtifactReadStopsTheRelay(t *testing.T) {
	pr, _ := pipe(t)
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, limits: Limits{PerToken: 1, Stall: 10 * time.Second},
		script: artifactScript("rec", 5, pr)})
	ctx, stop := context.WithTimeout(context.Background(), 300*time.Millisecond)
	defer stop()
	var called atomic.Bool
	start := time.Now()
	if _, err := h.client.Call(ctx, testCall("alice"), nil, Streams{}, nil, sinkCalled(&called)); err == nil {
		t.Fatal("the call succeeded")
	}
	if time.Since(start) > 3*time.Second {
		t.Fatal("the client did not reset the stream when its context ended")
	}
	// The core ends either way (serve closes its connection on reset); the relay's slot is what a stuck pipe read keeps.
	if !h.waitStatus(t, someDigest, http.StatusOK, 3*time.Second) {
		t.Fatal("the relay stayed blocked on the artifact pipe after the stream was reset")
	}
}

// An artifact source of exactly the announced size that then fails, instead of ending, fails the call.
func TestArtifactProbeErrorFails(t *testing.T) {
	pr, pw := pipe(t)
	if _, err := pw.WriteString("12345"); err != nil {
		t.Fatal(err)
	}
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, limits: Limits{Stall: 300 * time.Millisecond},
		script: artifactScript("rec", 5, pr)})
	var called atomic.Bool
	if _, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil, sinkCalled(&called)); err == nil || called.Load() {
		t.Fatalf("an artifact that never reached end of file was published: %v", err)
	}
}

// Serve refuses a descriptor longer than announced, and the client never publishes its prefix.
func TestOverlongArtifactNeverReachesTheSink(t *testing.T) {
	long := tempFile(t, []byte("0123456789"))
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, script: artifactScript("shot", 5, long)})
	var called atomic.Bool
	if _, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil, sinkCalled(&called)); err == nil || called.Load() {
		t.Fatalf("an overlong artifact: err %v, sink %v", err, called.Load())
	}
}

// Serve does not stream an artifact over the inline limit.
func TestServerRefusesAnArtifactOverTheInlineLimit(t *testing.T) {
	big := tempFile(t, make([]byte, MaxInlineArtifact+1))
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, script: artifactScript("rec", MaxInlineArtifact+1, big)})
	h.client.inline, h.client.perCall = MaxBlob, MaxBlob // only serve's limit is under test
	var called atomic.Bool
	var stderr strings.Builder
	if _, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{Stderr: &stderr}, nil, sinkCalled(&called)); err == nil || called.Load() {
		t.Fatalf("an artifact over the inline limit was streamed: err %v, sink %v", err, called.Load())
	}
	if !strings.Contains(stderr.String(), "4 MiB inline limit") {
		t.Fatalf("the caller was not told why: %q", stderr.String())
	}
}

// rawCall answers /v2/call with exactly these frames, to drive the client with streams serve would never send.
func rawCall(t *testing.T, fs ...wire.Frame) func(http.Handler) http.Handler {
	t.Helper()
	var body []byte
	for _, f := range fs {
		var err error
		if body, err = wire.AppendFrame(body, f); err != nil {
			t.Fatal(err)
		}
	}
	return func(next http.Handler) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.URL.Path != "/v2/call" {
				next.ServeHTTP(w, r)
				return
			}
			w.Header().Set("Content-Type", frames)
			w.WriteHeader(http.StatusOK)
			_, _ = w.Write(body)
		})
	}
}

func TestClientRefusesMalformedArtifactStreams(t *testing.T) {
	art := func(size int64) wire.Artifact {
		return wire.Artifact{Name: "shot", Kind: wire.ArtifactFile, Size: size, Mode: 0o644}
	}
	chunk := func(s string) wire.Chunk { return wire.Chunk{B64: []byte(s)} }
	for name, tc := range map[string]struct {
		want   error
		frames []wire.Frame
		noSink bool
		inline int64
	}{
		"extra chunk":      {frames: []wire.Frame{art(3), chunk("abc"), chunk("d"), wire.Exit{}}, want: wire.ErrProtocol},
		"empty chunk":      {frames: []wire.Frame{art(3), chunk(""), chunk("abc"), wire.Exit{}}, want: wire.ErrProtocol},
		"after exit":       {frames: []wire.Frame{wire.Exit{}, wire.Out{B64: []byte("x")}}, want: wire.ErrProtocol},
		"unsolicited":      {frames: []wire.Frame{art(3), chunk("abc"), wire.Exit{}}, want: wire.ErrProtocol, noSink: true},
		"over inline":      {frames: []wire.Frame{art(3), chunk("abc"), wire.Exit{}}, want: ErrArtifact, inline: 2},
		"over call budget": {frames: []wire.Frame{art(3), chunk("abc"), art(3), chunk("abc"), wire.Exit{}}, want: ErrArtifact},
	} {
		t.Run(name, func(t *testing.T) {
			h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, wrap: rawCall(t, tc.frames...)})
			h.client.perCall = 4
			if tc.inline != 0 {
				h.client.inline = tc.inline
			}
			if tc.noSink || tc.inline != 0 {
				h.client.tempDir = "/nonexistent/frostline" // spooling first would fail with a different error
			}
			var sink ArtifactSink
			published := 0
			if !tc.noSink {
				sink = func(context.Context, wire.Artifact, *os.File) error { published++; return nil }
			}
			_, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{Stdout: io.Discard}, nil, sink)
			if !errors.Is(err, tc.want) {
				t.Fatalf("want %v, got %v", tc.want, err)
			}
			if name != "over call budget" && published != 0 {
				t.Fatalf("a malformed artifact reached the sink")
			}
		})
	}
}

// failingReader returns a prefix together with a read error, once the core holds the call.
type failingReader struct {
	ready <-chan struct{}
	done  bool
}

func (r *failingReader) Read(p []byte) (int, error) {
	<-r.ready
	if r.done {
		return 0, errors.New("disk failed")
	}
	r.done = true
	return copy(p, "abc"), errors.New("disk failed")
}

// A stdin read error cancels the call; it never becomes a clean end of input.
func TestStdinErrorCancelsTheCall(t *testing.T) {
	ready := make(chan struct{})
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"},
		script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			close(ready)
			for {
				frame, _, err := conn.Recv()
				if err != nil {
					return // the stream was reset: correct
				}
				if _, eof := frame.(wire.StdinEOF); eof {
					mustSend(t, conn, wire.Exit{Code: 0})
					return
				}
			}
		}})
	_, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{Stdin: &failingReader{ready: ready}}, nil, nil)
	if !errors.Is(err, errStdin) || !strings.Contains(err.Error(), "disk failed") {
		t.Fatalf("want the local stdin error, got %v", err)
	}
}

// A stdin source blocked in Read is released when the call ends, so the next reader gets the next input.
func TestBlockedStdinIsReleased(t *testing.T) {
	pr, pw := pipe(t)
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"},
		script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			mustSend(t, conn, wire.Exit{Code: 0})
		}})
	if _, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{Stdin: pr}, nil, nil); err != nil {
		t.Fatal(err)
	}
	if _, err := pw.WriteString("next"); err != nil {
		t.Fatal(err)
	}
	if err := pr.SetReadDeadline(time.Now().Add(2 * time.Second)); err != nil {
		t.Fatal(err)
	}
	buf := make([]byte, 16)
	n, err := pr.Read(buf)
	if err != nil || string(buf[:n]) != "next" {
		t.Fatalf("the next reader got %q, %v: the finished call's stdin reader took it", buf[:n], err)
	}
}

func TestEventsReachTheHook(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"},
		script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			mustSend(t, conn, wire.Event{Kind: "progress", Data: []byte(`{"n":1}`)})
			mustSend(t, conn, wire.Exit{Code: 0})
		}})
	var got []wire.Event
	_, err := h.client.Call(context.Background(), testCall("alice"), nil,
		Streams{Events: func(e wire.Event) { got = append(got, e) }}, nil, nil)
	if err != nil || len(got) != 1 || got[0].Kind != "progress" || string(got[0].Data) != `{"n":1}` {
		t.Fatalf("events %+v, err %v", got, err)
	}
}

package https

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"slices"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"frostline/api/wire"
)

func outBytes(t *testing.T, n int) []byte {
	t.Helper()
	b := make([]byte, n)
	if _, err := rand.Read(b); err != nil {
		t.Fatal(err)
	}
	return b
}

// parkOn stores data as a committed blob of the harness's store and returns its digest.
func (h *harness) parkOn(data []byte) Digest {
	d := Digest(sha256.Sum256(data))
	h.blobs.mu.Lock()
	h.blobs.blobs[d] = &memBlob{data: data, size: int64(len(data)), committed: true}
	h.blobs.mu.Unlock()
	return d
}

// parkedScript answers a call the way the core does for a remote call's large output: an artifact frame that names the
// parked blob, no descriptor, no chunks, then the exit.
func parkedScript(frames ...wire.Artifact) func(*testing.T, *wire.Conn, *wire.Call, []*os.File) {
	return func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
		for _, a := range frames {
			mustSend(t, conn, a)
		}
		_ = conn.Send(wire.Exit{Code: 0})
		_, _, _ = conn.Recv()
	}
}

func parkedFrame(name string, d Digest, size int64) wire.Artifact {
	return wire.Artifact{Name: wire.SlotName(name), Kind: wire.ArtifactFile, Out: d.String(), Size: size, Mode: 0o644}
}

// outRequests counts the GET /v2/out requests that reach serve, and records their Range headers.
type outRequests struct {
	ranges []string
	mu     sync.Mutex
}

func (o *outRequests) wrap(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasPrefix(r.URL.Path, "/v2/out/") {
			o.mu.Lock()
			o.ranges = append(o.ranges, r.Header.Get("Range"))
			o.mu.Unlock()
		}
		next.ServeHTTP(w, r)
	})
}

func (o *outRequests) count() int {
	o.mu.Lock()
	defer o.mu.Unlock()
	return len(o.ranges)
}

// A parked output is fetched only once the call's stream has ended: its stream slot is free, so a sink that makes a request
// of its own cannot deadlock the Client's slots.
func TestParkedOutputIsFetchedAfterTheCall(t *testing.T) {
	data := outBytes(t, 5<<20)
	var h *harness
	h = newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, script: func(t *testing.T, conn *wire.Conn, c *wire.Call, fds []*os.File) {
		parkedScript(parkedFrame("rec", h.parkOn(data), int64(len(data))))(t, conn, c, fds)
	}})
	h.client.streams = make(chan struct{}, 1) // one slot: a fetch inside the call could never get one
	var got []byte
	var exitSeen atomic.Bool
	sink := func(ctx context.Context, a wire.Artifact, f *os.File) error {
		if a.Out != "" || a.Name != "rec" || a.Size != int64(len(data)) {
			t.Errorf("sink artifact: %+v", a)
		}
		cctx, stop := context.WithTimeout(ctx, 5*time.Second)
		defer stop()
		if err := h.client.Check(cctx); err != nil { // needs the slot the call held
			t.Errorf("the call's slot was still held in the sink: %v", err)
		}
		var err error
		got, err = io.ReadAll(f)
		exitSeen.Store(true)
		return err
	}
	exit, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil, sink)
	if err != nil || exit.Code != 0 || !exitSeen.Load() {
		t.Fatalf("call: %+v %v sink %v", exit, err, exitSeen.Load())
	}
	if !bytes.Equal(got, data) {
		t.Fatalf("fetched %d bytes, want %d", len(got), len(data))
	}
}

// An interrupted body resumes with a Range from the bytes already written, and the result is whole and verified.
func TestParkedFetchResumesFromTheWrittenBytes(t *testing.T) {
	data := outBytes(t, 6<<20)
	var cuts atomic.Int32
	var reqs outRequests
	var h *harness
	h = newHarness(t, &harnessOpts{grant: Grant{Name: "x"},
		script: func(t *testing.T, conn *wire.Conn, c *wire.Call, fds []*os.File) {
			parkedScript(parkedFrame("rec", h.parkOn(data), int64(len(data))))(t, conn, c, fds)
		},
		wrap: func(next http.Handler) http.Handler {
			return reqs.wrap(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if !strings.HasPrefix(r.URL.Path, "/v2/out/") || cuts.Add(1) > 2 {
					next.ServeHTTP(w, r)
					return
				}
				rec := httptest.NewRecorder() // the first two answers end after 1 MiB, short of their Content-Length
				next.ServeHTTP(rec, r)
				for k, v := range rec.Header() {
					w.Header()[k] = v
				}
				w.WriteHeader(rec.Code)
				_, _ = w.Write(rec.Body.Bytes()[:1<<20])
			}))
		}})
	var got []byte
	_, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil,
		func(_ context.Context, _ wire.Artifact, f *os.File) error {
			var rerr error
			got, rerr = io.ReadAll(f)
			return rerr
		})
	if err != nil || !bytes.Equal(got, data) {
		t.Fatalf("resumed fetch: %d bytes, %v", len(got), err)
	}
	want := []string{"bytes=0-", "bytes=1048576-", "bytes=2097152-"}
	reqs.mu.Lock()
	defer reqs.mu.Unlock()
	if !slices.Equal(reqs.ranges, want) {
		t.Fatalf("ranges asked: %v, want %v", reqs.ranges, want)
	}
}

// A body that stops arriving ends the attempt after the idle limit and the next one resumes where it stopped.
func TestParkedFetchResumesAfterASilentBody(t *testing.T) {
	data := outBytes(t, 5<<20)
	var stalled atomic.Bool
	var h *harness
	h = newHarness(t, &harnessOpts{grant: Grant{Name: "x"},
		script: func(t *testing.T, conn *wire.Conn, c *wire.Call, fds []*os.File) {
			parkedScript(parkedFrame("rec", h.parkOn(data), int64(len(data))))(t, conn, c, fds)
		},
		wrap: func(next http.Handler) http.Handler {
			return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if !strings.HasPrefix(r.URL.Path, "/v2/out/") || stalled.Swap(true) {
					next.ServeHTTP(w, r)
					return
				}
				rec := httptest.NewRecorder()
				next.ServeHTTP(rec, r)
				for k, v := range rec.Header() {
					w.Header()[k] = v
				}
				w.WriteHeader(rec.Code)
				_, _ = w.Write(rec.Body.Bytes()[:512<<10])
				_ = http.NewResponseController(w).Flush()
				<-r.Context().Done() // silence until the client gives up
			})
		}})
	h.client.outIdle = 300 * time.Millisecond
	var got []byte
	_, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil,
		func(_ context.Context, _ wire.Artifact, f *os.File) error {
			var rerr error
			got, rerr = io.ReadAll(f)
			return rerr
		})
	if err != nil || !bytes.Equal(got, data) {
		t.Fatalf("fetch after a silent body: %d bytes, %v", len(got), err)
	}
}

// Bytes that do not hash to the announced digest never reach the sink, and the fetch is not retried.
func TestParkedFetchRefusesAWrongDigest(t *testing.T) {
	data := outBytes(t, 5<<20)
	var reqs outRequests
	var h *harness
	h = newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, wrap: reqs.wrap,
		script: func(t *testing.T, conn *wire.Conn, c *wire.Call, fds []*os.File) {
			d := Digest(sha256.Sum256(data))
			h.blobs.mu.Lock() // the box holds other bytes of the same length under the announced name
			h.blobs.blobs[d] = &memBlob{data: outBytes(t, len(data)), size: int64(len(data)), committed: true}
			h.blobs.mu.Unlock()
			parkedScript(parkedFrame("rec", d, int64(len(data))))(t, conn, c, fds)
		}})
	var called atomic.Bool
	_, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil, sinkCalled(&called))
	if !errors.Is(err, ErrOutMismatch) || called.Load() || reqs.count() != 1 {
		t.Fatalf("a wrong digest: err %v, sink %v, %d requests", err, called.Load(), reqs.count())
	}
}

// An output the box no longer holds is a typed refusal, asked for once.
func TestParkedFetchOfAMissingBlobIsTyped(t *testing.T) {
	var reqs outRequests
	d := Digest(sha256.Sum256([]byte("gone")))
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, wrap: reqs.wrap, script: parkedScript(parkedFrame("rec", d, 5<<20))})
	var called atomic.Bool
	_, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil, sinkCalled(&called))
	var remote *RemoteError
	if !errors.As(err, &remote) || remote.Kind != KindBlobMissing || called.Load() || reqs.count() != 1 {
		t.Fatalf("a missing output: err %v, sink %v, %d requests", err, called.Load(), reqs.count())
	}
}

// A box cannot make the client plan an unbounded or malformed download: the announcement is checked before any fetch.
func TestClientRefusesHostileParkedAnnouncements(t *testing.T) {
	d := Digest(sha256.Sum256([]byte("x")))
	many := make([]wire.Frame, 0, maxParkedPerCall+2)
	for i := 0; i <= maxParkedPerCall; i++ {
		many = append(many, parkedFrame("o"+strconv.Itoa(i), d, 5<<20))
	}
	many = append(many, wire.Exit{})
	for name, fs := range map[string][]wire.Frame{
		"too many":      many,
		"total too big": {parkedFrame("a", d, 3<<30), parkedFrame("b", d, 3<<30), wire.Exit{}},
		"over the cap":  {parkedFrame("a", d, MaxBlob+1), wire.Exit{}},
	} {
		t.Run(name, func(t *testing.T) {
			var reqs outRequests
			h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, wrap: func(next http.Handler) http.Handler {
				return reqs.wrap(rawCall(t, fs...)(next))
			}})
			var called atomic.Bool
			if _, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil, sinkCalled(&called)); err == nil ||
				called.Load() || reqs.count() != 0 {
				t.Fatalf("a hostile announcement: err %v, sink %v, %d requests", err, called.Load(), reqs.count())
			}
		})
	}
}

// A parked artifact nobody asked for is a protocol error, like an inline one.
func TestParkedArtifactWithoutASinkIsRefused(t *testing.T) {
	d := Digest(sha256.Sum256([]byte("x")))
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, script: parkedScript(parkedFrame("rec", d, 5<<20))})
	if _, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil, nil); !errors.Is(err, wire.ErrProtocol) {
		t.Fatalf("an unsolicited parked artifact: %v", err)
	}
}

// Serve answers one range of a blob in its own store: the first byte onward, a closed range clamped to the size, and refuses
// every other form.
func TestOutRangeSemantics(t *testing.T) {
	data := outBytes(t, 1<<20)
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, script: parkedScript()})
	d := h.parkOn(data)
	_ = h.srv.announce(Grant{Name: "x"}, d) // as a call of this token would have
	size := int64(len(data))
	type answer struct {
		header http.Header
		status int
		length int64
	}
	get := func(method, rng, token string) (answer, []byte) {
		t.Helper()
		req, err := h.client.request(t.Context(), method, "/v2/out/"+d.String(), http.NoBody)
		if err != nil {
			t.Fatal(err)
		}
		if token != "" {
			req.Header.Set("Authorization", "Bearer "+token)
		}
		if rng != "" {
			req.Header.Set("Range", rng)
		}
		resp, err := h.client.do(req)
		if err != nil {
			t.Fatal(err)
		}
		defer func() { _ = resp.Body.Close() }()
		body, _ := io.ReadAll(resp.Body)
		return answer{header: resp.Header, status: resp.StatusCode, length: resp.ContentLength}, body
	}
	for name, tc := range map[string]struct {
		rng, cr string
		from, n int64
		status  int
	}{
		"whole":        {"", "", 0, size, 200},
		"open ended":   {"bytes=0-", "bytes 0-1048575/1048576", 0, size, 206},
		"middle":       {"bytes=10-19", "bytes 10-19/1048576", 10, 10, 206},
		"clamped":      {"bytes=1048570-9999999", "bytes 1048570-1048575/1048576", size - 6, 6, 206},
		"last byte":    {"bytes=1048575-", "bytes 1048575-1048575/1048576", size - 1, 1, 206},
		"past the end": {"bytes=1048576-", "bytes */1048576", 0, 0, 416},
		"several":      {"bytes=0-1,3-4", "", 0, 0, 400},
		"suffix":       {"bytes=-5", "", 0, 0, 400},
		"other unit":   {"items=0-1", "", 0, 0, 400},
		"reversed":     {"bytes=5-2", "", 0, 0, 400},
		"signed":       {"bytes=+5-9", "", 0, 0, 400},
		"padded":       {"bytes=05-9", "", 0, 0, 400},
	} {
		t.Run(name, func(t *testing.T) {
			resp, body := get(http.MethodGet, tc.rng, "")
			if resp.status != tc.status || resp.header.Get("Content-Range") != tc.cr {
				t.Fatalf("status %d content-range %q", resp.status, resp.header.Get("Content-Range"))
			}
			if tc.n > 0 && !bytes.Equal(body, data[tc.from:tc.from+tc.n]) {
				t.Fatalf("body %d bytes differs", len(body))
			}
		})
	}
	if resp, _ := get(http.MethodGet, "bytes=0-", "wrong-token"); resp.status != http.StatusUnauthorized {
		t.Fatalf("a wrong token: %d", resp.status)
	}
	if resp, body := get(http.MethodHead, "bytes=0-9", ""); resp.status != 206 || len(body) != 0 || resp.length != 10 {
		t.Fatalf("HEAD: %d, %d body bytes, length %d", resp.status, len(body), resp.length)
	}
	missing := Digest(sha256.Sum256([]byte("absent")))
	_ = h.srv.announce(Grant{Name: "x"}, missing)
	req, _ := h.client.request(t.Context(), http.MethodGet, "/v2/out/"+missing.String(), http.NoBody)
	resp, err := h.client.do(req)
	if err != nil {
		t.Fatal(err)
	}
	_ = resp.Body.Close()
	if resp.StatusCode != http.StatusUnprocessableEntity || resp.Header.Get(HeaderError) != string(KindBlobMissing) {
		t.Fatalf("a missing blob: %d %q", resp.StatusCode, resp.Header.Get(HeaderError))
	}
}

// A client that stops reading frees its request slot once a write makes no progress within the stall limit.
func TestOutWriterThatStopsReadingFreesItsSlot(t *testing.T) {
	data := outBytes(t, 16<<20)
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, script: parkedScript(), limits: Limits{PerToken: 1, Stall: 300 * time.Millisecond}})
	d := h.parkOn(data)
	_ = h.srv.announce(Grant{Name: "x"}, d)
	req, err := h.client.request(t.Context(), http.MethodGet, "/v2/out/"+d.String(), http.NoBody)
	if err != nil {
		t.Fatal(err)
	}
	resp, err := h.client.do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = resp.Body.Close() }() // never read: flow control stops serve's writes
	deadline := time.Now().Add(10 * time.Second)
	for {
		err := h.client.Check(t.Context())
		var remote *RemoteError
		if err == nil {
			return
		}
		if !errors.As(err, &remote) || remote.Kind != KindLimit || time.Now().After(deadline) {
			t.Fatalf("the slot of a client that stopped reading was never freed: %v", err)
		}
		time.Sleep(100 * time.Millisecond)
	}
}

// A box that answers another range than asked (right length, wrong place) is refused: the bytes would land at the wrong offset.
func TestParkedFetchRefusesAnotherRange(t *testing.T) {
	data := outBytes(t, 5<<20)
	var h *harness
	h = newHarness(t, &harnessOpts{grant: Grant{Name: "x"},
		script: func(t *testing.T, conn *wire.Conn, c *wire.Call, fds []*os.File) {
			parkedScript(parkedFrame("rec", h.parkOn(data), int64(len(data))))(t, conn, c, fds)
		},
		wrap: func(next http.Handler) http.Handler {
			return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if strings.HasPrefix(r.URL.Path, "/v2/out/") {
					r.Header.Set("Range", "bytes=1-") // same body length minus one: the lie is the Content-Range
					rec := httptest.NewRecorder()
					next.ServeHTTP(rec, r)
					for k, v := range rec.Header() {
						w.Header()[k] = v
					}
					w.Header().Set("Content-Length", strconv.Itoa(len(data)))
					w.Header().Set("Content-Range", "bytes 0-"+strconv.Itoa(len(data)-1)+"/"+strconv.Itoa(len(data)+1))
					w.WriteHeader(rec.Code)
					_, _ = w.Write(append(rec.Body.Bytes(), 0))
					return
				}
				next.ServeHTTP(w, r)
			})
		}})
	var called atomic.Bool
	_, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil, sinkCalled(&called))
	var remote *RemoteError
	if !errors.As(err, &remote) || remote.Kind != KindProtocol || called.Load() {
		t.Fatalf("another range: err %v, sink %v", err, called.Load())
	}
}

package https

import (
	"bytes"
	"compress/gzip"
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"net/http"
	"os"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"frostline/api/wire"
)

// putSeen records the framing of every PUT the server saw.
type putSeen struct {
	mu       sync.Mutex
	encoded  int
	plain    int
	wireSize int64
}

func (p *putSeen) wrap(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodPut {
			p.mu.Lock()
			if r.Header.Get("Content-Encoding") == encodingGzip {
				p.encoded++
			} else {
				p.plain++
			}
			p.wireSize += r.ContentLength
			p.mu.Unlock()
		}
		next.ServeHTTP(w, r)
	})
}

func compressible(n int) []byte {
	const unit = "frostline bundle bytes, quite repetitive. "
	return bytes.Repeat([]byte(unit), n/len(unit)+1)[:n]
}

func gzipped(t *testing.T, data []byte) []byte {
	t.Helper()
	var out bytes.Buffer
	zw := gzip.NewWriter(&out)
	if _, err := zw.Write(data); err != nil {
		t.Fatal(err)
	}
	if err := zw.Close(); err != nil {
		t.Fatal(err)
	}
	return out.Bytes()
}

// A compressible body goes gzipped, the box counts decoded bytes, and the blob is the original bytes.
func TestUploadGzipsACompressibleBody(t *testing.T) {
	seen := &putSeen{}
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, wrap: seen.wrap})
	data := compressible(3 << 20)
	d, err := h.client.Upload(context.Background(), tempFile(t, data))
	if err != nil {
		t.Fatal(err)
	}
	if d != Digest(sha256.Sum256(data)) || h.blobs.received != int64(len(data)) {
		t.Fatalf("digest %s, the store received %d bytes", d, h.blobs.received)
	}
	if seen.encoded != 1 || seen.plain != 0 || seen.wireSize > int64(len(data))/10 {
		t.Fatalf("framing: %d gzip, %d plain, %d bytes on the wire for %d", seen.encoded, seen.plain, seen.wireSize, len(data))
	}
}

// A body gzip cannot shrink is sent as it is.
func TestUploadSendsAnIncompressibleBodyPlain(t *testing.T) {
	seen := &putSeen{}
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, wrap: seen.wrap})
	if _, err := h.client.Upload(context.Background(), tempFile(t, randomBytes(t, 1<<20))); err != nil {
		t.Fatal(err)
	}
	if seen.encoded != 0 || seen.plain != 1 {
		t.Fatalf("framing: %d gzip, %d plain", seen.encoded, seen.plain)
	}
}

// Resuming counts decoded bytes: the second request starts at the offset the box reports for the first.
func TestGzipResumeCountsDecodedBytes(t *testing.T) {
	seen := &putSeen{}
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, wrap: seen.wrap})
	data := compressible(MaxBlobRequest + 1<<20)
	f := tempFile(t, data)
	d := Digest(sha256.Sum256(data))
	st, err := h.client.put(context.Background(), f, d, int64(len(data)), 0)
	if err != nil || st.Offset != MaxBlobRequest || st.Committed {
		t.Fatalf("first request: %+v, %v", st, err)
	}
	if got, err := h.client.Upload(context.Background(), f); err != nil || got != d {
		t.Fatalf("resume: %s, %v", got, err)
	}
	if h.blobs.received != int64(len(data)) || seen.encoded != 2 {
		t.Fatalf("received %d of %d bytes in %d gzip requests", h.blobs.received, len(data), seen.encoded)
	}
}

// Every way a gzip body can fail to be the span it promised is a protocol refusal that leaves the store untouched.
func TestGzipPutRefusals(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}})
	ten := []byte("0123456789")
	good := gzipped(t, ten)
	corrupt := bytes.Clone(good)
	corrupt[len(corrupt)-5] ^= 0xff // the CRC
	for name, tc := range map[string]struct {
		rng, encoding string
		body          []byte
		length        int64
	}{
		"decodes to more (a bomb)":   {"bytes 0-9/10", "gzip", gzipped(t, compressible(1<<20)), -1},
		"decodes to less":            {"bytes 0-9/10", "gzip", gzipped(t, ten[:4]), -1},
		"truncated stream":           {"bytes 0-9/10", "gzip", good[:len(good)-6], -1},
		"bad checksum":               {"bytes 0-9/10", "gzip", corrupt, -1},
		"trailing garbage":           {"bytes 0-9/10", "gzip", append(bytes.Clone(good), "garbage"...), -1},
		"not gzip":                   {"bytes 0-9/10", "gzip", append([]byte("plain text, not gz"), 0, 0, 0, 0), -1},
		"zero span":                  {"bytes */0", "gzip", good, -1},
		"unknown encoding":           {"bytes 0-9/10", "br", good, -1},
		"stream longer than span":    {"bytes 0-9/10", "gzip", make([]byte, 10+gzipSlack+1), -1},
		"gzip without a length":      {"bytes 0-9/10", "gzip", good, -2},
		"identity with the stream":   {"bytes 0-9/10", "", good, -1},
		"second member over the cap": {"bytes 0-9/10", "gzip", append(bytes.Clone(good), good...), -1},
	} {
		req, err := h.client.request(context.Background(), http.MethodPut, "/v2/blob/"+Digest(sha256.Sum256(ten)).String(), bytes.NewReader(tc.body))
		if err != nil {
			t.Fatal(err)
		}
		req.Header.Set("Content-Range", tc.rng)
		if tc.encoding != "" {
			req.Header.Set("Content-Encoding", tc.encoding)
		}
		switch tc.length {
		case -2:
			req.ContentLength = -1
		default:
			req.ContentLength = int64(len(tc.body))
		}
		resp, err := h.client.http.Do(req)
		if err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		_ = resp.Body.Close()
		if resp.StatusCode != http.StatusBadRequest || resp.Header.Get(HeaderError) != string(KindProtocol) {
			t.Errorf("%s: answer %d %q", name, resp.StatusCode, resp.Header.Get(HeaderError))
		}
	}
	if st, _ := h.blobs.Stat(context.Background(), Digest(sha256.Sum256(ten))); st != (BlobState{}) {
		t.Fatalf("a refused gzip PUT left %+v in the store", st)
	}
}

// A gzip stream that decodes to exactly the span, as one member or two, is accepted.
func TestGzipPutAcceptsTheExactSpan(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}})
	data := []byte("0123456789")
	d := Digest(sha256.Sum256(data))
	body := append(gzipped(t, data[:4]), gzipped(t, data[4:])...)
	req, err := h.client.request(context.Background(), http.MethodPut, "/v2/blob/"+d.String(), bytes.NewReader(body))
	if err != nil {
		t.Fatal(err)
	}
	req.Header.Set("Content-Range", "bytes 0-9/10")
	req.Header.Set("Content-Encoding", "gzip")
	req.ContentLength = int64(len(body))
	st, err := h.client.blobAnswer(req)
	if err != nil || !st.Committed || st.Size != 10 {
		t.Fatalf("two-member stream: %+v, %v", st, err)
	}
}

// A gzip body that ends short because the link died is retryable, not a client fault: the upload resumes and finishes.
func TestGzipBodyCutShortIsRetried(t *testing.T) {
	var cut atomic.Bool
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, wrap: func(next http.Handler) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.Method == http.MethodPut && cut.CompareAndSwap(false, true) {
				// Read a little, then abandon the stream the way a dropped connection does.
				buf := make([]byte, 100)
				_, _ = r.Body.Read(buf)
				panic(http.ErrAbortHandler)
			}
			next.ServeHTTP(w, r)
		})
	}})
	data := compressible(2 << 20)
	if d, err := h.client.Upload(context.Background(), tempFile(t, data)); err != nil || d != Digest(sha256.Sum256(data)) {
		t.Fatalf("upload after a dropped request: %s, %v", d, err)
	}
}

// At most MaxUploads uploads run at once, more than one does, and the first failure ends the rest.
func TestUploadAllBoundsConcurrency(t *testing.T) {
	var now, peak atomic.Int32
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, wrap: func(next http.Handler) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.Method == http.MethodPut {
				n := now.Add(1)
				defer now.Add(-1)
				for p := peak.Load(); n > p && !peak.CompareAndSwap(p, n); p = peak.Load() {
				}
				time.Sleep(30 * time.Millisecond)
			}
			next.ServeHTTP(w, r)
		})
	}})
	files := make([]*os.File, 24)
	for i := range files {
		files[i] = tempFile(t, []byte(fmt.Sprintf("file %d", i)))
	}
	digests, err := h.client.UploadAll(context.Background(), files)
	if err != nil {
		t.Fatal(err)
	}
	for i, d := range digests {
		if d != Digest(sha256.Sum256(fmt.Appendf(nil, "file %d", i))) {
			t.Fatalf("digest %d is out of order", i)
		}
	}
	if p := peak.Load(); p < 2 || p > MaxUploads {
		t.Fatalf("peak concurrent uploads %d, want 2..%d", p, MaxUploads)
	}
}

func TestUploadAllReturnsTheFirstFailure(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}})
	dir, err := os.Open(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = dir.Close() }()
	_, err = h.client.UploadAll(context.Background(), []*os.File{tempFile(t, []byte("a")), dir, tempFile(t, []byte("b"))})
	if err == nil {
		t.Fatal("a directory was uploaded")
	}
	if errors.Is(err, context.Canceled) {
		t.Fatalf("the failure was hidden behind the cancellation: %v", err)
	}
}

// UploadAs trusts the caller's digest only until the box checks it: a file that changed is refused as a mismatch.
func TestUploadAsRefusesAChangedFile(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}})
	d := Digest(sha256.Sum256([]byte("what the manifest saw")))
	err := h.client.UploadAs(context.Background(), tempFile(t, []byte("what is there now!!!!")), d)
	if !errors.Is(err, ErrDigestMismatch) {
		t.Fatalf("want a digest mismatch, got %v", err)
	}
	if st, _ := h.blobs.Stat(context.Background(), d); st != (BlobState{}) {
		t.Fatalf("a mismatched upload left %+v", st)
	}
}

// An input that is already a committed blob is named in the call's slot header without being sent again.
func TestCallInputsNamesAnExistingBlob(t *testing.T) {
	var got atomic.Value
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"},
		script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, fds []*os.File) {
			buf := make([]byte, 64)
			n, _ := fds[0].Read(buf)
			got.Store(string(buf[:n]))
			mustSend(t, conn, wire.Exit{Code: 0})
		}})
	d, err := h.client.Upload(context.Background(), tempFile(t, []byte("assembled tar")))
	if err != nil {
		t.Fatal(err)
	}
	before := h.blobs.received
	call := testCall("alice", wire.FDSpec{Name: "app", Kind: wire.FDInDir})
	if _, err = h.client.CallInputs(context.Background(), call, []Input{{Blob: &d}}, Streams{}, nil, nil); err != nil {
		t.Fatal(err)
	}
	if got.Load() != "assembled tar" || h.blobs.received != before {
		t.Fatalf("core read %q, store received %d more bytes", got.Load(), h.blobs.received-before)
	}
	both := []Input{{File: tempFile(t, nil), Blob: &d}}
	call = testCall("alice", wire.FDSpec{Name: "app", Kind: wire.FDInDir}) // a fresh call id: a repeat is refused as a duplicate
	if _, err = h.client.CallInputs(context.Background(), call, both, Streams{}, nil, nil); err == nil {
		t.Fatal("an input that is a file and a blob was accepted")
	}
}

package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/api/https"
	"frostline/api/wire"
	memberserve "frostline/cli/serve"
	"frostline/service"
)

// Serve's blob store is the core's: every Stat, Write and Open is a _blob call on core.sock as the member, landing in the
// caller's own store, and each refusal keeps its kind (design W2-serve §2, S3a).
func TestServeBlobsAreTheCoreStore(t *testing.T) {
	if inOwnProcess(t) { // its store steps take flocks that earlier steps released
		return
	}
	s, _ := testBlobStore(t, 1<<30)
	b := newBoxWith(t, true, time.Second, map[string]service.Handler{"_blob": blobHandler(s)})
	uid, _, _ := me(t)
	blobs := memberserve.NewBlobs(b.sock)
	ctx := t.Context()
	data := bytes.Repeat([]byte("frostline "), 100_000)
	size := int64(len(data))
	d := https.Digest(sha256.Sum256(data))
	if st, err := blobs.Stat(ctx, d); err != nil || st != (https.BlobState{}) {
		t.Fatalf("absent: %+v %v", st, err)
	}
	if st, err := blobs.Write(ctx, d, size, 0, bytes.NewReader(data[:300_000])); err != nil || st.Offset != 300_000 || st.Committed {
		t.Fatalf("first part: %+v %v", st, err)
	}
	if st, err := blobs.Stat(ctx, d); err != nil || st.Offset != 300_000 || st.Size != size || st.Committed {
		t.Fatalf("partial: %+v %v", st, err)
	}
	if _, err := blobs.Write(ctx, d, size, 10, bytes.NewReader(data[10:20])); !errors.Is(err, https.ErrBlobRange) {
		t.Fatalf("a gap: %v", err)
	}
	if st, err := blobs.Write(ctx, d, size, 300_000, bytes.NewReader(data[300_000:])); err != nil || !st.Committed || st.Offset != size {
		t.Fatalf("last part: %+v %v", st, err)
	}
	if st, err := s.stat(ctx, uid, blobDigest(d)); err != nil || !st.Committed {
		t.Fatalf("not in the caller's own store: %+v %v", st, err)
	}
	f, err := blobs.Open(ctx, d)
	if err != nil {
		t.Fatal(err)
	}
	got, err := io.ReadAll(f)
	if err != nil || !bytes.Equal(got, data) {
		t.Fatalf("opened blob: %d bytes, %v", len(got), err)
	}
	if _, werr := f.WriteAt([]byte("x"), 0); werr == nil {
		t.Fatal("the opened blob is writable")
	}
	_ = f.Close()

	other := https.Digest(sha256.Sum256([]byte("other")))
	if _, err = blobs.Write(ctx, other, 5, 0, strings.NewReader("wrong")); !errors.Is(err, https.ErrDigestMismatch) {
		t.Fatalf("mismatch: %v", err)
	}
	if st, serr := blobs.Stat(ctx, other); serr != nil || st != (https.BlobState{}) {
		t.Fatalf("the mismatched partial was kept: %+v %v", st, serr)
	}
	if _, err = blobs.Open(ctx, other); !errors.Is(err, https.ErrBlobMissing) {
		t.Fatalf("open of a missing blob: %v", err)
	}
	var refused *https.BlobError
	if _, err = blobs.Write(ctx, other, https.MaxBlob+1, 0, strings.NewReader("")); !errors.As(err, &refused) ||
		refused.Refusal != wire.BlobInput {
		t.Fatalf("over the cap: %v", err)
	}
	empty := https.Digest(sha256.Sum256(nil))
	if st, werr := blobs.Write(ctx, empty, 0, 0, strings.NewReader("")); werr != nil || !st.Committed {
		t.Fatalf("empty blob: %+v %v", st, werr)
	}
}

// A refused admission is space, so serve answers 507 and the client does not retry it.
func TestServeBlobsSpaceRefusal(t *testing.T) {
	if inOwnProcess(t) { // its store steps take flocks that earlier steps released
		return
	}
	s, _ := testBlobStore(t, 0)
	b := newBoxWith(t, true, time.Second, map[string]service.Handler{"_blob": blobHandler(s)})
	data := bytes.Repeat([]byte("y"), 1<<20)
	_, err := memberserve.NewBlobs(b.sock).Write(t.Context(), sha256.Sum256(data), int64(len(data)), 0, bytes.NewReader(data))
	var refused *https.BlobError
	if !errors.As(err, &refused) || refused.Refusal != wire.BlobSpace || https.BlobRefusalKind(refused.Refusal) != https.KindSpace {
		t.Fatalf("want space, got %v", err)
	}
}

// End to end over TLS: the remote client uploads through serve into the core's store, then a call relayed by serve reaches
// the core as the member with origin serve and sees the committed blob.
func TestServeUploadAndCallThroughTheCore(t *testing.T) {
	if inOwnProcess(t) { // its second upload takes the flock the first one released
		return
	}
	s, _ := testBlobStore(t, 1<<30)
	b := newBoxWith(t, true, time.Second, map[string]service.Handler{"_blob": blobHandler(s)})
	dir := filepath.Join(t.TempDir(), "tls")
	must(t, os.Mkdir(dir, 0o700))
	id, err := https.LoadIdentity(t.Context(), dir, time.Now())
	if err != nil {
		t.Fatal(err)
	}
	srv, err := https.NewServer(&https.Config{Auth: oneToken{}, Policy: admitAll{}, Blobs: memberserve.NewBlobs(b.sock),
		Core: memberserve.Core{Socket: b.sock}, Log: slog.New(slog.DiscardHandler), Unpinned: true})
	if err != nil {
		t.Fatal(err)
	}
	var lc net.ListenConfig
	ln, err := lc.Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	hs := srv.HTTPServer(&id)
	go func() { _ = hs.ServeTLS(ln, "", "") }()
	t.Cleanup(func() { _ = hs.Close() })
	client, err := https.NewClient("https://"+ln.Addr().String(), id.Pin, "token", https.Build{Target: "linux-arm64",
		Digest: sha256.Sum256([]byte("client"))}, t.TempDir())
	if err != nil {
		t.Fatal(err)
	}

	data := bytes.Repeat([]byte("upload "), 2<<20) // 14 MiB: two PUT requests
	path := filepath.Join(t.TempDir(), "app.tar")
	must(t, os.WriteFile(path, data, 0o600))
	f, err := os.Open(path) // #nosec G304 -- test directory
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = f.Close() }()
	d, err := client.Upload(t.Context(), f)
	if err != nil {
		t.Fatal(err)
	}
	uid, _, _ := me(t)
	if st, serr := s.stat(t.Context(), uid, blobDigest(d)); serr != nil || !st.Committed || st.Size != int64(len(data)) {
		t.Fatalf("upload is not committed in the member's store: %+v %v", st, serr)
	}
	// A call through serve reaches the core: `_blob need` of an uploaded one-directory manifest. The probes stat and get are not
	// served over a call: the sha would be a capability across the member's tokens.
	manifest := filepath.Join(t.TempDir(), "manifest.json")
	must(t, os.WriteFile(manifest, []byte(`{"v":1,"entries":[{"path":"a","dir":true}]}`), 0o600))
	mf, err := os.Open(manifest) // #nosec G304 -- test directory
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = mf.Close() }()
	md, err := client.Upload(t.Context(), mf)
	if err != nil {
		t.Fatal(err)
	}
	args, _ := json.Marshal(map[string]string{"action": "need", "sha": md.String()}) //nolint:errchkjson // strings
	call := &wire.Call{V: wire.Version, ID: "e2e1", Verb: "_blob", Args: args, Reply: wire.ReplyText, Output: wire.OutputJSON,
		Env: map[string]string{}, FDs: []wire.FDSpec{}, Origin: wire.OriginCLI, Cwd: "/"}
	exit, err := client.Call(t.Context(), call, nil, https.Streams{Stdout: io.Discard, Stderr: io.Discard}, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	if exit.Code != 0 || !strings.Contains(string(exit.Result), `"missing"`) {
		t.Fatalf("need through serve: %+v %s", exit, exit.Result)
	}
	// The same id again is refused before the core.
	if _, err = client.Call(t.Context(), call, nil, https.Streams{Stdout: io.Discard, Stderr: io.Discard}, nil, nil); !errors.Is(err, https.ErrDuplicate) {
		t.Fatalf("repeated id: %v", err)
	}
	var remote *https.RemoteError
	if errors.As(err, &remote) && remote.Status != http.StatusConflict {
		t.Fatalf("duplicate status %d", remote.Status)
	}
}

type oneToken struct{}

func (oneToken) Authenticate(_ context.Context, token string) (https.Grant, error) {
	if token != "token" {
		return https.Grant{}, https.ErrAuth
	}
	return https.Grant{Name: "t"}, nil
}

type admitAll struct{}

func (admitAll) Admit(context.Context, https.Grant, *wire.Call) error { return nil }

// REVIEW-1599-r1 S1, end to end over TLS and HTTP/2 with the real core: the core refuses each upload (space) while the
// client is still streaming an 8 MiB request, so the store returns before the body ends. Every upload is told space (a
// read that the handler's stop woke is not a stalled body), and serve keeps answering afterwards. Under -race this also
// shows no read touches the request after its handler returned.
func TestServeRefusesMidBodyOverHTTPS(t *testing.T) {
	t.Parallel()
	s, _ := testBlobStore(t, 0)
	b := newBoxWith(t, true, time.Second, map[string]service.Handler{"_blob": blobHandler(s)})
	dir := filepath.Join(t.TempDir(), "tls")
	must(t, os.Mkdir(dir, 0o700))
	id, err := https.LoadIdentity(t.Context(), dir, time.Now())
	if err != nil {
		t.Fatal(err)
	}
	srv, err := https.NewServer(&https.Config{Auth: oneToken{}, Policy: admitAll{}, Blobs: memberserve.NewBlobs(b.sock),
		Core: memberserve.Core{Socket: b.sock}, Log: slog.New(slog.DiscardHandler), Unpinned: true})
	if err != nil {
		t.Fatal(err)
	}
	var lc net.ListenConfig
	ln, err := lc.Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	hs := srv.HTTPServer(&id)
	go func() { _ = hs.ServeTLS(ln, "", "") }()
	t.Cleanup(func() { _ = hs.Close() })
	client, err := https.NewClient("https://"+ln.Addr().String(), id.Pin, "token", https.Build{Target: "linux-arm64",
		Digest: sha256.Sum256([]byte("client"))}, t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	for i := range 20 {
		data := bytes.Repeat([]byte{byte(i)}, https.MaxBlobRequest)
		path := filepath.Join(t.TempDir(), "big")
		must(t, os.WriteFile(path, data, 0o600))
		f, oerr := os.Open(path) // #nosec G304 -- test directory
		if oerr != nil {
			t.Fatal(oerr)
		}
		_, err = client.Upload(t.Context(), f)
		_ = f.Close()
		var remote *https.RemoteError
		if !errors.As(err, &remote) || remote.Kind != https.KindSpace {
			t.Fatalf("upload %d: want space, got %v", i, err)
		}
	}
	args, _ := json.Marshal(map[string]string{"action": "need", "sha": strings.Repeat("ab", 32)}) //nolint:errchkjson // strings
	call := &wire.Call{V: wire.Version, ID: "after1", Verb: "_blob", Args: args, Reply: wire.ReplyText, Output: wire.OutputJSON,
		Env: map[string]string{}, FDs: []wire.FDSpec{}, Origin: wire.OriginCLI, Cwd: "/"}
	// Serve still answers after the refused uploads, with a typed refusal: this token holds no such manifest.
	var refused *https.RemoteError
	if _, cerr := client.Call(t.Context(), call, nil, https.Streams{Stdout: io.Discard, Stderr: io.Discard}, nil, nil); !errors.As(cerr, &refused) ||
		refused.Kind != https.KindBlobMissing {
		t.Fatalf("serve after the refused uploads: %v", cerr)
	}
}

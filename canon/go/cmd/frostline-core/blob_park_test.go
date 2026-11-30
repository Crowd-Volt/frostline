package main

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"errors"
	"io"
	"log/slog"
	"net"
	"os"
	"path/filepath"
	"testing"
	"time"

	"frostline/api/https"
	"frostline/api/wire"
	memberserve "frostline/cli/serve"
	"frostline/domain/principal"
	"frostline/service"
)

func randomBytes(t *testing.T, n int) []byte {
	t.Helper()
	b := make([]byte, n)
	if _, err := rand.Read(b); err != nil {
		t.Fatal(err)
	}
	return b
}

// A parked output is a committed blob of the caller's own store under its digest, read back whole, with nothing left over.
func TestBlobParkCommitsTheOutput(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	data := randomBytes(t, 5<<20)
	d, err := s.park(t.Context(), "alice", 1000, bytes.NewReader(data), int64(len(data)))
	if err != nil || d != digestOf(data) {
		t.Fatalf("park: %v %v", d, err)
	}
	f, err := s.open(1000, d)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = f.Close() }()
	if got, rerr := io.ReadAll(f); rerr != nil || !bytes.Equal(got, data) {
		t.Fatalf("parked bytes: %d %v", len(got), rerr)
	}
	if names := storeNames(t, s); len(names) != 1 || names[0] != d.String() {
		t.Fatalf("store after park: %v", names)
	}
}

// A source that is shorter or longer than announced, or that fails, leaves no blob and no assembly file.
func TestBlobParkRefusesAWrongSizedSource(t *testing.T) {
	data := randomBytes(t, 1<<20)
	for name, tc := range map[string]struct {
		src  io.Reader
		size int64
	}{
		"short":  {bytes.NewReader(data), int64(len(data)) + 1},
		"long":   {bytes.NewReader(data), int64(len(data)) - 1},
		"failed": {io.MultiReader(bytes.NewReader(data[:100]), failingReader{}), int64(len(data))},
	} {
		t.Run(name, func(t *testing.T) {
			s, _ := testBlobStore(t, 1<<30)
			if _, err := s.park(t.Context(), "alice", 1000, tc.src, tc.size); err == nil {
				t.Fatal("a wrong-sized source was parked")
			}
			if names := storeNames(t, s); len(names) != 0 {
				t.Fatalf("left behind: %v", names)
			}
		})
	}
	s, _ := testBlobStore(t, 1<<30)
	for _, size := range []int64{0, -1, blobMaxBytes + 1} {
		if _, err := s.park(t.Context(), "alice", 1000, bytes.NewReader(nil), size); !errors.Is(err, errBlobTooLarge) {
			t.Fatalf("size %d: %v", size, err)
		}
	}
}

type failingReader struct{}

func (failingReader) Read([]byte) (int, error) { return 0, errors.New("source failed") }

// Parking is charged to the one ledger before the first byte: under the floor it is refused and writes nothing.
func TestBlobParkIsAdmittedAgainstTheLedger(t *testing.T) {
	s, _ := testBlobStore(t, 1<<20) // 1 MiB above the floor
	_, err := s.park(t.Context(), "alice", 1000, bytes.NewReader(randomBytes(t, 8<<20)), 8<<20)
	if !errors.Is(err, errArchiveSpace) {
		t.Fatalf("an output over the floor: %v", err)
	}
	if names := storeNames(t, s); len(names) != 0 {
		t.Fatalf("left behind: %v", names)
	}
}

// A cancelled call wakes a copy blocked on a silent pipe, and the half-written assembly is removed.
func TestBlobParkArtifactStopsWithTheCall(t *testing.T) {
	s, _ := testBlobStore(t, 1<<30)
	r, w, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = w.Close() }()
	ctx, cancel := context.WithCancel(t.Context())
	created := make(chan string, 1)
	afterAssemblyCreateHook = func(path string) { created <- path }
	defer func() { afterAssemblyCreateHook = nil }()
	done := make(chan error, 1)
	go func() { _, perr := s.parkArtifact(ctx, "alice", 1000, 8<<20, r); done <- perr }()
	path := <-created
	_, _ = w.Write(randomBytes(t, 1000)) // some bytes arrive, then silence
	for deadline := time.Now().Add(5 * time.Second); ; time.Sleep(10 * time.Millisecond) {
		if info, err := os.Stat(path); err == nil && info.Size() == 1000 { // the copy is now blocked reading the pipe
			break
		} else if time.Now().After(deadline) {
			t.Fatal("the copy never started")
		}
	}
	cancel()
	select {
	case perr := <-done:
		if perr == nil {
			t.Fatal("a cancelled park succeeded")
		}
	case <-time.After(5 * time.Second):
		t.Fatal("a cancelled park stayed blocked on its pipe")
	}
	if names := storeNames(t, s); len(names) != 0 {
		t.Fatalf("left behind: %v", names)
	}
}

// Through the real service: a remote (serve-origin) call's large output is parked and announced by digest with no
// descriptor, a small one stays inline, serve's own _blob get still gets its descriptor, and the member fetches the parked
// bytes with GET /v2/out after the call. A local call keeps getting the descriptor.
func TestServeParksALargeOutput(t *testing.T) {
	if inOwnProcess(t) { // its store steps take flocks that earlier steps released
		return
	}
	s, _ := testBlobStore(t, 1<<30)
	big := randomBytes(t, 6<<20)
	small := randomBytes(t, 1<<20)
	which := make(chan []byte, 1)
	handler := func(_ context.Context, c *service.Request) (service.Reply, error) {
		data := <-which
		path := filepath.Join(t.TempDir(), "out")
		if err := os.WriteFile(path, data, 0o600); err != nil {
			t.Error(err)
			return service.Reply{Code: 125, Started: true}, nil
		}
		f, err := os.Open(path) //nolint:gosec // test file
		if err != nil {
			t.Error(err)
			return service.Reply{Code: 125, Started: true}, nil
		}
		defer func() { _ = f.Close() }()
		if err := c.Artifact(wire.Artifact{Name: "path", Kind: wire.ArtifactFile, Size: int64(len(data)), Mode: 0o644}, f); err != nil {
			t.Errorf("artifact: %v", err)
			return service.Reply{Code: 125, Started: true}, nil
		}
		return service.Reply{Started: true}, nil
	}
	native := map[string]service.Handler{"_blob": blobHandler(s), "mcp": handler}
	released := make(chan []string, 4)
	b := newBoxPark(t, true, time.Second, native, nil, func(ctx context.Context, p principal.Principal, size int64, src *os.File) (string, error) {
		return s.parkArtifact(ctx, p.Account, p.UID, size, src)
	}, func(p principal.Principal, shas []string) {
		s.releaseParked(p.UID, shas)
		released <- shas
	})

	// A local caller keeps the descriptor, whatever its size.
	which <- big
	local1 := call("mcp", "", "{}", nil)
	conn := dial(t, b.sock)
	must(t, conn.Send(local1))
	var localArtifact *wire.Artifact
	var localFiles int
	for localArtifact == nil {
		f, files, err := conn.Recv()
		if err != nil {
			t.Fatalf("local call: %v", err)
		}
		localFiles = len(files)
		for _, file := range files {
			_ = file.Close()
		}
		if a, ok := f.(wire.Artifact); ok {
			localArtifact = &a
		}
	}
	_ = conn.Close()
	if localArtifact.Out != "" || localFiles != 1 || localArtifact.Size != int64(len(big)) {
		t.Fatalf("a local caller's artifact: %+v with %d descriptors", localArtifact, localFiles)
	}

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
	run := func(data []byte, id wire.CallID) []byte {
		t.Helper()
		which <- data
		c := call("mcp", "", "{}", map[string]string{})
		c.ID, c.Origin, c.FDs = id, wire.OriginCLI, []wire.FDSpec{}
		var got []byte
		sink := func(_ context.Context, a wire.Artifact, f *os.File) error {
			if a.Out != "" {
				t.Errorf("the sink saw a parked frame: %+v", a)
			}
			var rerr error
			got, rerr = io.ReadAll(f)
			return rerr
		}
		exit, cerr := client.Call(t.Context(), &c, nil, https.Streams{Stdout: io.Discard, Stderr: io.Discard}, nil, sink)
		if cerr != nil || exit.Code != 0 {
			t.Fatalf("call %s: %+v %v", id, exit, cerr)
		}
		return got
	}
	if got := run(small, "small1"); !bytes.Equal(got, small) {
		t.Fatalf("small output: %d bytes", len(got))
	}
	uid, _, _ := me(t)
	if st, serr := s.stat(t.Context(), uid, digestOf(small)); serr != nil || st.Committed {
		t.Fatalf("a small output was parked: %+v %v", st, serr)
	}
	if got := run(big, "big1"); !bytes.Equal(got, big) {
		t.Fatalf("parked output: %d bytes, want %d", len(got), len(big))
	}
	if st, serr := s.stat(t.Context(), uid, digestOf(big)); serr != nil || !st.Committed || st.Size != int64(len(big)) {
		t.Fatalf("the parked output is not in the member's store: %+v %v", st, serr)
	}
	// The call's end hands the service's hold back (REVIEW-1666 item 4): once, with exactly what the call announced.
	select {
	case shas := <-released:
		if len(shas) != 1 || shas[0] != digestOf(big).String() {
			t.Fatalf("released %v, want the one parked output", shas)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("the call ended without releasing its parked output")
	}
	s.heldMu.Lock()
	holds := len(s.held)
	s.heldMu.Unlock()
	if holds != 0 {
		t.Fatalf("%d holds left after the call ended", holds)
	}
}

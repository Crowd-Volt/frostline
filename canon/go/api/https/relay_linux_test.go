package https

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"errors"
	"io"
	"os"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/api/wire"
)

func TestCallRelaysFramesBlobsAndArtifacts(t *testing.T) {
	input := []byte("bundle bytes")
	artifactBody := bytes.Repeat([]byte("png"), 300_000) // 900 KB: two chunk frames
	seen := make(chan *wire.Call, 1)
	art := tempFile(t, artifactBody) // made here: t.Cleanup must not be called from the core goroutine
	h := newHarness(t, &harnessOpts{
		grant: Grant{Name: "laptop", Devices: []wire.DeviceID{"alice-2"}},
		script: func(t *testing.T, conn *wire.Conn, call *wire.Call, fds []*os.File) {
			seen <- call
			if len(fds) != 1 {
				t.Errorf("core got %d descriptors", len(fds))
				return
			}
			got, _ := io.ReadAll(fds[0])
			if !bytes.Equal(got, input) {
				t.Errorf("core read %q", got)
			}
			mustSend(t, conn, wire.Accepted{Call: "srv-1"})
			mustSend(t, conn, wire.Out{B64: []byte("hello\n")})
			mustSend(t, conn, wire.Err{B64: []byte("note\n")})
			mustSend(t, conn, wire.Artifact{Name: "shot", Kind: wire.ArtifactFile, Size: int64(len(artifactBody)), Mode: 0o644}, art)
			for {
				frame, _, err := conn.Recv()
				if err != nil {
					t.Errorf("core recv: %v", err)
					return
				}
				switch f := frame.(type) {
				case wire.Stdin:
					mustSend(t, conn, wire.Out{B64: append([]byte("echo:"), f.B64...)})
				case wire.StdinEOF:
					mustSend(t, conn, wire.Exit{Code: 3})
					return
				default:
					t.Errorf("core got %s", frame.Type())
					return
				}
			}
		},
	})
	var stdout, stderr bytes.Buffer
	var published []byte
	call := testCall("", wire.FDSpec{Name: "app", Kind: wire.FDInFile})
	exit, err := h.client.Call(context.Background(), call, []*os.File{tempFile(t, input)},
		Streams{Stdin: strings.NewReader("typed"), Stdout: &stdout, Stderr: &stderr}, nil,
		func(_ context.Context, a wire.Artifact, f *os.File) error {
			if a.Name != "shot" || a.Mode != 0o644 {
				t.Errorf("artifact %+v", a)
			}
			var rerr error
			published, rerr = io.ReadAll(f)
			return rerr
		})
	if err != nil || exit.Code != 3 {
		t.Fatalf("exit %+v err %v", exit, err)
	}
	if stdout.String() != "hello\necho:typed" || stderr.String() != "note\n" {
		t.Errorf("stdout %q stderr %q", stdout.String(), stderr.String())
	}
	if !bytes.Equal(published, artifactBody) {
		t.Errorf("artifact body differs: %d bytes", len(published))
	}
	got := <-seen
	if got.Origin != wire.OriginServe {
		t.Errorf("origin %q: the transport must force serve", got.Origin)
	}
	if got.Device != "alice-2" {
		t.Errorf("device %q: a pinned token's device must be filled in", got.Device)
	}
}

// The core reads a call's pin from the token, never from the client: a pinned token's call arrives pinned though the client
// cleared the mark, and an unpinned token's arrives unpinned though the client set it.
func TestCallPinIsTheTokens(t *testing.T) {
	for _, tc := range []struct {
		device     wire.DeviceID
		grant      Grant
		sent, want bool
	}{
		{"", Grant{Name: "laptop", Devices: []wire.DeviceID{"alice-2"}}, false, true},
		{"alice-2", Grant{Name: "laptop", Devices: []wire.DeviceID{"alice-2"}}, true, true},
		{"alice-2", Grant{Name: "laptop"}, true, false},
		{"alice-2", Grant{Name: "laptop"}, false, false},
	} {
		seen := make(chan *wire.Call, 1)
		h := newHarness(t, &harnessOpts{grant: tc.grant, script: func(t *testing.T, conn *wire.Conn, call *wire.Call, _ []*os.File) {
			seen <- call
			mustSend(t, conn, wire.Exit{Code: 0})
		}})
		call := testCall(tc.device)
		call.Pinned = tc.sent
		if _, err := h.client.Call(context.Background(), call, nil, Streams{}, nil, nil); err != nil {
			t.Fatalf("devices %v, client pinned %v: %v", tc.grant.Devices, tc.sent, err)
		}
		if got := <-seen; got.Pinned != tc.want || got.Device != "alice-2" {
			t.Errorf("devices %v, client pinned %v: the core saw pinned %v on device %q, want %v", tc.grant.Devices, tc.sent, got.Pinned, got.Device, tc.want)
		}
	}
}

func TestScopeRefusedBeforeTheCore(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "agent", Devices: []wire.DeviceID{"alice-2"}}})
	_, err := h.client.Call(context.Background(), testCall("bob"), nil, Streams{}, nil, nil)
	var remote *RemoteError
	if !errors.As(err, &remote) || remote.Kind != KindScope || !errors.Is(err, ErrScope) {
		t.Fatalf("want a scope refusal, got %v", err)
	}
	if h.core.dialled() != 0 {
		t.Fatal("a refused call reached the core")
	}
}

func TestPolicyRefusalIsScope(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "drive"}, policy: denyVerb("tap")})
	_, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil, nil)
	if !errors.Is(err, ErrScope) || h.core.dialled() != 0 {
		t.Fatalf("want scope before the core, got %v (dials %d)", err, h.core.dialled())
	}
}

func TestUnknownTokenRefused(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, token: "wrong"})
	_, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil, nil)
	if !errors.Is(err, ErrAuth) || h.core.dialled() != 0 {
		t.Fatalf("want auth refusal, got %v", err)
	}
}

func TestClientBuildGate(t *testing.T) {
	want := Digest(sha256.Sum256([]byte("kit build")))
	old := Build{Target: "darwin-arm64", Digest: sha256.Sum256([]byte("old build"))}
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, builds: map[Target]Digest{"darwin-arm64": want}, build: old})
	_, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil, nil)
	var update *UpdateRequired
	if !errors.As(err, &update) || update.Want != want || update.Target != "darwin-arm64" {
		t.Fatalf("want UpdateRequired for %s, got %v", want, err)
	}
	if h.core.dialled() != 0 {
		t.Fatal("an outdated client reached the core")
	}
	// The same build the kit pins is let through.
	ok := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}, builds: map[Target]Digest{"darwin-arm64": want},
		build: Build{Target: "darwin-arm64", Digest: want},
		script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			mustSend(t, conn, wire.Exit{Code: 0})
		}})
	if exit, err := ok.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil, nil); err != nil || exit.Code != 0 {
		t.Fatalf("pinned build refused: %v", err)
	}
}

func TestUploadResumesFromDurableOffset(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}})
	data := make([]byte, 2*MaxBlobRequest+12345)
	if _, err := rand.Read(data); err != nil {
		t.Fatal(err)
	}
	d := Digest(sha256.Sum256(data))
	// An earlier, interrupted upload of this same token left the first request durable.
	if err := h.srv.markUpload(Grant{Name: "x"}, d, false); err != nil {
		t.Fatal(err)
	}
	if _, err := h.blobs.Write(context.Background(), d, int64(len(data)), 0, bytes.NewReader(data[:MaxBlobRequest])); err != nil {
		t.Fatal(err)
	}
	h.blobs.received = 0
	got, err := h.client.Upload(context.Background(), tempFile(t, data))
	if err != nil || got != d {
		t.Fatalf("upload %s: %v", got, err)
	}
	if want := int64(len(data) - MaxBlobRequest); h.blobs.received != want {
		t.Fatalf("resent %d bytes, want only the missing %d", h.blobs.received, want)
	}
	// A committed blob is not sent again.
	h.blobs.received = 0
	if _, err := h.client.Upload(context.Background(), tempFile(t, data)); err != nil || h.blobs.received != 0 {
		t.Fatalf("re-upload sent %d bytes: %v", h.blobs.received, err)
	}
}

func TestEmptyBlobCommits(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}})
	d, err := h.client.Upload(context.Background(), tempFile(t, nil))
	if err != nil || d != Digest(sha256.Sum256(nil)) {
		t.Fatalf("empty upload: %s %v", d, err)
	}
}

func TestUncommittedSlotRefused(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}})
	// Name a blob that was never uploaded: drive the request by hand with a forged slot header.
	call := testCall("alice", wire.FDSpec{Name: "app", Kind: wire.FDInFile})
	first, err := wire.AppendFrame(nil, *call)
	if err != nil {
		t.Fatal(err)
	}
	req, err := h.client.request(context.Background(), "POST", "/v2/call", bytes.NewReader(first))
	if err != nil {
		t.Fatal(err)
	}
	req.Header.Set(HeaderSlots, "app="+Digest(sha256.Sum256([]byte("never sent"))).String())
	resp, err := h.client.http.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = resp.Body.Close() }()
	if err := refused(resp); !errors.Is(err, ErrBlobMissing) || h.core.dialled() != 0 {
		t.Fatalf("want blob refusal before the core, got %v", err)
	}
}

// The interrupts arrive once the core holds the call: an interrupt before the call is sent cancels the whole call instead
// (TestInterruptDuringUploadNeverStartsTheCall).
func TestFirstInterruptCancelsSecondDisconnects(t *testing.T) {
	cancelled := make(chan struct{})
	interrupts := make(chan os.Signal, 2)
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"},
		script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			mustSend(t, conn, wire.Accepted{Call: "srv"})
			interrupts <- syscall.SIGINT
			frame, _, err := conn.Recv()
			if err != nil {
				t.Errorf("core recv: %v", err)
				return
			}
			if _, ok := frame.(wire.Cancel); !ok {
				t.Errorf("core got %s, want cancel", frame.Type())
			}
			close(cancelled)
			mustSend(t, conn, wire.Exit{Code: 130})
		}})
	exit, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, interrupts, nil)
	if err != nil || exit.Code != 130 {
		t.Fatalf("exit %+v err %v", exit, err)
	}
	<-cancelled

	interrupts = make(chan os.Signal, 2)
	hang := newHarness(t, &harnessOpts{grant: Grant{Name: "x"},
		script: func(_ *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			interrupts <- syscall.SIGINT
			_, _, _ = conn.Recv() // the cancel
			interrupts <- syscall.SIGINT
			_, _, _ = conn.Recv() // blocks until the stream is reset
		}})
	start := time.Now()
	if _, err := hang.client.Call(context.Background(), testCall("alice"), nil, Streams{}, interrupts, nil); !errors.Is(err, ErrInterrupted) {
		t.Fatalf("want ErrInterrupted, got %v", err)
	}
	if !hang.core.wait(3*time.Second) || time.Since(start) > 4*time.Second { // the fake core gives up after 10 s
		t.Fatal("a reset stream did not close the core connection")
	}
}

// A call that ends while its client still sends input: the reason and the exit code arrive, also when serve finds the core gone before it has
// read them. The core says enough here that serve is busy passing it on when its next frame of input finds nobody.
func TestACallThatEndsWhileItsClientStillSendsKeepsItsExitCode(t *testing.T) {
	const lines, line = 40, 32 << 10
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"},
		script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			if _, _, err := conn.Recv(); err != nil { // the client has begun to send
				t.Errorf("no input: %v", err)
			}
			_ = conn.Unix().SetWriteBuffer(4 << 20)
			for range lines {
				mustSend(t, conn, wire.Out{B64: make([]byte, line)})
			}
			mustSend(t, conn, wire.Exit{Code: 7})
		}})
	for range 5 {
		var out bytes.Buffer
		exit, err := h.client.Call(context.Background(), testCall("alice"), nil,
			Streams{Stdin: io.LimitReader(zeros{}, 64<<20), Stdout: &out}, nil, nil)
		if err != nil || exit.Code != 7 || out.Len() != lines*line {
			t.Fatalf("exit %+v after %d of %d bytes: %v", exit, out.Len(), lines*line, err)
		}
	}
}

// The same on the connection alone: the core said its exit code and is gone when the next input comes.
func TestInputToACoreThatIsGoneLeavesItsLastWords(t *testing.T) {
	input, err := wire.AppendFrame(nil, wire.Stdin{B64: []byte("more")})
	if err != nil {
		t.Fatal(err)
	}
	for _, unread := range []bool{false, true} {
		serve, core := socketPair(t)
		if unread {
			mustSend(t, serve, wire.Stdin{B64: []byte("never read")})
		}
		mustSend(t, core, wire.Exit{Code: 7})
		if err := core.Close(); err != nil {
			t.Fatal(err)
		}
		pumpClient(t.Context(), bytes.NewReader(input), serve)
		frame, _, err := serve.Recv()
		if exit, ok := frame.(wire.Exit); err != nil || !ok || exit.Code != 7 {
			t.Errorf("unread input %v: %+v, %v", unread, frame, err)
		}
		_ = serve.Close()
	}
}

type zeros struct{}

func (zeros) Read(b []byte) (int, error) { clear(b); return len(b), nil }

func TestCoreEndingWithoutExitIsAnError(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"},
		script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			mustSend(t, conn, wire.Out{B64: []byte("partial")})
		}})
	if _, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{Stdout: io.Discard}, nil, nil); err == nil {
		t.Fatal("a stream without exit must fail")
	}
}

func TestShortArtifactResetsTheStream(t *testing.T) {
	short := tempFile(t, []byte("short"))
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"},
		script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			mustSend(t, conn, wire.Artifact{Name: "shot", Kind: wire.ArtifactFile, Size: 10, Mode: 0o644}, short)
			_ = conn.Send(wire.Exit{Code: 0}) // serve has already dropped the call
		}})
	_, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil,
		func(context.Context, wire.Artifact, *os.File) error { return nil })
	if err == nil {
		t.Fatal("an artifact shorter than announced must fail the call")
	}
}

func TestWrongPinRefusesTheServer(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}})
	var other Pin
	other[0] = 1
	c, err := NewClient(h.server.URL, other, "secret-token", Build{}, t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	c.retry = nil
	if _, err := c.Call(context.Background(), testCall("alice"), nil, Streams{}, nil, nil); !errors.Is(err, ErrPin) {
		t.Fatalf("want ErrPin, got %v", err)
	}
	if h.core.dialled() != 0 {
		t.Fatal("an unpinned server got the call")
	}
}

func TestSlotHeaderMustMatchDescriptors(t *testing.T) {
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"}})
	d, err := h.client.Upload(context.Background(), tempFile(t, []byte("app")))
	if err != nil {
		t.Fatal(err)
	}
	// The call declares no descriptor, but the header binds one: serve must not attach it.
	first, err := wire.AppendFrame(nil, *testCall("alice"))
	if err != nil {
		t.Fatal(err)
	}
	req, err := h.client.request(context.Background(), "POST", "/v2/call", bytes.NewReader(first))
	if err != nil {
		t.Fatal(err)
	}
	req.Header.Set(HeaderSlots, "app="+d.String())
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

func TestPerTokenLimit(t *testing.T) {
	release := make(chan struct{})
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"},
		script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			mustSend(t, conn, wire.Accepted{Call: "srv"})
			<-release
			mustSend(t, conn, wire.Exit{Code: 0})
		}})
	errs := make(chan error, 9)
	for range 8 {
		go func() {
			_, err := h.client.Call(context.Background(), testCall("alice"), nil, Streams{}, nil, nil)
			errs <- err
		}()
	}
	deadline := time.Now().Add(10 * time.Second)
	for h.core.dialled() < 8 && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	ninth, stop := context.WithTimeout(context.Background(), 5*time.Second)
	defer stop()
	_, err := h.client.Call(ninth, testCall("alice"), nil, Streams{}, nil, nil)
	var remote *RemoteError
	if !errors.As(err, &remote) || remote.Kind != KindLimit {
		t.Errorf("ninth concurrent call: want limit, got %v", err)
	}
	close(release)
	for range 8 {
		if err := <-errs; err != nil {
			t.Errorf("call under the limit failed: %v", err)
		}
	}
}

// The server itself refuses a short artifact: read the raw stream, which must end without an exit frame.
func TestServerEndsTheStreamOnAShortArtifact(t *testing.T) {
	short := tempFile(t, []byte("short"))
	h := newHarness(t, &harnessOpts{grant: Grant{Name: "x"},
		script: func(t *testing.T, conn *wire.Conn, _ *wire.Call, _ []*os.File) {
			mustSend(t, conn, wire.Artifact{Name: "shot", Kind: wire.ArtifactFile, Size: 10, Mode: 0o644}, short)
			_ = conn.Send(wire.Exit{Code: 0})
		}})
	first, err := wire.AppendFrame(nil, *testCall("alice"))
	if err != nil {
		t.Fatal(err)
	}
	req, err := h.client.request(context.Background(), "POST", "/v2/call", bytes.NewReader(first))
	if err != nil {
		t.Fatal(err)
	}
	resp, err := h.client.http.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = resp.Body.Close() }()
	for {
		frame, err := wire.ReadFrame(resp.Body, wire.FromServer, false)
		if err != nil {
			return // the stream ended without an exit: correct
		}
		if _, ok := frame.(wire.Exit); ok {
			t.Fatal("serve relayed an exit after an artifact shorter than announced")
		}
	}
}

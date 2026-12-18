package remote

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/cli/callerio"
	"frostline/cli/local"
	"frostline/schema"
)

const token = "secret-token"

// store is an in-memory https.BlobStore.
type store struct {
	blobs    map[https.Digest]*blob
	onWrite  func() // runs at the start of every Write, while its upload is in flight
	dir      string
	received atomic.Int64
	mu       sync.Mutex
}

type blob struct {
	data      []byte
	size      int64
	committed bool
}

func (s *store) Stat(_ context.Context, d https.Digest) (https.BlobState, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	b, ok := s.blobs[d]
	if !ok {
		return https.BlobState{}, nil
	}
	return https.BlobState{Offset: int64(len(b.data)), Size: b.size, Committed: b.committed}, nil
}

func (s *store) Write(_ context.Context, d https.Digest, size, offset int64, body io.Reader) (https.BlobState, error) {
	if s.onWrite != nil {
		s.onWrite()
	}
	data, err := io.ReadAll(body)
	if err != nil {
		return https.BlobState{}, err
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	b, ok := s.blobs[d]
	if !ok {
		b = &blob{size: size}
		s.blobs[d] = b
	}
	if b.committed || b.size != size || offset != int64(len(b.data)) {
		return https.BlobState{}, https.ErrBlobRange
	}
	s.received.Add(int64(len(data)))
	b.data = append(b.data, data...)
	if int64(len(b.data)) == size {
		if sha256.Sum256(b.data) != d {
			delete(s.blobs, d)
			return https.BlobState{}, https.ErrDigestMismatch
		}
		b.committed = true
	}
	return https.BlobState{Offset: int64(len(b.data)), Size: size, Committed: b.committed}, nil
}

func (s *store) Open(_ context.Context, d https.Digest) (*os.File, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	b, ok := s.blobs[d]
	if !ok || !b.committed {
		return nil, https.ErrBlobMissing
	}
	path := filepath.Join(s.dir, d.String())
	if err := os.WriteFile(path, b.data, 0o600); err != nil {
		return nil, err
	}
	return os.Open(path) // #nosec G304 -- test directory
}

func (s *store) has(d https.Digest) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	b, ok := s.blobs[d]
	return ok && b != nil && b.committed
}

func (s *store) drop(d https.Digest) {
	s.mu.Lock()
	defer s.mu.Unlock()
	delete(s.blobs, d)
}

type allow struct{}

func (allow) Admit(context.Context, https.Grant, *wire.Call) error { return nil }

type auth struct{}

func (auth) Authenticate(_ context.Context, t string) (https.Grant, error) {
	if t != token {
		return https.Grant{}, https.ErrAuth
	}
	return https.Grant{Name: "t"}, nil
}

// core answers every dialled call on a socket pair, as the member's core would: `_blob need` and `_blob assemble` over the
// test store, and one test verb that reads its first descriptor and prints it.
type core struct {
	t              *testing.T
	store          *store
	beforeAssemble func(n int32, m manifest)
	// assembled overrides the assemble answer.
	assembled func() []byte
	need      func(m manifest) []int
	verbs     sync.Map
	wg        sync.WaitGroup
	needs     atomic.Int32
	assembly  atomic.Int32
}

type manifest struct {
	Entries []struct {
		Path   string `json:"path"`
		Link   string `json:"link"`
		SHA256 string `json:"sha256"`
		Size   int64  `json:"size"`
		Dir    bool   `json:"dir"`
	} `json:"entries"`
}

// appCalls counts the test verb's calls that reached the core.
func (c *core) appCalls() int32 {
	v, ok := c.verbs.Load("app-test")
	if !ok {
		return 0
	}
	n, _ := v.(*atomic.Int32)
	return n.Load()
}

func (c *core) Dial(ctx context.Context) (*wire.Conn, error) {
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		return nil, err
	}
	conv := func(fd int) *net.UnixConn {
		f := os.NewFile(uintptr(fd), "sp")
		conn, ferr := net.FileConn(f)
		_ = f.Close()
		if ferr != nil {
			c.t.Fatal(ferr)
		}
		unix, _ := conn.(*net.UnixConn)
		return unix
	}
	server, err := wire.NewServerConn(conv(fds[1]), time.Now().Add(10*time.Second))
	if err != nil {
		return nil, err
	}
	c.wg.Add(1)
	go func() {
		defer c.wg.Done()
		defer func() { _ = server.Close() }()
		frame, files, rerr := server.Recv()
		call, ok := frame.(wire.Call)
		if rerr != nil || !ok {
			return
		}
		defer func() {
			for _, f := range files {
				_ = f.Close()
			}
		}()
		_ = server.SetReadDeadline(time.Now().Add(10 * time.Second))
		c.answer(ctx, server, &call, files)
	}()
	return wire.NewClientConn(conv(fds[0])), nil
}

func (c *core) readManifest(ctx context.Context, d string) manifest {
	dig, err := https.ParseDigest(d)
	if err != nil {
		c.t.Errorf("core: %v", err)
		return manifest{}
	}
	f, err := c.store.Open(ctx, dig)
	if err != nil {
		c.t.Errorf("core: the manifest %s is not stored: %v", d, err)
		return manifest{}
	}
	defer func() { _ = f.Close() }()
	var m manifest
	if err = json.NewDecoder(f).Decode(&m); err != nil {
		c.t.Errorf("core: manifest: %v", err)
	}
	return m
}

func (c *core) answer(ctx context.Context, conn *wire.Conn, call *wire.Call, files []*os.File) {
	counter, _ := c.verbs.LoadOrStore(string(call.Verb), new(atomic.Int32))
	if n, ok := counter.(*atomic.Int32); ok {
		n.Add(1)
	}
	send := func(f wire.Frame) {
		if err := conn.Send(f); err != nil {
			c.t.Logf("core: send: %v", err)
		}
	}
	if call.Verb != "_blob" {
		var data []byte
		if len(files) > 0 {
			data, _ = io.ReadAll(files[0])
		}
		send(wire.Out{B64: data})
		send(wire.Exit{Code: 0})
		return
	}
	var args struct{ Action, SHA string }
	if err := json.Unmarshal(call.Args, &args); err != nil {
		c.t.Errorf("core: _blob arguments: %v", err)
		return
	}
	m := c.readManifest(ctx, args.SHA)
	switch args.Action {
	case "need":
		c.needs.Add(1)
		missing := []int{}
		seen := map[string]bool{}
		for i, e := range m.Entries {
			d, _ := https.ParseDigest(e.SHA256)
			if e.SHA256 == "" || e.Size == 0 || seen[e.SHA256] || c.store.has(d) {
				continue
			}
			seen[e.SHA256] = true
			missing = append(missing, i)
		}
		if c.need != nil {
			missing = c.need(m)
		}
		body, _ := json.Marshal(map[string]any{"missing": missing})
		send(wire.Exit{Result: body})
	case "assemble":
		n := c.assembly.Add(1)
		if c.beforeAssemble != nil {
			c.beforeAssemble(n, m)
		}
		var listing strings.Builder
		for _, e := range m.Entries {
			if e.SHA256 != "" && e.Size > 0 {
				d, _ := https.ParseDigest(e.SHA256)
				if !c.store.has(d) {
					data, _ := json.Marshal(map[string]string{"blob": "missing"})
					send(wire.Exit{Code: 1, Error: &wire.Error{Code: wire.CodeDenied, Message: "a blob is missing", Data: data}})
					return
				}
			}
			fmt.Fprintf(&listing, "%s %s %d\n", e.Path, e.SHA256, e.Size)
		}
		out := []byte(listing.String())
		d := https.Digest(sha256.Sum256(out))
		if _, err := c.store.Write(ctx, d, int64(len(out)), 0, bytes.NewReader(out)); err != nil && !errors.Is(err, https.ErrBlobRange) {
			c.t.Errorf("core: store the assembly: %v", err)
		}
		body, _ := json.Marshal(map[string]any{"sha": hex.EncodeToString(d[:]), "size": len(out)})
		if c.assembled != nil {
			body = c.assembled()
		}
		send(wire.Exit{Result: body})
	}
}

type rig struct {
	core   *core
	store  *store
	caller *Caller
	url    string
	pin    https.Pin
}

func newRig(t *testing.T, wrap func(http.Handler) http.Handler) *rig {
	t.Helper()
	dir := filepath.Join(t.TempDir(), "tls")
	if err := os.Mkdir(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	id, err := https.LoadIdentity(t.Context(), dir, time.Now())
	if err != nil {
		t.Fatal(err)
	}
	st := &store{blobs: map[https.Digest]*blob{}, dir: t.TempDir()}
	c := &core{t: t, store: st}
	srv, err := https.NewServer(&https.Config{Auth: auth{}, Policy: allow{}, Blobs: st, Core: c, Unpinned: true,
		Log: slog.New(slog.NewTextHandler(io.Discard, nil))})
	if err != nil {
		t.Fatal(err)
	}
	hs := srv.HTTPServer(&id)
	handler := hs.Handler
	if wrap != nil {
		handler = wrap(handler)
	}
	ts := httptest.NewUnstartedServer(handler)
	ts.Config.HTTP2 = hs.HTTP2
	ts.EnableHTTP2 = true
	ts.TLS = https.ServerTLS(&id.Cert)
	ts.StartTLS()
	t.Cleanup(ts.Close)
	t.Cleanup(func() { c.wg.Wait() })
	rc := Resolved{Context: Context{Name: "box", URL: ts.URL, Pin: id.Pin.String(), V: 1}, Token: token}
	caller, err := Dial(&rc, https.Build{Target: "linux-arm64"}, t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	return &rig{core: c, store: st, caller: caller, url: ts.URL, pin: id.Pin}
}

func appTree(t *testing.T) string {
	t.Helper()
	root := filepath.Join(t.TempDir(), "My.app")
	files := map[string]string{
		"Info.plist":      "<plist/>",
		"main.jsbundle":   strings.Repeat("function f(){return 1}\n", 5000),
		"assets/logo.png": strings.Repeat("png", 4000),
		"assets/a.txt":    "a",
		"assets/b.txt":    "b",
	}
	for name, data := range files {
		path := filepath.Join(root, name)
		if err := os.MkdirAll(filepath.Dir(path), 0o750); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(data), 0o644); err != nil { //nolint:gosec // G306: a bundle file is 0644
			t.Fatal(err)
		}
	}
	return root
}

func transferOf(t *testing.T, app string) *callerio.Transfer {
	t.Helper()
	grammar := &schema.Grammar{Arguments: []*schema.Argument{{Name: "app", IOKind: schema.InDir}}}
	raw, _ := json.Marshal(app)
	tr, err := callerio.PrepareRemote(context.Background(), grammar, schema.RawArgs{"app": raw}, "")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(tr.Close)
	return tr
}

func runApp(t *testing.T, r *rig, tr *callerio.Transfer, interrupts <-chan os.Signal) (string, error) {
	t.Helper()
	call := &wire.Call{V: wire.Version, ID: wire.CallID(fmt.Sprint(time.Now().UnixNano())), Verb: "app-test", Args: json.RawMessage(`{}`),
		Reply: wire.ReplyText, Output: wire.OutputJSON, Cwd: "/", Env: map[string]string{}, FDs: tr.Specs}
	var out bytes.Buffer
	exit, err := r.caller.Call(context.Background(), call, tr, local.Streams{Stdout: &out, Stderr: io.Discard}, interrupts, nil)
	if err == nil && exit.Code != 0 {
		err = fmt.Errorf("exit %d", exit.Code)
	}
	return out.String(), err
}

func TestCallerPushesABundleAndRunsTheCall(t *testing.T) {
	r := newRig(t, nil)
	app := appTree(t)
	listing, err := runApp(t, r, transferOf(t, app), nil)
	if err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{"Info.plist ", "assets ", "assets/logo.png ", "main.jsbundle "} {
		if !strings.Contains(listing, want) {
			t.Errorf("the box assembled %q, missing %q", listing, want)
		}
	}
	if r.core.appCalls() != 1 || r.core.needs.Load() != 1 || r.core.assembly.Load() != 1 {
		t.Fatalf("calls: app-test %d, need %d, assemble %d", r.core.appCalls(), r.core.needs.Load(), r.core.assembly.Load())
	}
}

// A JS-only push uploads the changed file and the new manifest, nothing else.
func TestSecondPushSendsOnlyTheChangedFile(t *testing.T) {
	r := newRig(t, nil)
	app := appTree(t)
	if _, err := runApp(t, r, transferOf(t, app), nil); err != nil {
		t.Fatal(err)
	}
	first := r.store.received.Load()
	edited := strings.Repeat("function g(){return 2}\n", 5000)
	if err := os.WriteFile(filepath.Join(app, "main.jsbundle"), []byte(edited), 0o644); err != nil { //nolint:gosec // G306: a bundle file is 0644
		t.Fatal(err)
	}
	listing, err := runApp(t, r, transferOf(t, app), nil)
	if err != nil {
		t.Fatal(err)
	}
	sent := r.store.received.Load() - first
	bundleSize := int64(len(edited))
	if sent < bundleSize || sent > bundleSize+4096 {
		t.Fatalf("the second push sent %d bytes for a %d byte change (manifest and listing included)", sent, bundleSize)
	}
	if !strings.Contains(listing, fmt.Sprintf("%x", sha256.Sum256([]byte(edited)))) {
		t.Fatal("the box assembled the old bundle")
	}
}

// A blob the box loses between need and assemble is sent again; the push starts over once.
func TestPushTreeRetriesALostBlob(t *testing.T) {
	r := newRig(t, nil)
	r.core.beforeAssemble = func(n int32, m manifest) {
		if n == 1 {
			for _, e := range m.Entries {
				if e.Path == "Info.plist" {
					d, _ := https.ParseDigest(e.SHA256)
					r.store.drop(d)
				}
			}
		}
	}
	if _, err := runApp(t, r, transferOf(t, appTree(t)), nil); err != nil {
		t.Fatal(err)
	}
	if r.core.needs.Load() != 2 || r.core.assembly.Load() != 2 {
		t.Fatalf("need %d, assemble %d; want one restart", r.core.needs.Load(), r.core.assembly.Load())
	}
}

func TestPushTreeGivesUpOnABoxThatKeepsLosingBlobs(t *testing.T) {
	r := newRig(t, nil)
	r.core.beforeAssemble = func(_ int32, m manifest) {
		for _, e := range m.Entries {
			if e.Path == "Info.plist" {
				d, _ := https.ParseDigest(e.SHA256)
				r.store.drop(d)
			}
		}
	}
	_, err := runApp(t, r, transferOf(t, appTree(t)), nil)
	if !errors.Is(err, https.ErrBlobMissing) || r.core.assembly.Load() != pushRounds || r.core.appCalls() != 0 {
		t.Fatalf("err %v, %d assemblies, app-test %d", err, r.core.assembly.Load(), r.core.appCalls())
	}
}

// A file whose bytes changed after the manifest named them is refused by the box's digest check and nothing runs.
func TestPushTreeRefusesAFileThatChanged(t *testing.T) {
	r := newRig(t, nil)
	app := appTree(t)
	tr := transferOf(t, app)
	same := []byte(strings.Repeat("function f(){return 9}\n", 5000))                       // the same length as the original
	if err := os.WriteFile(filepath.Join(app, "main.jsbundle"), same, 0o644); err != nil { //nolint:gosec // G306: a bundle file is 0644
		t.Fatal(err)
	}
	_, err := runApp(t, r, tr, nil)
	if !errors.Is(err, https.ErrDigestMismatch) || r.core.appCalls() != 0 || r.core.assembly.Load() != 0 {
		t.Fatalf("err %v, assemblies %d, app-test %d", err, r.core.assembly.Load(), r.core.appCalls())
	}
}

func TestPushTreeRefusesAnEntryThatIsNotAFile(t *testing.T) {
	r := newRig(t, nil)
	r.core.need = func(manifest) []int { return []int{0, 999} } // 0 is a directory
	_, err := runApp(t, r, transferOf(t, appTree(t)), nil)
	if !errors.Is(err, wire.ErrProtocol) || r.core.appCalls() != 0 {
		t.Fatalf("err %v, app-test %d", err, r.core.appCalls())
	}
}

// An assembly answer that is not a digest and a positive size is a protocol failure, and nothing runs.
func TestPushTreeRefusesAMalformedAssembly(t *testing.T) {
	for name, body := range map[string]string{
		"short digest": `{"sha":"abc","size":10}`,
		"zero size":    `{"sha":"` + strings.Repeat("a", 64) + `","size":0}`,
		"huge size":    `{"sha":"` + strings.Repeat("a", 64) + `","size":99999999999}`,
	} {
		r := newRig(t, nil)
		r.core.assembled = func() []byte { return []byte(body) }
		if _, err := runApp(t, r, transferOf(t, appTree(t)), nil); !errors.Is(err, wire.ErrProtocol) || r.core.appCalls() != 0 {
			t.Errorf("%s: %v, app-test %d", name, err, r.core.appCalls())
		}
	}
}

// An interrupt while the bundle is going up ends the call at once and nothing reaches a device.
func TestInterruptDuringAPushStopsBeforeTheCall(t *testing.T) {
	r := newRig(t, func(next http.Handler) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
			if req.Method == http.MethodPut {
				time.Sleep(400 * time.Millisecond)
			}
			next.ServeHTTP(w, req)
		})
	})
	interrupts := make(chan os.Signal, 2)
	go func() { time.Sleep(150 * time.Millisecond); interrupts <- syscall.SIGINT }()
	start := time.Now()
	_, err := runApp(t, r, transferOf(t, appTree(t)), interrupts)
	if !errors.Is(err, local.ErrInterrupted) || time.Since(start) > 3*time.Second || r.core.appCalls() != 0 {
		t.Fatalf("after %v: %v, app-test %d", time.Since(start), err, r.core.appCalls())
	}
}

// A plain file input goes up as a blob and the call reads it.
func TestCallerSendsAFileInput(t *testing.T) {
	r := newRig(t, nil)
	path := filepath.Join(t.TempDir(), "plan.yaml")
	if err := os.WriteFile(path, []byte("steps: []\n"), 0o644); err != nil { //nolint:gosec // G306: a bundle file is 0644
		t.Fatal(err)
	}
	grammar := &schema.Grammar{Arguments: []*schema.Argument{{Name: "plan", IOKind: schema.InFile}}}
	raw, _ := json.Marshal(path)
	tr, err := callerio.PrepareRemote(context.Background(), grammar, schema.RawArgs{"plan": raw}, "")
	if err != nil {
		t.Fatal(err)
	}
	defer tr.Close()
	got, err := runApp(t, r, tr, nil)
	if err != nil || got != "steps: []\n" {
		t.Fatalf("the call read %q: %v", got, err)
	}
	if r.core.needs.Load() != 0 {
		t.Fatal("a file input was sent as a bundle")
	}
}

func TestLoginSavesOnlyAWorkingContext(t *testing.T) {
	r := newRig(t, nil)
	s, _ := newStore(t)
	build := https.Build{Target: "linux-arm64"}
	good := &Context{Name: "box", URL: r.url, Pin: r.pin.String()}
	if err := Login(context.Background(), s, good, "wrong-token", build); !errors.Is(err, https.ErrAuth) {
		t.Fatalf("a wrong token: %v", err)
	}
	other := https.Pin{1}
	start := time.Now()
	if err := Login(context.Background(), s, &Context{Name: "box", URL: r.url, Pin: other.String()}, token, build); !errors.Is(err, https.ErrPin) || time.Since(start) > 2*time.Second {
		t.Fatalf("a wrong pin: %v after %v", err, time.Since(start))
	}
	if list, _, _ := s.List(); len(list) != 0 {
		t.Fatalf("a failed login saved %+v", list)
	}
	if err := Login(context.Background(), s, good, token, build); err != nil {
		t.Fatal(err)
	}
	rc, chosen, err := s.Resolve("")
	if err != nil || !chosen || rc.Token != token || rc.URL != r.url {
		t.Fatalf("after login: %+v, %v", rc, err)
	}
	// The saved context dials the same box.
	if _, err = Dial(&rc, build, ""); err != nil {
		t.Fatal(err)
	}
}

func TestSelfBuildHashesTheRunningBinary(t *testing.T) {
	b, err := SelfBuild()
	if err != nil || b.Digest == (https.Digest{}) || !strings.HasPrefix(string(b.Target), "linux-") {
		t.Fatalf("%+v, %v", b, err)
	}
}

func openDescriptors(t *testing.T) int {
	t.Helper()
	entries, err := os.ReadDir("/proc/self/fd")
	if err != nil {
		t.Fatal(err)
	}
	return len(entries)
}

// A push of many files opens a file only when an upload worker takes it: MaxUploads descriptors, not one per file (a first
// push of 50,000 files would otherwise fail with EMFILE).
func TestPushTreeOpensOnlyAsManyFilesAsItUploads(t *testing.T) {
	r := newRig(t, nil)
	app := filepath.Join(t.TempDir(), "Many.app")
	if err := os.MkdirAll(app, 0o750); err != nil {
		t.Fatal(err)
	}
	for i := range 400 {
		if err := os.WriteFile(filepath.Join(app, fmt.Sprintf("f%03d", i)), fmt.Appendf(nil, "file %d\n", i), 0o644); err != nil { //nolint:gosec // G306: a bundle file is 0644
			t.Fatal(err)
		}
	}
	tr := transferOf(t, app)
	base := openDescriptors(t)
	var most atomic.Int64
	r.store.onWrite = func() {
		entries, err := os.ReadDir("/proc/self/fd")
		if err != nil {
			return
		}
		n := int64(len(entries))
		for old := most.Load(); n > old && !most.CompareAndSwap(old, n); old = most.Load() {
		}
	}
	if _, err := runApp(t, r, tr, nil); err != nil {
		t.Fatal(err)
	}
	if over := int(most.Load()) - base; over > 64 {
		t.Fatalf("the push held %d more descriptors than it started with, for 400 files", over)
	}
	if got := r.store.received.Load(); got < 400*5 {
		t.Fatalf("the box received %d bytes", got)
	}
}

// An unpacked Expo/EAS simulator build goes up as a bundle: frameworks with version links, a resource bundle whose
// _CodeSignature/CodeSignature is an empty file, and a link at the top. Before the fix every push of one failed "the box
// asked for entry N, which is not a file of this bundle", because the box's guard asked for the empty file's blob.
func TestCallerPushesAnExpoShapedBundleWithLinksAndEmptyFiles(t *testing.T) {
	r := newRig(t, nil)
	app := appTree(t)
	fw := filepath.Join(app, "Frameworks", "ExpoFileSystem.framework")
	sig := filepath.Join(fw, "expo-file-system_ExpoFileSystem.bundle", "_CodeSignature")
	if err := os.MkdirAll(filepath.Join(fw, "Versions", "A"), 0o750); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(sig, 0o750); err != nil {
		t.Fatal(err)
	}
	for path, data := range map[string]string{
		filepath.Join(fw, "Versions", "A", "ExpoFileSystem"): strings.Repeat("\xcf\xfa\xed\xfe", 2048),
		filepath.Join(sig, "CodeResources"):                  "<plist/>",
		filepath.Join(sig, "CodeSignature"):                  "",
		filepath.Join(app, "assets", "empty.json"):           "",
	} {
		if err := os.WriteFile(path, []byte(data), 0o644); err != nil { //nolint:gosec // G306: a bundle file is 0644
			t.Fatal(err)
		}
	}
	for link, target := range map[string]string{
		filepath.Join(fw, "Versions", "Current"): "A",
		filepath.Join(fw, "ExpoFileSystem"):      "Versions/Current/ExpoFileSystem",
		filepath.Join(app, "Current.jsbundle"):   "main.jsbundle",
	} {
		if err := os.Symlink(target, link); err != nil {
			t.Fatal(err)
		}
	}
	listing, err := runApp(t, r, transferOf(t, app), nil)
	if err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{
		"Frameworks/ExpoFileSystem.framework/expo-file-system_ExpoFileSystem.bundle/_CodeSignature/CodeSignature ",
		"assets/empty.json ", "Frameworks/ExpoFileSystem.framework/Versions/Current ", "Current.jsbundle ",
	} {
		if !strings.Contains(listing, want) {
			t.Errorf("the box assembled %q, missing %q", listing, want)
		}
	}
	if r.core.appCalls() != 1 || r.core.needs.Load() != 1 || r.core.assembly.Load() != 1 {
		t.Fatalf("calls: app-test %d, need %d, assemble %d", r.core.appCalls(), r.core.needs.Load(), r.core.assembly.Load())
	}
}

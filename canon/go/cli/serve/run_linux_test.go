package serve

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/json"
	"log/slog"
	"net"
	"net/netip"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"frostline/api/https"
	"frostline/api/signedmanifest"
	"frostline/api/wire"
	"frostline/cli/servebox"
)

// kitWithPin writes a kit that pins one client build and returns its path and the digest.
// stubInstaller is the smallest installer serve starts with: one place for the invite.
const stubInstaller = "#!/bin/sh\ninv='" + InviteMarker + "'\n"

func kitWithPin(t *testing.T) (string, https.Digest) {
	t.Helper()
	return kitWith(t, []byte("front"), []byte("front"), []byte(stubInstaller))
}

// kitWith writes a test kit whose pin is the sha256 of pinned, whose linux-arm64 front is the bytes onDisk, and whose
// installer script is script.
func kitWith(t *testing.T, pinned, onDisk, script []byte) (string, https.Digest) {
	t.Helper()
	kit := t.TempDir()
	dir := filepath.Join(kit, "libexec", "frostline-client")
	if err := os.MkdirAll(dir, 0o755); err != nil { //nolint:gosec // a test kit
		t.Fatal(err)
	}
	digest := https.Digest(sha256.Sum256(pinned))
	for name, data := range map[string][]byte{"frostline-linux-arm64": onDisk, InstallScript: script} {
		if err := writeExec(filepath.Join(dir, name), data, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.WriteFile(filepath.Join(dir, "linux-arm64.sha256"), []byte(digest.String()+"\n"), 0o644); err != nil { //nolint:gosec // a test kit
		t.Fatal(err)
	}
	return kit, digest
}

// kitOf writes a test kit with one front per target, each pinned, and script as the installer.
func kitOf(t *testing.T, fronts map[https.Target][]byte, script []byte) string {
	t.Helper()
	kit := t.TempDir()
	dir := filepath.Join(kit, "libexec", "frostline-client")
	if err := os.MkdirAll(dir, 0o755); err != nil { //nolint:gosec // a test kit
		t.Fatal(err)
	}
	files := map[string][]byte{InstallScript: script}
	for target, front := range fronts {
		files["frostline-"+string(target)] = front
		files[string(target)+".sha256"] = []byte(https.Digest(sha256.Sum256(front)).String() + "\n")
	}
	for name, data := range files {
		if err := writeExec(filepath.Join(dir, name), data, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	return kit
}

type running struct {
	// checkPinSet, when set (a string), is the pin set the fake core's check vouches for instead of the one it signed (a kit
	// that changed, or a core that says other things than the builds serve offers).
	checkPinSet atomic.Value
	addr        net.Addr
	cores       chan wire.Call
	stop        context.CancelFunc
	done        chan error
	spent       sync.Map
	dirs        Dirs
	core        string
	pinset      string
	build       https.Build
	seq         uint64
	denyEnroll  atomic.Bool
	pin         https.Pin
}

// redeemed reports whether the fake core spent code.
func (r *running) redeemed(code string) bool {
	_, ok := r.spent.Load(code)
	return ok
}

// enrollAnswer is the fake core's answer to `_enroll check|redeem CODE`.
func (r *running) enrollAnswer(call *wire.Call) wire.Exit {
	var args struct{ Action, Value string }
	_ = json.Unmarshal(call.Args, &args)
	refused := r.denyEnroll.Load() || r.redeemed(args.Value)
	if !refused && args.Action == "redeem" {
		_, refused = r.spent.LoadOrStore(args.Value, true)
	}
	if refused {
		return wire.Exit{Code: 2, Error: &wire.Error{Code: wire.CodeDenied, Message: "the invite code is not valid for this account"}}
	}
	if args.Action == "check" {
		pinset := r.pinset
		if other, _ := r.checkPinSet.Load().(string); other != "" {
			pinset = other
		}
		raw, _ := json.Marshal(map[string]any{"account": "member", "core": r.core, "pinset": pinset, "seq": r.seq})
		return wire.Exit{Code: 0, Result: raw}
	}
	return wire.Exit{Code: 0}
}

// lockedBuffer is a log buffer serve's goroutines write while the test reads it.
type lockedBuffer struct {
	buf strings.Builder
	mu  sync.Mutex
}

func (b *lockedBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.Write(p)
}

// logOnFailure is serve's log, shown when the test fails: "the box could not redeem the invite" (TestInviteStaleClient, 12-07,
// 1 in ~300 checks, not reproduced in five loaded runs) says only that the Enroller failed; serve logs why.
func logOnFailure(t *testing.T) *slog.Logger {
	t.Helper()
	logs := &lockedBuffer{}
	t.Cleanup(func() {
		if t.Failed() {
			logs.mu.Lock()
			defer logs.mu.Unlock()
			t.Logf("serve's log:\n%s", logs.buf.String())
		}
	})
	return slog.New(slog.NewTextHandler(logs, nil))
}

func startRun(t *testing.T) *running {
	t.Helper()
	kit, digest := kitWithPin(t)
	return startRunKit(t, kit, digest)
}

func startRunKit(t *testing.T, kit string, digest https.Digest, change ...func(*Options)) *running {
	t.Helper()
	home := t.TempDir()
	r := &running{dirs: DefaultDirs(home), build: https.Build{Target: "linux-arm64", Digest: digest}, cores: make(chan wire.Call, 8), done: make(chan error, 1)}
	signer := &signedmanifest.Signer{State: t.TempDir(), Kit: kit}
	var err error
	if r.core, err = signer.Fingerprint(); err != nil {
		t.Fatal(err)
	}
	first, err := signer.Signed()
	if err != nil {
		t.Fatal(err)
	}
	r.pinset, r.seq = first.PinSet(), first.Seq
	sock := fakeCore(t, func(conn *wire.Conn, call wire.Call) {
		if call.Verb == "_enroll" && strings.Contains(string(call.Args), `"manifest"`) {
			// The core turns arguments into a command line, which refuses a value that starts with "-" (lab 5 replay).
			if strings.Contains(string(call.Args), `"value":"-`) {
				_ = conn.Send(wire.Exit{Code: 2, Error: &wire.Error{Code: wire.CodeUsage, Message: "value could be read as an option"}})
				return
			}
			m, merr := signer.Signed()
			raw, jerr := json.Marshal(m)
			if merr != nil || jerr != nil {
				_ = conn.Send(wire.Exit{Code: 1, Error: &wire.Error{Code: wire.CodeDeviceFailure, Message: "no manifest"}})
				return
			}
			_ = conn.Send(wire.Accepted{Call: "srv"})
			_ = conn.Send(wire.Exit{Code: 0, Result: raw})
			return
		}
		if call.Verb != "_enroll" {
			r.cores <- call
		} else {
			select { // an install checks its code once per request (the installer, the manifest, each digest, the build)
			case r.cores <- call:
			default: // a test that runs several installs reads none of these: never block the fake core on them
			}
		}
		if call.Verb == "_enroll" {
			answer := r.enrollAnswer(&call)
			if answer.Code != 0 {
				_ = conn.Send(answer)
				return
			}
			_ = conn.Send(wire.Accepted{Call: "srv"})
			_ = conn.Send(answer)
			return
		}
		_ = conn.Send(wire.Accepted{Call: "srv"})
		_ = conn.Send(wire.Exit{Code: 0})
	})
	ready := make(chan struct{})
	opts := Options{Log: logOnFailure(t), Tokens: sqliteBackend, Dirs: r.dirs, CoreSocket: sock, Kit: kit, Listen: servebox.Listen{Addr: netip.MustParseAddrPort("127.0.0.1:0")},
		Ready: func(addr net.Addr, pin https.Pin) { r.addr, r.pin = addr, pin; close(ready) }}
	for _, c := range change {
		c(&opts)
	}
	ctx, cancel := context.WithCancel(context.Background())
	r.stop = cancel
	t.Cleanup(cancel)
	go func() { r.done <- Run(ctx, &opts) }()
	select {
	case <-ready:
	case err := <-r.done:
		t.Fatalf("serve stopped before it listened: %v", err)
	case <-time.After(10 * time.Second):
		t.Fatal("serve did not listen")
	}
	return r
}

func (r *running) client(t *testing.T, build https.Build, scopes ...https.Scope) *https.Client {
	t.Helper()
	secret, _, err := testTokens(r.dirs.Config, time.Now).Create(context.Background(), CreateRequest{Name: https.TokenName("t" + rand.Text()[:8]), Scopes: scopes, TTL: time.Hour})
	if err != nil {
		t.Fatal(err)
	}
	c, err := https.NewClient("https://"+r.addr.String(), r.pin, secret, build, t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	return c
}

// The process: a member's serve, started from nothing, answers a token holder over pinned TLS 1.3, relays the call to the
// core as the member, audits it, refuses a client that is not the kit's, keeps every secret private, and stops on cancel.
func TestRunServesPinnedTLSAndStops(t *testing.T) {
	r := startRun(t)
	drive := r.client(t, r.build, ScopeDrive)
	exit, err := run(drive, e2eCall("tap", ""))
	if err != nil || exit.Code != 0 {
		t.Fatalf("a drive token's tap: %v %+v", err, exit)
	}
	if seen := <-r.cores; seen.Origin != wire.OriginServe || seen.Verb != "tap" {
		t.Fatalf("the core saw origin %q verb %q", seen.Origin, seen.Verb)
	}

	stale := r.client(t, https.Build{Target: "linux-arm64", Digest: https.Digest(sha256.Sum256([]byte("old")))}, ScopeDrive)
	if _, err = run(stale, e2eCall("tap", "")); err == nil {
		t.Fatal("a client that is not the kit's build was served")
	}
	select {
	case seen := <-r.cores:
		t.Fatalf("a refused client reached the core with %q", seen.Verb)
	default:
	}

	for _, p := range []struct {
		path string
		mode os.FileMode
	}{{r.dirs.Config, os.ModeDir | 0o700}, {filepath.Join(r.dirs.Config, "tls"), os.ModeDir | 0o700}, {r.dirs.State, os.ModeDir | 0o700},
		{filepath.Join(r.dirs.Config, "tls", "tls-identity.pem"), 0o600}, {filepath.Join(r.dirs.Config, tokensStore), 0o600},
		{filepath.Join(r.dirs.State, auditFile), 0o600}, {filepath.Join(r.dirs.State, journalFile), 0o600}} {
		info, lerr := os.Lstat(p.path)
		if lerr != nil || info.Mode() != p.mode {
			t.Fatalf("%s: %v %v, want %v", p.path, info, lerr, p.mode)
		}
	}
	data, err := os.ReadFile(filepath.Join(r.dirs.State, auditFile))
	if err != nil || !strings.Contains(string(data), `"verb":"tap"`) {
		t.Fatalf("audit %q: %v", data, err)
	}

	r.stop()
	select {
	case err = <-r.done:
		if err != nil {
			t.Fatalf("a stop is not an error: %v", err)
		}
	case <-time.After(15 * time.Second):
		t.Fatal("serve did not stop")
	}
}

// A secret store that another account could read is refused before serve listens, and nothing is repaired.
func TestRunRefusesNonPrivateStores(t *testing.T) {
	for name, damage := range map[string]func(Dirs) string{
		"the token directory":   func(d Dirs) string { return d.Config },
		"the TLS key directory": func(d Dirs) string { return d.tlsDir() },
		"the state directory":   func(d Dirs) string { return d.State },
	} {
		t.Run(name, func(t *testing.T) {
			home := t.TempDir()
			dirs := DefaultDirs(home)
			if err := dirs.Ensure(); err != nil {
				t.Fatal(err)
			}
			path := damage(dirs)
			if err := os.Chmod(path, 0o750); err != nil { //nolint:gosec // the test makes it readable on purpose
				t.Fatal(err)
			}
			kit, _ := kitWithPin(t)
			err := Run(context.Background(), &Options{Log: Discard(), Tokens: sqliteBackend, Dirs: dirs, CoreSocket: "/nonexistent", Kit: kit,
				Listen: servebox.Listen{Addr: netip.MustParseAddrPort("127.0.0.1:0")}})
			if err == nil || !strings.Contains(err.Error(), path) {
				t.Fatalf("serve started on a %s that is not private: %v", name, err)
			}
			if info, _ := os.Lstat(path); info.Mode().Perm() != 0o750 {
				t.Fatalf("serve repaired %s to %v", path, info.Mode())
			}
		})
	}
}

// A kit that pins no build, or pins one badly, stops serve before it listens: it never trusts fewer builds silently.
func TestRunRefusesAKitWithoutPins(t *testing.T) {
	empty := t.TempDir()
	bad := t.TempDir()
	dir := filepath.Join(bad, "libexec", "frostline-client")
	if err := os.MkdirAll(dir, 0o755); err != nil { //nolint:gosec // a test kit
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "linux-arm64.sha256"), []byte("not a digest\n"), 0o644); err != nil { //nolint:gosec // a test kit
		t.Fatal(err)
	}
	for _, kit := range []string{empty, bad} {
		if _, err := LoadBuilds(kit); err == nil {
			t.Fatalf("builds loaded from %s", kit)
		}
	}
	if kit, digest := kitWithPin(t); kit == "" {
		t.Fatal("no kit")
	} else if builds, err := LoadBuilds(kit); err != nil || builds["linux-arm64"] != digest || len(builds) != 1 {
		t.Fatalf("builds %v: %v", builds, err)
	}
}

// The announce line carries the pin a client needs; a second serve on the same address fails cleanly instead of replacing
// the first.
func TestRunSecondServeOnTheSamePortFails(t *testing.T) {
	r := startRun(t)
	port := r.addr.(*net.TCPAddr).AddrPort() //nolint:forcetypeassert // a TCP listener
	kit, _ := kitWithPin(t)
	other := DefaultDirs(t.TempDir())
	err := Run(context.Background(), &Options{Log: Discard(), Tokens: sqliteBackend, Dirs: other, CoreSocket: "/nonexistent", Kit: kit, Listen: servebox.Listen{Addr: port}})
	if err == nil || !strings.Contains(err.Error(), "listen") {
		t.Fatalf("a second serve on %s: %v", port, err)
	}
}

// Run warns before it listens on an address that can be reachable from past the private network (a cloud VM's NIC address is
// the target of the public address's 1:1 NAT), and says nothing for loopback. The serve command's log is its stderr: the
// terminal in the foreground, the journal under the unit.
func TestRunWarnsAboutAPrivateListenAddress(t *testing.T) {
	kit, _ := kitWithPin(t)
	for addr, want := range map[string]string{"10.255.255.254:7400": "level=WARN msg=\"serve listens on the private address 10.255.255.254", "127.0.0.1:0": ""} {
		var log bytes.Buffer
		ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
		err := Run(ctx, &Options{Log: slog.New(slog.NewTextHandler(&log, nil)), Tokens: sqliteBackend, Dirs: DefaultDirs(t.TempDir()), CoreSocket: "/nonexistent",
			Kit: kit, Listen: servebox.Listen{Addr: netip.MustParseAddrPort(addr)}, Ready: func(net.Addr, https.Pin) { cancel() }})
		cancel()
		if want != "" && err == nil {
			t.Logf("%s: this box has the address; serve ran", addr)
		}
		if got := log.String(); (want == "") == strings.Contains(got, "WARN") || !strings.Contains(got, want) {
			t.Errorf("%s: log %q, want %q", addr, got, want)
		}
	}
}

// The mcp pipe is wired into the running serve: an admin token's `mcp` call runs the kit's front as the member and never
// reaches the core as an ordinary call (lab 5 replay: with no pipe registered it was "not available through the Frostline
// service yet" and a laptop's `frostline mcp` could never start).
func TestRunServesTheMCPPipe(t *testing.T) {
	dir, err := os.MkdirTemp("/tmp", "runmcp")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	mark := filepath.Join(dir, "front-ran")
	front := filepath.Join(dir, "front")
	if err = writeExec(front, []byte("#!/bin/sh\ntouch "+mark+"\nexit 0\n"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err = os.Mkdir(filepath.Join(dir, "frostline"), 0o700); err != nil {
		t.Fatal(err)
	}
	broker := &MCPBroker{Front: front, Dir: dir, Cgroup: peerCgroup(os.Getpid()), Env: []string{"PATH=/usr/bin:/bin"}}
	listener, err := net.ListenUnix("unix", &net.UnixAddr{Name: MCPSocket(dir), Net: "unix"})
	if err != nil {
		t.Fatal(err)
	}
	ctx, stop := context.WithCancel(context.Background())
	served := make(chan struct{})
	go func() { _ = broker.Serve(ctx, listener); close(served) }()
	t.Cleanup(func() { stop(); <-served })
	kit, digest := kitWith(t, []byte("#!/bin/sh\n"), []byte("#!/bin/sh\n"), []byte(stubInstaller))
	r := startRunKit(t, kit, digest, func(o *Options) { o.Runtime = dir })
	admin := r.client(t, r.build, ScopeAdmin)
	call := e2eCall("mcp", "")
	_, _ = run(admin, call)
	if _, err = os.Stat(mark); err != nil {
		t.Fatalf("the front was not run by the MCP broker: %v", err)
	}
	// The broker's state folder (where its sessions live, apart from serve's audit log) exists and is private to the member
	// (REVIEW-1712 N3).
	want := r.dirs.MCP()
	if info, serr := os.Stat(want); serr != nil || !info.IsDir() || info.Mode().Perm() != 0o700 {
		t.Fatalf("the MCP folder: %v, %v", info, serr)
	}
	select {
	case seen := <-r.cores:
		t.Fatalf("the mcp call reached the core as %q", seen.Verb)
	default:
	}
}

package main

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"encoding/hex"
	"encoding/json"
	"errors"
	"go/ast"
	"go/parser"
	"go/token"
	"io"
	"io/fs"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/api/https"
	"frostline/api/signedmanifest"
	"frostline/api/wire"
	"frostline/cli/callerio"
	"frostline/cli/local"
	"frostline/cli/remote"
)

const loginToken = "tok-abc123"

type emptyStore struct{}

func (emptyStore) Stat(context.Context, https.Digest) (https.BlobState, error) {
	return https.BlobState{}, nil
}
func (emptyStore) Write(context.Context, https.Digest, int64, int64, io.Reader) (https.BlobState, error) {
	return https.BlobState{}, https.ErrBlobRange
}
func (emptyStore) Open(context.Context, https.Digest) (*os.File, error) {
	return nil, https.ErrBlobMissing
}

type oneToken struct{}

func (oneToken) Authenticate(_ context.Context, t string) (https.Grant, error) {
	if t != loginToken {
		return https.Grant{}, https.ErrAuth
	}
	return https.Grant{Name: "t", Scopes: []https.Scope{"admin"}}, nil
}

type openPolicy struct{}

func (openPolicy) Admit(context.Context, https.Grant, *wire.Call) error { return nil }

type noCore struct{}

func (noCore) Dial(context.Context) (*wire.Conn, error) { return nil, os.ErrInvalid }

// aBox is a serve that knows one token and nothing else; enough for a login.
func aBox(t *testing.T) (url, pin string) { return aBoxWith(t, nil) }

// oneInvite redeems the one code "K7Q29XPM" for loginToken.
type oneInvite struct{}

func (oneInvite) Check(_ context.Context, code string) (https.InviteAnchors, error) {
	if code != "K7Q29XPM" {
		return https.InviteAnchors{}, https.ErrEnrollCode
	}
	return https.InviteAnchors{}, nil
}

func (oneInvite) Enroll(_ context.Context, code string) (https.Enrollment, error) {
	if code != "K7Q29XPM" {
		return https.Enrollment{}, https.ErrEnrollCode
	}
	return https.Enrollment{Token: loginToken, Name: "laptop-1", Scopes: []string{"drive"}, Expires: time.Now().Add(time.Hour).Unix()}, nil
}

// signedKit is a ClientKit whose manifest the test's core key signs.
type signedKit struct {
	key ed25519.PrivateKey
}

func (signedKit) Installer(*https.InstallInvite) ([]byte, error) { return []byte("#!/bin/sh\n"), nil }
func (k signedKit) Manifest(context.Context) ([]byte, error) {
	return json.Marshal(signedmanifest.SignManifest(k.key, 1, map[string]string{"linux-arm64": strings.Repeat("a", 64)}))
}
func (signedKit) Open(https.Target) (io.ReadSeekCloser, error) { return nil, https.ErrNoClientBuild }

// loginCore is the fingerprint of the key the test box signs its manifest with.
var loginCoreKey = ed25519.NewKeyFromSeed(bytes.Repeat([]byte{9}, ed25519.SeedSize))

func loginCore() string {
	pub, _ := loginCoreKey.Public().(ed25519.PublicKey)
	return signedmanifest.KeyFingerprint(pub)
}

func loginDigest() https.Digest {
	var d https.Digest
	for i := range d {
		d[i] = 0xaa
	}
	return d
}

func aBoxWith(t *testing.T, enroller https.Enroller) (url, pin string) {
	t.Helper()
	dir := filepath.Join(t.TempDir(), "tls")
	if err := os.Mkdir(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	id, err := https.LoadIdentity(t.Context(), dir, time.Now())
	if err != nil {
		t.Fatal(err)
	}
	srv, err := https.NewServer(&https.Config{Auth: oneToken{}, Policy: openPolicy{}, Blobs: emptyStore{}, Core: noCore{}, Unpinned: true, Enroller: enroller, ClientKit: signedKit{key: loginCoreKey}, Pin: id.Pin, Builds: map[https.Target]https.Digest{"linux-arm64": loginDigest()},
		Log: slog.New(slog.NewTextHandler(io.Discard, nil))})
	if err != nil {
		t.Fatal(err)
	}
	hs := srv.HTTPServer(&id)
	ts := httptest.NewUnstartedServer(hs.Handler)
	ts.Config.HTTP2 = hs.HTTP2
	ts.EnableHTTP2 = true
	ts.TLS = https.ServerTLS(&id.Cert)
	ts.StartTLS()
	t.Cleanup(ts.Close)
	return ts.URL, id.Pin.String()
}

type recorded struct {
	call    wire.Call
	bundles int
	n       int
}

type fakeRemote struct {
	err    error
	got    *recorded
	parked *wire.Artifact
	exit   wire.Exit
}

func (f *fakeRemote) Call(ctx context.Context, call *wire.Call, t *callerio.Transfer, streams local.Streams, _ <-chan os.Signal, sink local.ArtifactSink) (wire.Exit, error) {
	f.got.n++
	f.got.call = *call
	for _, b := range t.Bundles {
		if b != nil {
			f.got.bundles++
		}
	}
	_, _ = io.WriteString(streams.Stdout, "ran on the box\n")
	if f.parked != nil {
		file, err := os.CreateTemp("", "parked")
		if err != nil {
			return f.exit, err
		}
		defer func() { _ = file.Close(); _ = os.Remove(file.Name()) }()
		if err = sink(ctx, *f.parked, file); err != nil {
			return f.exit, &https.OutputError{Exit: f.exit, Err: err}
		}
	}
	return f.exit, f.err
}

type rig struct {
	app    *frontend
	stdout *bytes.Buffer
	stderr *bytes.Buffer
	got    *recorded
	local  *int
	conf   string
}

func newRig(t *testing.T, stdin string) *rig {
	t.Helper()
	conf := filepath.Join(t.TempDir(), "cfg")
	r := &rig{stdout: &bytes.Buffer{}, stderr: &bytes.Buffer{}, got: &recorded{}, conf: conf, local: new(int)}
	absent := filepath.Join(t.TempDir(), "absent.sock")
	r.app = &frontend{stdin: strings.NewReader(stdin), stdout: r.stdout, stderr: r.stderr, getenv: func(k string) string {
		if k == "FROSTLINE_OUTPUT" {
			return "human"
		}
		return ""
	},
		lookupEnv: func(string) (string, bool) { return "", false }, uid: func() int { return 1000 }, client: local.Client{Socket: absent},
		confDir:   func() (string, error) { return conf, nil },
		selfBuild: func() (https.Build, error) { return https.Build{Target: "linux-arm64"}, nil },
		dial: func(remote.Resolved) (remoteCaller, error) {
			return &fakeRemote{got: r.got}, nil
		},
		legacy: func(string, []string) int { *r.local++; return 99 },
		exec:   func(string, []string, []string) int { *r.local++; return 98 },
	}
	return r
}

func (r *rig) run(t *testing.T, args ...string) int {
	t.Helper()
	r.stdout.Reset()
	r.stderr.Reset()
	return r.app.run(t.Context(), args)
}

func (r *rig) save(t *testing.T, name, device string) {
	t.Helper()
	store, err := remote.OpenStore(r.conf, true)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()
	if err = store.Save(&remote.Context{Name: name, URL: "https://box.example:7401", Pin: https.Pin{7}.String(), Device: device}, loginToken); err != nil {
		t.Fatal(err)
	}
}

// An invite in an older format is not read as a box address: the answer says what to ask the admin for.
func TestLoginSaysAnOlderInviteIsOld(t *testing.T) {
	r := newRig(t, "")
	old := "flinv2:h:7401:" + strings.Repeat("ab", 32) + ":" + loginCore() + ":" + strings.Repeat("12", 32) + ":AAAAAAAAAAAAAAAAAAAAAA"
	if code := r.run(t, "login", old); code == 0 || !strings.Contains(r.stderr.String(), "ask your admin for a new invite") {
		t.Fatalf("code %d: %s %s", code, r.stdout, r.stderr)
	}
}

// An invite logs in without a token or a pin: the invite carries the key pin and the one-time code, and the context it saves
// holds the token the box issued, never printed.
func TestLoginByInviteRedeemsAndSavesAContext(t *testing.T) {
	url, pin := aBoxWith(t, oneInvite{})
	hostport := strings.TrimPrefix(url, "https://")
	host, port, _ := net.SplitHostPort(hostport)
	p, err := https.ParsePin(pin)
	if err != nil {
		t.Fatal(err)
	}
	invite := "flinv4:" + host + ":" + port + ":" + hex.EncodeToString(p[:]) + ":" + loginCore() + ":" + strings.Repeat("12", 32) + ":1:"
	r := newRig(t, "")
	if code := r.run(t, "login", invite+"wrong-code-wrong-code-xx", "--name", "box"); code == 0 {
		t.Fatalf("a wrong code logged in: %s", r.stdout)
	}
	r = newRig(t, "")
	if code := r.run(t, "login", invite+"K7Q29XPM", "--name", "box", "--json"); code != 0 {
		t.Fatalf("login: %d %s %s", code, r.stdout, r.stderr)
	}
	if strings.Contains(r.stdout.String()+r.stderr.String(), loginToken) {
		t.Fatal("login printed the token")
	}
	store, err := remote.OpenStore(r.conf, false)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()
	if rc, _, rerr := store.Resolve(""); rerr != nil || rc.Name != "box" || rc.Token != loginToken || rc.Pin != pin {
		t.Fatalf("saved: %+v, %v", rc, rerr)
	}
	// an invite whose core key is not the box's saves nothing
	swapped := strings.Replace(invite, loginCore(), strings.Repeat("0", 64), 1)
	r = newRig(t, "")
	if code := r.run(t, "login", swapped+"K7Q29XPM", "--name", "swapped"); code == 0 || !strings.Contains(r.stdout.String()+r.stderr.String(), "does not verify") {
		t.Fatalf("a swapped core key logged in: %d %s %s", code, r.stdout, r.stderr)
	}
	if st, serr := remote.OpenStore(r.conf, false); serr == nil {
		if got, gerr := st.Get("swapped"); gerr == nil && got != nil {
			t.Fatal("a context was saved for a swapped core key")
		}
		st.Close()
	}
	if code := r.run(t, "login", invite+"K7Q29XPM", "--pin", pin); code == 0 {
		t.Fatal("an invite with --pin was accepted")
	}
}

// `login -` takes the invite from stdin (the installer's way, so the code is never in argv) and logs in as the argument
// would; stdin without an invite is refused.
func TestLoginByInviteOnStdin(t *testing.T) {
	url, pin := aBoxWith(t, oneInvite{})
	host, port, _ := net.SplitHostPort(strings.TrimPrefix(url, "https://"))
	p, err := https.ParsePin(pin)
	if err != nil {
		t.Fatal(err)
	}
	invite := "flinv4:" + host + ":" + port + ":" + hex.EncodeToString(p[:]) + ":" + loginCore() + ":" + strings.Repeat("12", 32) + ":1:K7Q29XPM"
	r := newRig(t, "not an invite\n")
	if code := r.run(t, "login", "-", "--name", "box"); code == 0 || !strings.Contains(r.stderr.String(), "reads the invite from stdin") {
		t.Fatalf("stdin without an invite: %d %s %s", code, r.stdout, r.stderr)
	}
	r = newRig(t, invite+"\n")
	if code := r.run(t, "login", "-", "--name", "box"); code != 0 {
		t.Fatalf("login -: %d %s %s", code, r.stdout, r.stderr)
	}
	store, err := remote.OpenStore(r.conf, false)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()
	if rc, _, rerr := store.Resolve(""); rerr != nil || rc.Name != "box" || rc.Token != loginToken || rc.Pin != pin {
		t.Fatalf("saved: %+v, %v", rc, rerr)
	}
}

// --address says where this machine reaches the box when the invite's own address does not work from here (an ssh tunnel).
// It moves the connection only: a server with another key is refused before the code is sent, and the invite stays good.
func TestLoginByInviteAtAnotherAddress(t *testing.T) {
	url, pin := aBoxWith(t, oneInvite{})
	hostport := strings.TrimPrefix(url, "https://")
	p, err := https.ParsePin(pin)
	if err != nil {
		t.Fatal(err)
	}
	// the invite names an address that reaches nothing from here
	invite := "flinv4:box.invalid:7401:" + hex.EncodeToString(p[:]) + ":" + loginCore() + ":" + strings.Repeat("12", 32) + ":1:K7Q29XPM"
	other := httptest.NewUnstartedServer(http.HandlerFunc(func(_ http.ResponseWriter, r *http.Request) {
		t.Errorf("a server without the pinned key got %s %s", r.Method, r.URL.Path)
	}))
	other.EnableHTTP2 = true
	other.StartTLS()
	defer other.Close()
	r := newRig(t, "")
	if code := r.run(t, "login", invite, "--address", strings.TrimPrefix(other.URL, "https://"), "--name", "box"); code == 0 {
		t.Fatalf("another server's key was accepted: %s", r.stdout)
	}
	if text := r.stdout.String() + r.stderr.String(); !strings.Contains(text, "pin") {
		t.Fatalf("refused for something else than its key: %s", text)
	}
	for _, bad := range []string{"", "127.0.0.1", "127.0.0.1:0", "127.0.0.1:70000", "user@host:7401", "host/path:7401", "127.0.0.1:7401?x"} {
		r = newRig(t, "")
		if code := r.run(t, "login", invite, "--address", bad); code != 2 || !strings.Contains(r.stdout.String()+r.stderr.String(), "--address is HOST:PORT") {
			t.Fatalf("%q: %d %s %s", bad, code, r.stdout, r.stderr)
		}
	}
	for _, argv := range [][]string{{"login", invite, "--address", hostport, "--name", "box"}, {"login", invite, "--address=" + hostport, "--name", "box"}} {
		r = newRig(t, "")
		if code := r.run(t, argv...); code != 0 {
			t.Fatalf("login: %d %s %s", code, r.stdout, r.stderr)
		}
		store, serr := remote.OpenStore(r.conf, false)
		if serr != nil {
			t.Fatal(serr)
		}
		rc, _, rerr := store.Resolve("")
		store.Close()
		if rerr != nil || rc.URL != url || rc.Pin != pin || rc.Token != loginToken {
			t.Fatalf("saved: %+v, %v", rc, rerr)
		}
	}
}

func TestLoginSavesAContextFromAPipedToken(t *testing.T) {
	url, pin := aBox(t)
	r := newRig(t, loginToken+"\n")
	if code := r.run(t, "login", url, "--pin", pin, "--name", "box", "--default-device", "d1", "--json"); code != 0 {
		t.Fatalf("login: %d %s %s", code, r.stdout, r.stderr)
	}
	if strings.Contains(r.stdout.String()+r.stderr.String(), loginToken) {
		t.Fatal("login printed the token")
	}
	store, err := remote.OpenStore(r.conf, false)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()
	rc, chosen, err := store.Resolve("")
	if err != nil || !chosen || rc.Name != "box" || rc.Device != "d1" || rc.Token != loginToken {
		t.Fatalf("saved: %+v, %v", rc, err)
	}
	if code := r.run(t, "context", "ls", "--json"); code != 0 {
		t.Fatalf("ls: %d %s", code, r.stderr)
	}
	var ls struct {
		Current  string       `json:"current"`
		Contexts []contextRow `json:"contexts"`
	}
	if err = json.Unmarshal(r.stdout.Bytes(), &ls); err != nil || ls.Current != "box" || len(ls.Contexts) != 1 || !ls.Contexts[0].Current {
		t.Fatalf("ls: %s (%v)", r.stdout, err)
	}
	if strings.Contains(r.stdout.String(), loginToken) {
		t.Fatal("context ls printed the token")
	}
}

func TestLoginReadsATokenFile(t *testing.T) {
	url, pin := aBox(t)
	file := filepath.Join(t.TempDir(), "token")
	if err := os.WriteFile(file, []byte(loginToken+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	r := newRig(t, "")
	if code := r.run(t, "login", url, "--pin="+pin, "--token-file", file); code != 0 {
		t.Fatalf("login: %d %s %s", code, r.stdout, r.stderr)
	}
	if code := r.run(t, "context", "ls"); code != 0 || !strings.Contains(r.stdout.String(), "* 127.0.0.1") {
		t.Fatalf("ls (the host names the context): %d %s", code, r.stdout)
	}
}

func TestLoginRefusals(t *testing.T) {
	url, pin := aBox(t)
	for name, tc := range map[string]struct {
		stdin string
		args  []string
		uid   int
	}{
		"no pin":              {loginToken, []string{"login", url}, 1000},
		"no address":          {loginToken, []string{"login", "--pin", pin}, 1000},
		"no token":            {"", []string{"login", url, "--pin", pin}, 1000},
		"a bad token":         {"nope", []string{"login", url, "--pin", pin}, 1000},
		"a token with spaces": {"two words", []string{"login", url, "--pin", pin}, 1000},
		"an extra argument":   {loginToken, []string{"login", url, "extra", "--pin", pin}, 1000},
		"an unknown flag":     {loginToken, []string{"login", url, "--pin", pin, "--insecure"}, 1000},
		"http":                {loginToken, []string{"login", "http://127.0.0.1:1", "--pin", pin, "--name", "x"}, 1000},
		"as root":             {loginToken, []string{"login", url, "--pin", pin}, 0},
	} {
		r := newRig(t, tc.stdin)
		r.app.uid = func() int { return tc.uid }
		if code := r.run(t, append(tc.args, "--json")...); code == 0 {
			t.Errorf("%s: logged in", name)
		}
		if store, err := remote.OpenStore(r.conf, false); err == nil {
			if list, _, _ := store.List(); len(list) != 0 {
				t.Errorf("%s: saved %+v", name, list)
			}
			store.Close()
		}
	}
}

func TestLoginWithTheWrongTokenOrPinSavesNothing(t *testing.T) {
	url, pin := aBox(t)
	r := newRig(t, "not-the-token\n")
	if code := r.run(t, "login", url, "--pin", pin, "--json"); code != 2 || !strings.Contains(r.stdout.String(), `"permission"`) {
		t.Fatalf("wrong token: %d %s", code, r.stdout)
	}
	r = newRig(t, loginToken+"\n")
	if code := r.run(t, "login", url, "--pin", https.Pin{9}.String(), "--json"); code != 2 || !strings.Contains(r.stdout.String(), "pin") {
		t.Fatalf("wrong pin: %d %s", code, r.stdout)
	}
	if store, err := remote.OpenStore(r.conf, false); err == nil {
		defer store.Close()
		if list, _, _ := store.List(); len(list) != 0 {
			t.Fatalf("saved %+v", list)
		}
	}
}

func TestContextVerbs(t *testing.T) {
	r := newRig(t, "")
	if code := r.run(t, "context", "ls"); code != 0 || !strings.Contains(r.stdout.String(), "No boxes") {
		t.Fatalf("empty ls: %d %s", code, r.stdout)
	}
	r.save(t, "one", "")
	r.save(t, "two", "")
	if code := r.run(t, "context", "use", "two"); code != 0 {
		t.Fatalf("use: %d %s", code, r.stderr)
	}
	if code := r.run(t, "context", "ls"); code != 0 || !strings.Contains(r.stdout.String(), "* two") || !strings.Contains(r.stdout.String(), "  one") {
		t.Fatalf("ls: %d %s", code, r.stdout)
	}
	for _, bad := range [][]string{{"context"}, {"context", "use"}, {"context", "use", "x", "y"}, {"context", "ls", "x"}, {"context", "rm", "ghost"}, {"context", "use", "ghost"}, {"context", "frobnicate", "x"}} {
		if code := r.run(t, bad...); code != 2 {
			t.Errorf("%v: status %d", bad, code)
		}
	}
	if code := r.run(t, "context", "rm", "two"); code != 0 {
		t.Fatalf("rm: %d", code)
	}
	if code := r.run(t, "context", "ls", "--json"); code != 0 || !strings.Contains(r.stdout.String(), `"current":""`) {
		t.Fatalf("after rm: %d %s", code, r.stdout)
	}
}

// With a context a core verb goes to the box through the remote caller: no local socket, a neutral cwd, the context's
// default device, and a directory argument as a bundle.
func TestACoreVerbRunsThroughTheContext(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "d1")
	app := filepath.Join(t.TempDir(), "My.app")
	if err := os.MkdirAll(app, 0o755); err != nil { //nolint:gosec // G301: a bundle directory is 0755
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(app, "Info.plist"), []byte("<plist/>"), 0o644); err != nil { //nolint:gosec // G306: a bundle file is 0644
		t.Fatal(err)
	}
	if code := r.run(t, "app", "add", app); code != 0 {
		t.Fatalf("add: %d %s %s", code, r.stdout, r.stderr)
	}
	call := r.got.call
	if r.got.n != 1 || call.Verb != "app add" || call.Cwd != "/" || call.Device != "d1" || r.got.bundles != 1 || *r.local != 0 {
		t.Fatalf("calls %d verb %q cwd %q device %q bundles %d local %d", r.got.n, call.Verb, call.Cwd, call.Device, r.got.bundles, *r.local)
	}
	if !strings.Contains(r.stdout.String(), "ran on the box") {
		t.Fatalf("stdout %q", r.stdout)
	}
	// An explicit device wins over the context's.
	if code := r.run(t, "tap", "--device", "d2", "1", "2"); code != 0 || r.got.call.Device != "d2" {
		t.Fatalf("tap: %d device %q (%s)", code, r.got.call.Device, r.stderr)
	}
}

func TestContextSelection(t *testing.T) {
	var picked []string
	r := newRig(t, "")
	r.save(t, "one", "")
	r.save(t, "two", "")
	r.app.dial = func(rc remote.Resolved) (remoteCaller, error) {
		picked = append(picked, rc.Name)
		return &fakeRemote{got: r.got}, nil
	}
	if code := r.run(t, "tap", "1", "2"); code != 0 {
		t.Fatalf("current: %d %s", code, r.stderr)
	}
	if code := r.run(t, "--context", "two", "tap", "1", "2"); code != 0 {
		t.Fatalf("flag: %d %s", code, r.stderr)
	}
	if code := r.run(t, "--context=two", "tap", "1", "2"); code != 0 {
		t.Fatalf("inline flag: %d %s", code, r.stderr)
	}
	r.app.getenv = func(k string) string {
		if k == "FROSTLINE_CONTEXT" {
			return "two"
		}
		return ""
	}
	if code := r.run(t, "tap", "1", "2"); code != 0 {
		t.Fatalf("env: %d %s", code, r.stderr)
	}
	if code := r.run(t, "--context", "one", "tap", "1", "2"); code != 0 { // the flag beats the environment
		t.Fatalf("flag over env: %d %s", code, r.stderr)
	}
	if got := strings.Join(picked, " "); got != "one two two two one" {
		t.Fatalf("contexts used: %s", got)
	}
	for _, bad := range [][]string{{"--context", "ghost", "tap", "1", "2"}, {"--context"}} {
		if code := r.run(t, bad...); code != 2 {
			t.Errorf("%v: status %d", bad, code)
		}
	}
}

// What still runs on the box, or in a local extension, is refused with a typed error and runs nothing locally.
func TestARemoteContextRefusesWhatDoesNotRunThroughIt(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "")
	for _, argv := range [][]string{{"serve"}, {"setup"}, {"xyzzy"}} {
		if code := r.run(t, append(argv, "--json")...); code != 2 || !strings.Contains(r.stdout.String(), "is box-only") || !strings.Contains(r.stdout.String(), `"hint":"run the same command in a shell on box.example"`) {
			t.Errorf("%v: status %d, stdout %s", argv, code, r.stdout)
		}
	}
	if r.got.n != 0 || *r.local != 0 {
		t.Fatalf("a refused command ran: %d remote, %d local", r.got.n, *r.local)
	}
}

// A word that is no verb is a typo, not a box-only command: nothing sends a person to ssh to run `stauts` there.
func TestAMistypedVerbThroughAContextSaysWhatWasMeant(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "")
	code := r.run(t, "stauts", "--json")
	out := r.stdout.String() + r.stderr.String()
	if code != 2 || !strings.Contains(out, "no verb 'stauts'") || !strings.Contains(out, "status") || strings.Contains(out, "box-only") || strings.Contains(out, "ssh ") {
		t.Fatalf("status %d: %s", code, out)
	}
	if r.got.n != 0 || *r.local != 0 {
		t.Fatalf("a mistyped verb ran: %d remote, %d local", r.got.n, *r.local)
	}
}

// A box that cannot be reached is said in words, with what to check, not as a Go transport error.
func TestAnUnreachableBoxSaysWhatToCheck(t *testing.T) {
	r := newRig(t, "")
	var lc net.ListenConfig
	ln, err := lc.Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	address := ln.Addr().String()
	_ = ln.Close()
	store, err := remote.OpenStore(r.conf, true)
	if err != nil {
		t.Fatal(err)
	}
	err = store.Save(&remote.Context{Name: "one", URL: "https://" + address, Pin: https.Pin{7}.String()}, loginToken)
	store.Close()
	if err != nil {
		t.Fatal(err)
	}
	r.app.dial = nil // the real client
	code := r.run(t, "tap", "1", "2", "--json")
	out := r.stdout.String()
	for _, want := range []string{`"error":"unreachable"`, "cannot reach the box at " + address, "so nothing ran", "VPN or tailnet"} {
		if code != 1 || !strings.Contains(out, want) {
			t.Fatalf("status %d, want %q: %s%s", code, want, out, r.stderr)
		}
	}
}

// forward's stream and read actions go to the box as one call each; the call names the action and carries the typed options,
// and the laptop never sends a path or a command of its own.
func TestAForwardRunsThroughAContext(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "d1")
	for _, c := range []struct {
		want string
		argv []string
	}{
		{`"action":"status"`, []string{"net", "status"}},
		{`"id":"rn-8081"`, []string{"_forward-agent", "--id", "rn-8081", "--port", "8081"}},
	} {
		if code := r.run(t, c.argv...); code != 0 {
			t.Fatalf("%v: %d %s", c.argv, code, r.stderr)
		}
		if (r.got.call.Verb != "net" && r.got.call.Verb != "_forward-agent") || r.got.call.Device != "d1" || !strings.Contains(string(r.got.call.Args), c.want) ||
			r.got.call.Cwd != "/" || len(r.got.call.FDs) != 0 {
			t.Errorf("%v: sent %+v", c.argv, r.got.call)
		}
	}
	if r.got.n != 2 || *r.local != 0 {
		t.Fatalf("%d remote, %d local calls", r.got.n, *r.local)
	}
}

// Without a context every command still goes to the local core, as before.
func TestNoContextMeansTheLocalCore(t *testing.T) {
	r := newRig(t, "")
	code := r.run(t, "look")
	if code == 0 || r.got.n != 0 {
		t.Fatalf("look with no core socket: status %d, remote calls %d", code, r.got.n)
	}
	if out := r.stderr.String() + r.stdout.String(); !strings.Contains(out, "connect to Frostline core") {
		t.Fatalf("output %q", out)
	}
}

// A context file with loose permissions stops the command before any call is made.
func TestALooseContextFileStopsTheCall(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "")
	if err := os.Chmod(filepath.Join(r.conf, "contexts", "one.token"), 0o644); err != nil { //nolint:gosec // G302: the refusal under test
		t.Fatal(err)
	}
	if code := r.run(t, "tap", "1", "2"); code == 0 || r.got.n != 0 {
		t.Fatalf("status %d, remote calls %d", code, r.got.n)
	}
	_ = syscall.Getpid()
}

// The names of the flags a front takes before the verb are the front's; after the verb a --context is the verb's own.
func TestTakeContextOnlyTakesFrontFlags(t *testing.T) {
	for _, c := range []struct {
		name string
		ctx  string
		argv []string
		want []string
		ok   bool
	}{
		{name: "leading", argv: []string{"--context", "one", "tap", "1", "2"}, want: []string{"tap", "1", "2"}, ctx: "one", ok: true},
		{name: "inline", argv: []string{"--context=one", "tap"}, want: []string{"tap"}, ctx: "one", ok: true},
		{name: "after other front flags", argv: []string{"--json", "--device", "d1", "--context", "one", "tap"}, want: []string{"--json", "--device", "d1", "tap"}, ctx: "one", ok: true},
		{name: "typed text", argv: []string{"type", "--context=one"}, want: []string{"type", "--context=one"}, ctx: "", ok: true},
		{name: "typed text with a space", argv: []string{"type", "--context", "one"}, want: []string{"type", "--context", "one"}, ctx: "", ok: true},
		{name: "after the separator", argv: []string{"type", "--", "--context=one"}, want: []string{"type", "--", "--context=one"}, ctx: "", ok: true},
		{name: "leading separator", argv: []string{"--", "--context=one"}, want: []string{"--", "--context=one"}, ctx: "", ok: true},
		{name: "no name", argv: []string{"--context"}, want: []string{"--context"}, ctx: "", ok: false},
		{name: "none", argv: []string{"tap", "1", "2"}, want: []string{"tap", "1", "2"}, ctx: "", ok: true},
	} {
		got, ctx, ok := takeContext(c.argv)
		if !slices.Equal(got, c.want) || ctx != c.ctx || ok != c.ok {
			t.Errorf("%s: %v %q %v, want %v %q %v", c.name, got, ctx, ok, c.want, c.ctx, c.ok)
		}
	}
	// End to end: the text a user types is not mistaken for the flag.
	r := newRig(t, "")
	r.save(t, "one", "d1")
	if code := r.run(t, "type", "--", "--context=one"); code != 0 || r.got.n != 1 || !strings.Contains(string(r.got.call.Args), "--context=one") {
		t.Fatalf("type lost its text: status %d, remote calls %d, args %s, stderr %s", code, r.got.n, r.got.call.Args, r.stderr)
	}
	// Before the separator and after the verb, the flag is the verb's: the parser refuses it rather than dropping it.
	if code := r.run(t, "type", "--context=one"); code != 2 || r.got.n != 1 {
		t.Fatalf("a --context after the verb: status %d, remote calls %d", code, r.got.n)
	}
}

// Contexts never run as the service user or root: HTTPS and tokens do not (ruling 5), and a device tree's process could plant a
// context in the service user's home. Neither identity opens the store, whatever names the context.
func TestContextsAreRefusedForRootAndTheServiceUser(t *testing.T) {
	for _, id := range []struct {
		name    string
		uid     int
		service bool
	}{{"root", 0, false}} {
		for _, argv := range [][]string{{"tap", "1", "2"}, {"--context", "one", "tap", "1", "2"}, {"login", "https://box:7401", "--pin", "x"},
			{"context", "ls"}, {"context", "use", "one"}, {"context", "rm", "one"}, {"--context=one", "status"}} {
			r := newRig(t, loginToken+"\n")
			r.save(t, "one", "d1")
			opened := 0
			r.app.uid = func() int { return id.uid }
			r.app.confDir = func() (string, error) { opened++; return r.conf, nil }
			r.app.dial = func(remote.Resolved) (remoteCaller, error) {
				t.Errorf("%s %v: dialled a box", id.name, argv)
				return &fakeRemote{got: r.got}, nil
			}
			r.run(t, append(argv, "--json")...)
			if opened != 0 || r.got.n != 0 {
				t.Errorf("%s %v: opened the store %d times, %d remote calls", id.name, argv, opened, r.got.n)
			}
			if argv[0] == "login" || argv[0] == "context" || argv[0] == "--context" || argv[0] == "--context=one" {
				if code := r.run(t, append(argv, "--json")...); code != 2 || !strings.Contains(r.stdout.String(), "root never uses them") {
					t.Errorf("%s %v: status %d, stdout %s", id.name, argv, code, r.stdout)
				}
			}
		}
		// The environment's context is an explicit one too.
		r := newRig(t, "")
		r.save(t, "one", "d1")
		opened := 0
		r.app.uid = func() int { return id.uid }
		r.app.confDir = func() (string, error) { opened++; return r.conf, nil }
		base := r.app.getenv
		r.app.getenv = func(k string) string {
			if k == "FROSTLINE_CONTEXT" {
				return "one"
			}
			return base(k)
		}
		r.app.dial = func(remote.Resolved) (remoteCaller, error) {
			t.Errorf("%s: dialled a box", id.name)
			return &fakeRemote{got: r.got}, nil
		}
		if code := r.run(t, "tap", "1", "2", "--json"); code != 2 || opened != 0 || r.got.n != 0 || !strings.Contains(r.stdout.String(), "never uses them") {
			t.Errorf("%s FROSTLINE_CONTEXT: status %d opened %d remote %d stdout %s", id.name, code, opened, r.got.n, r.stdout)
		}
	}
}

// With a saved context, the service user's and root's plain call still goes where it always went: the local route.
func TestServiceUserAndRootStillRunLocallyWithASavedContext(t *testing.T) {
	for _, id := range []struct {
		name    string
		uid     int
		service bool
	}{{"root", 0, false}} {
		r := newRig(t, "")
		r.save(t, "one", "d1")
		r.app.uid = func() int { return id.uid }
		r.run(t, "tap", "1", "2")
		if r.got.n != 0 {
			t.Errorf("%s: reached the box through a saved context", id.name)
		}
	}
}

// _dispatch is the legacy handoff and always runs here: a context cannot be honoured, so it is refused, not dropped.
func TestDispatchRefusesAContext(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "d1")
	for _, argv := range [][]string{{"_dispatch", "--", "--context", "one", "tap", "1", "2"}, {"_dispatch", "--", "--context=one", "tap", "1", "2"}} {
		code := r.run(t, append(argv, "--json")...)
		if code != 2 || !strings.Contains(r.stdout.String(), "_dispatch runs on this machine") || *r.local != 0 || r.got.n != 0 {
			t.Errorf("%v: status %d, %d local, %d remote, stdout %s", argv, code, *r.local, r.got.n, r.stdout)
		}
	}
}

// A remote call that exited but whose parked output could not be fetched fails the command with the call's own code when it
// is not zero, and says the code either way (REVIEW-1666 item 4).
func TestAFailedOutputFetchKeepsTheCallsExitCode(t *testing.T) {
	for _, tc := range []struct{ exit, want int }{{7, 7}, {0, 125}} {
		r := newRig(t, "")
		r.save(t, "one", "d1")
		r.app.dial = func(remote.Resolved) (remoteCaller, error) {
			exit := wire.Exit{Code: tc.exit}
			return &fakeRemote{got: r.got, exit: exit, err: &https.OutputError{Exit: exit, Err: errors.New("the box no longer holds this output")}}, nil
		}
		code := r.run(t, "tap", "1", "2")
		if code != tc.want || !strings.Contains(r.stderr.String(), "exited with code "+strconv.Itoa(tc.exit)) {
			t.Errorf("exit %d: code %d, stderr %q", tc.exit, code, r.stderr)
		}
		if code = r.run(t, "tap", "1", "2", "--json"); code != tc.want || !strings.Contains(r.stdout.String(), "exited with code "+strconv.Itoa(tc.exit)) {
			t.Errorf("--json, exit %d: code %d, stdout %q", tc.exit, code, r.stdout)
		}
	}
}

// A parked artifact the output sink refuses by name (nothing asked for it) still returns the call's own exit code when the
// call failed, and 125 when it succeeded (REVIEW-1671 nit 8c). Before the exit frame there is no code to keep: inline
// refusals stay 125.
func TestARefusedParkedOutputKeepsTheCallsExitCode(t *testing.T) {
	for _, tc := range []struct{ exit, want int }{{7, 7}, {0, 125}} {
		r := newRig(t, "")
		r.save(t, "one", "d1")
		r.app.dial = func(remote.Resolved) (remoteCaller, error) {
			return &fakeRemote{got: r.got, exit: wire.Exit{Code: tc.exit},
				parked: &wire.Artifact{Name: "nobody-asked", Kind: "file", Size: 3, Out: strings.Repeat("a", 64)}}, nil
		}
		if code := r.run(t, "tap", "1", "2"); code != tc.want {
			t.Errorf("exit %d: code %d, stderr %q", tc.exit, code, r.stderr)
		}
	}
}

// A caller that is not a direct shell (a forced-command key, an MCP, serve, Code Mode, gated or journal child) cannot change
// where the person's next calls go: no login in any form, no `context use` or `rm`, no self-update, and the store is left as
// it was. The rows cover every sub-verb routeContexts and contextVerb tell apart and every form login does, and each context
// row changes the store from a direct shell, so a refusal taken out fails at the store. `context ls` stays readable: names,
// addresses and public pins, no token.
func TestContextChangesNeedADirectShell(t *testing.T) {
	url, pin := aBoxWith(t, oneInvite{})
	host, port, _ := net.SplitHostPort(strings.TrimPrefix(url, "https://"))
	p, err := https.ParsePin(pin)
	if err != nil {
		t.Fatal(err)
	}
	invite := "flinv4:" + host + ":" + port + ":" + hex.EncodeToString(p[:]) + ":" + loginCore() + ":" + strings.Repeat("12", 32) + ":1:K7Q29XPM"
	tokenFile := filepath.Join(t.TempDir(), "token")
	if err = os.WriteFile(tokenFile, []byte(loginToken+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	rows := []struct {
		form, stdin string // form: the context sub-verb, or the login form (URL, an invite, the invite on stdin)
		argv        []string
	}{
		{"use", "", []string{"context", "use", "two"}},
		{"rm", "", []string{"context", "rm", "one"}},
		{"URL", "", []string{"login", url, "--pin", pin, "--token-file", tokenFile, "--name", "three"}},
		{"flinv", "", []string{"login", invite, "--name", "three"}},
		{"-", invite + "\n", []string{"login", "-", "--name", "three"}},
		{"update", "", []string{"update"}},
	}
	verbs, contextForms, loginForms := []string{"update"}, []string{"ls"}, []string{"URL"}
	for _, row := range rows {
		verbs = append(verbs, row.argv[0])
		switch row.argv[0] {
		case "context":
			contextForms = append(contextForms, row.form)
		case "login":
			loginForms = append(loginForms, row.form)
		}
	}
	for _, want := range []struct {
		what      string
		code, got []string
	}{
		{"routeContexts' verbs (tokens[0])", append(comparedWords(t, "routeContexts", "tokens[0]"), "update"), verbs},
		{"the context sub-verbs routeContexts (tokens[1]) and contextVerb (args[0]) tell apart",
			slices.Concat(comparedWords(t, "routeContexts", "tokens[1]"), comparedWords(t, "contextVerb", "args[0]")), contextForms},
		{"login's forms (args[0])", append(comparedWords(t, "login", "args[0]"), "URL"), loginForms},
	} {
		code, got := slices.Compact(slices.Sorted(slices.Values(want.code))), slices.Compact(slices.Sorted(slices.Values(want.got)))
		if !slices.Equal(code, got) {
			t.Errorf("%s are %q, and this test's rows run %q: give each one a row", want.what, code, got)
		}
	}
	saved := func(stdin string) *rig {
		r := newRig(t, stdin)
		r.save(t, "one", "")
		r.save(t, "two", "")
		store, err := remote.OpenStore(r.conf, false)
		if err != nil {
			t.Fatal(err)
		}
		defer store.Close()
		if err = store.Use("one"); err != nil {
			t.Fatal(err)
		}
		return r
	}
	for _, m := range originMarkers {
		lookup := func(k string) (string, bool) { return "1", k == m.key }
		if !restrictedOrigin(lookup) {
			continue
		}
		for _, row := range rows {
			r := saved(row.stdin) // one rig a row: no row's change hides another's
			r.app.lookupEnv = lookup
			before := r.storeFiles(t)
			if code := r.run(t, row.argv...); code != 2 || !strings.Contains(r.stderr.String()+r.stdout.String(), "direct shell") {
				t.Errorf("%s %v: %d %s%s", m.key, row.argv, code, r.stdout, r.stderr)
			}
			if diff := changedFiles(before, r.storeFiles(t)); len(diff) > 0 {
				t.Errorf("%s %v changed the store: %q", m.key, row.argv, diff)
			}
		}
		r := saved("")
		r.app.lookupEnv = lookup
		before := r.storeFiles(t)
		if code := r.run(t, "context", "ls", "--json"); code != 0 || !strings.Contains(r.stdout.String(), `"current":"one"`) || !strings.Contains(r.stdout.String(), `"two"`) {
			t.Errorf("%s: ls %d %s %s", m.key, code, r.stdout, r.stderr)
		}
		if diff := changedFiles(before, r.storeFiles(t)); len(diff) > 0 {
			t.Errorf("%s: ls changed the store: %q", m.key, diff)
		}
	}
	for _, row := range rows {
		if row.form == "update" {
			continue // TestBoxUpdateNeedsADirectShell runs it from a direct shell
		}
		r := saved(row.stdin)
		before := r.storeFiles(t)
		if code := r.run(t, row.argv...); code != 0 || len(changedFiles(before, r.storeFiles(t))) == 0 {
			t.Errorf("direct shell %v: %d, and the store must change, or the row proves nothing: %s%s", row.argv, code, r.stdout, r.stderr)
		}
	}
}

// storeFiles are the files under the rig's config directory, by path in it, with their bytes.
func (r *rig) storeFiles(t *testing.T) map[string]string {
	t.Helper()
	files := map[string]string{}
	err := filepath.WalkDir(r.conf, func(path string, d fs.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return err
		}
		data, err := os.ReadFile(path) // #nosec G304 -- the test's own config folder
		files[strings.TrimPrefix(path, r.conf+"/")] = string(data)
		return err
	})
	if err != nil {
		t.Fatal(err)
	}
	return files
}

// changedFiles names the files that differ between two storeFiles.
func changedFiles(before, after map[string]string) []string {
	var names []string
	for name, data := range before {
		if got, ok := after[name]; !ok || got != data {
			names = append(names, name)
		}
	}
	for name := range after {
		if _, ok := before[name]; !ok {
			names = append(names, name)
		}
	}
	slices.Sort(names)
	return names
}

// comparedWords are the literals FN in remote.go compares WORD with (==, !=, a switch on it, strings.HasPrefix), sorted.
func comparedWords(t *testing.T, fn, word string) []string {
	t.Helper()
	file, err := parser.ParseFile(token.NewFileSet(), "remote.go", nil, 0)
	if err != nil {
		t.Fatal(err)
	}
	decl := findFunc(file, fn)
	if decl == nil {
		t.Fatalf("remote.go: no func %s", fn)
	}
	var words []string
	lit := func(e ast.Expr) {
		if l, ok := e.(*ast.BasicLit); ok && l.Kind == token.STRING {
			s, _ := strconv.Unquote(l.Value)
			words = append(words, s)
		}
	}
	is := func(e ast.Expr) bool {
		i, ok := e.(*ast.IndexExpr)
		return ok && exprText(i.X)+"["+exprText(i.Index)+"]" == word
	}
	ast.Inspect(decl.Body, func(n ast.Node) bool {
		switch v := n.(type) {
		case *ast.BinaryExpr:
			if (v.Op == token.EQL || v.Op == token.NEQ) && is(v.X) {
				lit(v.Y)
			}
		case *ast.SwitchStmt:
			if v.Tag != nil && is(v.Tag) {
				for _, clause := range v.Body.List {
					if cc, ok := clause.(*ast.CaseClause); ok {
						for _, e := range cc.List {
							lit(e)
						}
					}
				}
			}
		case *ast.CallExpr:
			if exprText(v.Fun) == "strings.HasPrefix" && len(v.Args) == 2 && is(v.Args[0]) {
				lit(v.Args[1])
			}
		}
		return true
	})
	slices.Sort(words)
	return slices.Compact(words)
}

// On a box (the kit's updater is there) a call naming no context goes to that updater past the origin line; it switches the
// box's kit, so a restricted origin is refused there too, before the updater runs, for every form of the verb.
func TestBoxUpdateNeedsADirectShell(t *testing.T) {
	boxRig := func(t *testing.T) *rig {
		r := newRig(t, "")
		r.app.updater = filepath.Join(t.TempDir(), "frostline_update.py")
		if err := os.WriteFile(r.app.updater, []byte("#!/usr/bin/python3\n"), 0o600); err != nil {
			t.Fatal(err)
		}
		return r
	}
	forms := [][]string{{"update"}, {"update", "--rollback"}, {"update", "--from", "/tmp/k.tar", "--sha256", "00"}, {"update", "--list"}, {"--json", "update", "--rollback"}}
	for _, marker := range []string{"SSH_ORIGINAL_COMMAND", "FROSTLINE_MCP_CHILD", "FROSTLINE_MCP_RUN_AUTH", "FROSTLINE_SERVE_CHILD", "FROSTLINE_RUN_ID", "FROSTLINE_GATED", "FROSTLINE_JOURNAL_VIA"} {
		r := boxRig(t)
		r.app.lookupEnv = func(k string) (string, bool) { return "1", k == marker }
		for _, argv := range forms {
			if code := r.run(t, argv...); code != 2 || *r.local != 0 || !strings.Contains(r.stderr.String()+r.stdout.String(), "direct shell") {
				t.Errorf("%s %v: %d ran %d %s%s", marker, argv, code, *r.local, r.stdout, r.stderr)
			}
		}
	}
	r := boxRig(t)
	for i, argv := range forms {
		if code := r.run(t, argv...); code != 98 || *r.local != i+1 {
			t.Errorf("direct shell %v: %d ran %d %s%s", argv, code, *r.local, r.stdout, r.stderr)
		}
	}
}

// saying is a box whose core answers a call with these words, or whose line drops.
type saying struct {
	err            error
	stdout, stderr string
	exit           int
}

func (b saying) Call(_ context.Context, _ *wire.Call, _ *callerio.Transfer, streams local.Streams, _ <-chan os.Signal, _ local.ArtifactSink) (wire.Exit, error) {
	_, _ = io.WriteString(streams.Stdout, b.stdout)
	_, _ = io.WriteString(streams.Stderr, b.stderr)
	return wire.Exit{Code: b.exit}, b.err
}

// A call that names its context is answered with commands that name it too: typed as they stand they would go to the context that is current,
// where a phone of that name may be somebody else's. A call that names none stays as it is.
func TestTheNextStepOfACallThroughAContextNamesIt(t *testing.T) {
	dropped := &url.Error{Op: "Post", URL: "https://box.example:7401/v2/call", Err: io.ErrUnexpectedEOF}
	const answer = `{"ok":false,"error":"not-found","next":"frostline --device d1 look","or":["frostline --device d1 wait 'Log in'"]}` + "\n"
	for name, tc := range map[string]struct {
		box  saying
		env  string
		want string
		argv []string
	}{
		"the line dropped":       {saying{err: dropped}, "", `"next":"frostline --context two --device d1 status"`, []string{"--context", "two", "--device", "d1", "tap", "1", "2", "--json"}},
		"the box's own answer":   {saying{stdout: answer, exit: 7}, "", `"next":"frostline --context two --device d1 look"`, []string{"--context", "two", "--device", "d1", "tap", "1", "2", "--json"}},
		"its other ways":         {saying{stdout: answer, exit: 7}, "", `"or":["frostline --context two --device d1 wait 'Log in'"]`, []string{"--context=two", "--device", "d1", "tap", "1", "2", "--json"}},
		"in words":               {saying{stderr: "x No.\n  Next:  frostline --device d1 look\n", exit: 7}, "", "  Next:  frostline --context two --device d1 look\n", []string{"--context", "two", "--device", "d1", "tap", "1", "2"}},
		"named in the shell":     {saying{err: dropped}, "two", `"next":"frostline --context two --device d1 status"`, []string{"--device", "d1", "tap", "1", "2", "--json"}},
		"the front's own words":  {saying{}, "", "  Next:  frostline --context two net forward --help\n", []string{"--context", "two", "svc", "ls"}},
		"no context was named":   {saying{stdout: answer, exit: 7}, "", answer, []string{"--device", "d1", "tap", "1", "2", "--json"}},
		"a context that is gone": {saying{}, "", `"next":"frostline context ls"`, []string{"--context", "gone", "tap", "1", "2", "--json"}},
	} {
		r := newRig(t, "")
		r.save(t, "one", "")
		r.save(t, "two", "")
		r.app.dial = func(remote.Resolved) (remoteCaller, error) { return tc.box, nil }
		getenv := r.app.getenv
		r.app.getenv = func(key string) string {
			if key == "FROSTLINE_CONTEXT" {
				return tc.env
			}
			return getenv(key)
		}
		r.run(t, tc.argv...)
		if said := r.stdout.String() + r.stderr.String(); !strings.Contains(said, tc.want) {
			t.Errorf("%s: %s\nwant %s", name, said, tc.want)
		}
	}
}

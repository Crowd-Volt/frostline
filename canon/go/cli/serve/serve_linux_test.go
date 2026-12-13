package serve

import (
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"maps"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"sync"
	"testing"
	"time"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/schema"
)

type seenCall struct {
	call wire.Call
}

// box is a serve (token store, scope policy, audit log) in front of a fake core, reached by the real HTTPS client.
type box struct {
	tokens  *Tokens
	core    chan seenCall
	release chan struct{}
	audit   string
	url     string
	pin     https.Pin
	once    sync.Once
}

func newBox(t *testing.T, hold bool, with ...func(*https.Config)) *box {
	t.Helper()
	b := &box{core: make(chan seenCall, 16), release: make(chan struct{})}
	t.Cleanup(func() { b.once.Do(func() { close(b.release) }) })
	sock := fakeCore(t, func(conn *wire.Conn, call wire.Call) {
		b.core <- seenCall{call}
		_ = conn.Send(wire.Accepted{Call: "srv"})
		if hold { // a long call: it ends only when serve closes the connection
			for {
				if _, _, err := conn.Recv(); err != nil {
					return
				}
			}
		}
		_ = conn.Send(wire.Exit{Code: 0})
	})
	state := t.TempDir()
	cfg := filepath.Join(state, "cfg")
	logs := filepath.Join(state, "log")
	for _, d := range []string{cfg, logs} {
		if err := mkPrivate(d); err != nil {
			t.Fatal(err)
		}
	}
	b.tokens = testTokens(cfg, time.Now)
	audit, err := OpenAudit(logs, nil)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = audit.Close() })
	b.audit = filepath.Join(logs, auditFile)
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	policy, err := NewPolicy(&cat)
	if err != nil {
		t.Fatal(err)
	}
	idDir := filepath.Join(state, "tls")
	if err = mkPrivate(idDir); err != nil {
		t.Fatal(err)
	}
	id, err := https.LoadIdentity(context.Background(), idDir, time.Now())
	if err != nil {
		t.Fatal(err)
	}
	config := &https.Config{Auth: b.tokens, Policy: policy, Blobs: NewBlobs(sock), Core: Core{Socket: sock}, Audit: audit,
		Unpinned: true, Log: slog.New(slog.NewTextHandler(io.Discard, nil)), Limits: https.Limits{Revalidate: 50 * time.Millisecond}}
	for _, change := range with {
		change(config)
	}
	srv, err := https.NewServer(config)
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
	b.url, b.pin = ts.URL, id.Pin
	return b
}

func (b *box) token(t *testing.T, name string, devices []wire.DeviceID, scopes ...https.Scope) *https.Client {
	t.Helper()
	secret, _, err := b.tokens.Create(context.Background(), CreateRequest{Name: https.TokenName(name), Scopes: scopes, Devices: devices, TTL: time.Hour})
	if err != nil {
		t.Fatal(err)
	}
	c, err := https.NewClient(b.url, b.pin, secret, https.Build{}, t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	return c
}

func e2eCall(verb wire.VerbName, device wire.DeviceID) *wire.Call {
	return &wire.Call{V: wire.Version, ID: wire.CallID(rand.Text()), Verb: verb, Args: []byte(`{}`), Device: device, Reply: wire.ReplyText,
		Output: wire.OutputHuman, Env: map[string]string{}, Cwd: "/", FDs: []wire.FDSpec{}, Origin: wire.OriginCLI}
}

func run(c *https.Client, call *wire.Call) (wire.Exit, error) {
	return c.Call(context.Background(), call, nil, https.Streams{Stdout: io.Discard, Stderr: io.Discard}, nil, nil)
}

// A token's scope, its device pin and the environment cut apply to a real call before it reaches the core; every call is
// audited by token name, verb, device and outcome; and a refused call reaches nothing.
func TestServeScopesDevicesEnvironmentAndAudit(t *testing.T) {
	b := newBox(t, false)
	drive := b.token(t, "drive-d1", []wire.DeviceID{"d1"}, ScopeDrive)
	install := b.token(t, "installer", nil, ScopeInstall)
	admin := b.token(t, "everything", nil, ScopeAdmin)

	call := e2eCall("tap", "")
	call.Env = map[string]string{"NO_COLOR": "1", "PATH": "/evil", "FROSTLINE_HOST_HOME": "/Users/laptop"}
	if exit, err := run(drive, call); err != nil || exit.Code != 0 {
		t.Fatalf("a drive token's tap: %v %+v", err, exit)
	}
	seen := (<-b.core).call
	if seen.Origin != wire.OriginServe || seen.Device != "d1" || len(seen.Env) != 1 || seen.Env["NO_COLOR"] != "1" {
		t.Fatalf("the core saw origin %q device %q env %v", seen.Origin, seen.Device, seen.Env)
	}

	for name, c := range map[string]struct {
		client *https.Client
		call   *wire.Call
	}{
		"a drive token on another device": {drive, e2eCall("tap", "d2")},
		"an install token driving":        {install, e2eCall("tap", "d1")},
		"a drive token installing":        {drive, e2eCall("app add", "d1")},
		"a drive token running gc":        {drive, e2eCall("gc", "d1")},
		"admin on an internal verb":       {admin, e2eCall("_blob", "")},
		"admin on an unknown verb":        {admin, e2eCall("no-such-verb", "")},
	} {
		_, err := run(c.client, c.call)
		var refused *https.RemoteError
		if !errors.As(err, &refused) || refused.Kind != https.KindScope {
			t.Errorf("%s: %v, want a scope refusal", name, err)
		}
	}
	if exit, err := run(install, e2eCall("app add", "")); err != nil || exit.Code != 0 {
		t.Fatalf("an install token's add: %v %+v", err, exit)
	}
	if exit, err := run(admin, e2eCall("gc", "")); err != nil || exit.Code != 0 {
		t.Fatalf("an admin token's flow: %v %+v", err, exit)
	}
	for range 2 {
		<-b.core // add and flow reached the core
	}
	select {
	case extra := <-b.core:
		t.Fatalf("a refused call reached the core: %s", extra.call.Verb)
	default:
	}

	type line struct{ token, verb, device, outcome string }
	var got []line
	deadline := time.Now().Add(5 * time.Second)
	for len(got) < 9 && time.Now().Before(deadline) {
		got = got[:0]
		for _, m := range readAudit(t, b.audit) {
			got = append(got, line{fmt.Sprint(m["token"]), fmt.Sprint(m["verb"]), fmt.Sprint(m["device"]), fmt.Sprint(m["outcome"])})
		}
		time.Sleep(10 * time.Millisecond)
	}
	for _, want := range []line{{"drive-d1", "tap", "d1", "exit"}, {"drive-d1", "tap", "d2", "refused:scope"}, {"installer", "tap", "d1", "refused:scope"},
		{"drive-d1", "app add", "d1", "refused:scope"}, {"drive-d1", "gc", "d1", "refused:scope"}, {"everything", "_blob", "", "refused:scope"},
		{"installer", "app add", "", "exit"}, {"everything", "gc", "", "exit"}} {
		if !slices.Contains(got, want) {
			t.Errorf("audit lacks %+v; has %+v", want, got)
		}
	}
}

// A token's device pin reaches the core as the call's pin, whatever the client sent: the core's snapshot verbs read it to keep a
// pinned token to its own device's snapshots.
func TestServeCarriesTheTokensPinToTheCore(t *testing.T) {
	b := newBox(t, false)
	pinned := b.token(t, "drive-d1", []wire.DeviceID{"d1"}, ScopeDrive)
	free := b.token(t, "drive-any", nil, ScopeDrive)
	for _, c := range []struct {
		client     *https.Client
		name       string
		sent, want bool
	}{{pinned, "pinned", false, true}, {pinned, "pinned", true, true}, {free, "unpinned", true, false}, {free, "unpinned", false, false}} {
		call := e2eCall("state restore", "d1")
		call.Args, call.Pinned = []byte(`{"action":"restore","name":"login"}`), c.sent
		if exit, err := run(c.client, call); err != nil || exit.Code != 0 {
			t.Fatalf("%s token's state restore: %v %+v", c.name, err, exit)
		}
		if seen := (<-b.core).call; seen.Pinned != c.want || seen.Device != "d1" {
			t.Errorf("%s token, client pinned %v: the core saw pinned %v on device %q", c.name, c.sent, seen.Pinned, seen.Device)
		}
	}
}

// Revoking a token from a shell on the box (another store on the same file) cuts its live call within 5 s.
func TestServeRevokeFromAShellCutsALiveCall(t *testing.T) {
	b := newBox(t, true)
	drive := b.token(t, "laptop", nil, ScopeDrive)
	done := make(chan error, 1)
	go func() { _, err := run(drive, e2eCall("tap", "d1")); done <- err }()
	<-b.core // the call is running on the core
	begin := time.Now()
	shell := testTokens(b.tokens.dir, time.Now)
	if err := shell.Revoke(context.Background(), "laptop"); err != nil {
		t.Fatal(err)
	}
	select {
	case err := <-done:
		if err == nil {
			t.Fatal("the call finished normally")
		}
	case <-time.After(5 * time.Second):
		t.Fatal("a revoked token's call is still running after 5 s")
	}
	if took := time.Since(begin); took >= 5*time.Second {
		t.Fatalf("the cut took %s", took)
	}
	// The new request with the revoked secret is refused outright.
	_, err := run(drive, e2eCall("tap", "d1"))
	var refused *https.RemoteError
	if !errors.As(err, &refused) || refused.Kind != https.KindAuth {
		t.Fatalf("a revoked token's next call: %v", err)
	}
	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) {
		for _, m := range readAudit(t, b.audit) {
			if m["outcome"] == "revoked" && m["token"] == "laptop" && m["verb"] == "tap" {
				return
			}
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatal("the audit log has no revoked line")
}

func mkPrivate(dir string) error {
	if err := os.Mkdir(dir, 0o700); err != nil {
		return err //nolint:wrapcheck // a test helper
	}
	return os.Chmod(dir, 0o700) //nolint:wrapcheck,gosec // a test helper: the directory is private
}

// serve judges a wait condition as the core reads it (domain/waitcond): an alias, a `cond:arg` form and the plain form of a refused
// condition are all refused, through the transport, for the token the rule binds; what the rule does not bind still passes.
func TestServeReadsAWaitConditionAsTheCoreDoes(t *testing.T) {
	b := newBox(t, false)
	pinned := b.token(t, "drive-d1", []wire.DeviceID{"d1"}, ScopeDrive)
	free := b.token(t, "drive-any", nil, ScopeDrive)
	admin := b.token(t, "everything", nil, ScopeAdmin)
	wait := func(device wire.DeviceID, words ...string) *wire.Call {
		call := e2eCall("wait", device)
		args, err := json.Marshal(map[string][]string{"cond": words})
		if err != nil {
			t.Fatal(err)
		}
		call.Args = args
		return call
	}
	refused := map[string]struct {
		client *https.Client
		call   *wire.Call
	}{
		"a box path, plain":                 {free, wait("d1", "file", "/etc/passwd")},
		"a box path, cond:arg":              {free, wait("d1", "file:/etc/passwd")},
		"a box path through a pinned token": {pinned, wait("d1", "file:/etc/passwd")},
		"another run, plain":                {pinned, wait("d1", "run-done", "r1")},
		"another run, cond:arg":             {pinned, wait("d1", "run-done:r1")},
		"another run, alias job":            {pinned, wait("d1", "job", "r1")},
		"another run, alias run":            {pinned, wait("d1", "run", "r1")},
		"another run, alias job:arg":        {pinned, wait("d1", "job:r1")},
	}
	for _, name := range slices.Sorted(maps.Keys(refused)) {
		_, err := run(refused[name].client, refused[name].call)
		var scope *https.RemoteError
		if !errors.As(err, &scope) || scope.Kind != https.KindScope {
			t.Errorf("%s: %v, want a scope refusal", name, err)
		}
	}
	passes := map[string]struct {
		client *https.Client
		call   *wire.Call
	}{
		"ready through a pinned token":    {pinned, wait("d1", "ready")},
		"an alias of ready, pinned":       {pinned, wait("d1", "up")},
		"another run, unpinned":           {free, wait("d1", "job:r1")},
		"a box path, admin":               {admin, wait("d1", "file:/etc/passwd")},
		"words the core refuses as usage": {pinned, wait("d1", "no-such-condition")},
		"a label wait with no condition":  {pinned, e2eCall("wait", "d1")},
	}
	for _, name := range slices.Sorted(maps.Keys(passes)) {
		if exit, err := run(passes[name].client, passes[name].call); err != nil || exit.Code != 0 {
			t.Errorf("%s: %v %+v, want it served", name, err, exit)
			continue
		}
		<-b.core
	}
	select {
	case extra := <-b.core:
		t.Fatalf("a refused call reached the core: %s %s", extra.call.Verb, extra.call.Args)
	default:
	}
}

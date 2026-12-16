//go:build linux

package main

import (
	"archive/tar"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/api/https"
	"frostline/api/local"
	"frostline/api/wire"
	clientlocal "frostline/cli/local"
	"frostline/cli/remote"
	"frostline/cli/serve"
	"frostline/domain/principal"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
	"frostline/session"
)

// The test binary stands in for the box's front when these are set (testPipeFront): the core it calls and the program it
// starts itself as.
const (
	testFrontCore = "FROSTLINE_TEST_PIPE_CORE"
	testFrontSelf = "FROSTLINE_TEST_PIPE_SELF"
)

// testPipeFront is the real front (its routes, its MCP server and the Code Mode runs it makes in its own process, its core
// calls) on a test core.
func testPipeFront(core string) int {
	app := &frontend{stdin: os.Stdin, stdout: os.Stdout, stderr: os.Stderr, getenv: os.Getenv, lookupEnv: os.LookupEnv,
		uid:    os.Getuid,
		client: clientlocal.Client{Socket: core}, executable: os.Getenv(testFrontSelf),
		exec: func(string, []string, []string) int { return 98 }, legacy: func(string, []string) int { return 98 }}
	return app.run(context.Background(), os.Args[1:])
}

const testOutputSize = wire.MaxInlineArtifact + 1<<20

// testCore is the real box service, with handlers that send outputs as the real ones do: a screenshot's file, and a
// record stop's archive, which a call the core takes for serve's is announced as parked instead; and a device list.
type testCore struct {
	sock    string
	remote  []string
	origins []string // the verbs called
	callers []string // each call's origin
	parked  int
	mu      sync.Mutex
}

func newTestCore(t *testing.T) *testCore {
	t.Helper()
	core := &testCore{}
	big := bytes.Repeat([]byte{'f'}, testOutputSize)
	seen := func(c *service.Request) {
		core.mu.Lock()
		defer core.mu.Unlock()
		core.origins = append(core.origins, string(c.Verb))
		core.callers = append(core.callers, string(c.Origin))
		if c.Remote {
			core.remote = append(core.remote, string(c.Verb))
		}
	}
	failed := func(err error) service.Reply {
		return service.Reply{Code: 1, Err: &wire.Error{Code: wire.CodeDeviceFailure, Message: err.Error()}}
	}
	handlers := map[string]service.Handler{
		"device list": func(_ context.Context, c *service.Request) (service.Reply, error) {
			seen(c)
			return service.Reply{Result: json.RawMessage(`{"ok":true,"devices":[{"device":"d1"},{"device":"d2"}]}`)}, nil
		},
		"look": func(_ context.Context, c *service.Request) (service.Reply, error) {
			seen(c)
			path := filepath.Join(t.TempDir(), "path.png")
			if err := os.WriteFile(path, big, 0o600); err != nil {
				return failed(err), nil
			}
			f, err := os.Open(path) //nolint:gosec // the test's own file
			if err != nil {
				return failed(err), nil
			}
			defer func() { _ = f.Close() }()
			if err = c.Artifact(wire.Artifact{Name: "out", Kind: wire.ArtifactFile, Size: int64(len(big)), Mode: 0o600}, f); err != nil {
				return failed(err), nil
			}
			return service.Reply{}, nil
		},
		"record": func(_ context.Context, c *service.Request) (service.Reply, error) {
			seen(c)
			var archive bytes.Buffer
			w := tar.NewWriter(&archive)
			_ = w.WriteHeader(&tar.Header{Name: "video.mp4", Mode: 0o600, Size: int64(len(big)), Typeflag: tar.TypeReg})
			_, _ = w.Write(big)
			if err := w.Close(); err != nil {
				return failed(err), nil
			}
			frame := wire.Artifact{Name: "out", Kind: wire.ArtifactDir, Size: int64(archive.Len())}
			if c.Remote { // cmd/frostline-core/record_artifact.go: the archive moves into the blob store and is announced
				frame.Out = strings.Repeat("a", 64)
				if err := c.Artifact(frame, nil); err != nil {
					return failed(err), nil
				}
				return service.Reply{}, nil
			}
			read, write, err := os.Pipe()
			if err != nil {
				return failed(err), nil
			}
			defer func() { _ = read.Close() }()
			go func() {
				defer func() { _ = write.Close() }()
				_, _ = write.Write(archive.Bytes())
			}()
			if err = c.Artifact(frame, read); err != nil {
				return failed(err), nil
			}
			return service.Reply{}, nil
		},
	}
	core.sock = serveTestService(t, handlers, &service.Config{
		Park: func(context.Context, principal.Principal, int64, *os.File) (string, error) {
			core.mu.Lock()
			defer core.mu.Unlock()
			core.parked++
			return strings.Repeat("b", 64), nil
		},
	})
	return core
}

// serveTestService serves the real box service with HANDLERS (each a member's verb, by the real catalog's decoder) and the rest
// of CFG, on a socket it answers.
func serveTestService(t *testing.T, handlers map[string]service.Handler, cfg *service.Config) string {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	var rows []service.Verb
	var verbs []service.Native
	decoders := map[string]service.ArgsDecoder{}
	for name, handle := range handlers {
		native := service.Native{Name: name, Handle: handle, Repeat: service.Converges}
		if authz.IsRead(name) {
			native.Repeat = service.ReadOnly
		}
		verbs = append(verbs, native)
		rows = append(rows, service.Verb{Name: name, Impl: service.ImplGo, Guard: service.Guard{DeviceGate: "exempt", SharedBox: "member"}})
		decoders[name] = service.SchemaDecoder(&cat, name)
	}
	natives, err := service.NewNatives(verbs...)
	if err != nil {
		t.Fatal(err)
	}
	cfg.EnvKeep, err = service.EnvKeepFromSchema(cat.EnvKeep) // the core's real allowlist: a run's inner call sends what it keeps
	if err != nil {
		t.Fatal(err)
	}
	cfg.Admission = local.NewAdmission(uint32(os.Getuid()), "test") //nolint:gosec // a uid
	cfg.Verbs, cfg.Decoders, cfg.Natives = service.NewManifest(rows), decoders, natives
	srv, err := service.NewServer(cfg)
	if err != nil {
		t.Fatal(err)
	}
	dir, err := os.MkdirTemp("/tmp", "fl-core-") // a unix socket path must stay short
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	sock := filepath.Join(dir, "core.sock")
	listener, err := net.ListenUnix("unix", &net.UnixAddr{Name: sock, Net: "unix"})
	if err != nil {
		t.Fatal(err)
	}
	for _, step := range []error{local.PassSenders(listener), srv.Step(service.EvOpened), srv.Step(service.EvProbed)} {
		if step != nil {
			t.Fatal(step)
		}
	}
	go func() { _ = srv.Serve(listener) }()
	t.Cleanup(func() {
		srv.Stop()
		_ = listener.Close()
	})
	return sock
}

type auditEvents struct {
	events []https.Event
	mu     sync.Mutex
}

func (a *auditEvents) Record(ev *https.Event) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.events = append(a.events, *ev)
}

func (a *auditEvents) tools() []string {
	a.mu.Lock()
	defer a.mu.Unlock()
	var lines []string
	for i := range a.events {
		if ev := &a.events[i]; ev.Route == "mcp" {
			lines = append(lines, fmt.Sprintf("%s %s %s %s", ev.Token, ev.Verb, ev.Device, ev.Outcome))
		}
	}
	return lines
}

// execute through the whole pipe: a laptop front, serve's transport and MCPPipe, the box's real front and MCP server, whose
// execute runs in its own process, and the real box service. A run's inner call (the device list a script naming d.all asks
// first) is an ordinary call of the member's run, never one of serve's; and every tool call is audited.
func TestExecuteThroughThePipe(t *testing.T) {
	core := newTestCore(t)
	box := t.TempDir()
	self := filepath.Join(box, "frostline")
	testBinary, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	wrapper := fmt.Sprintf("#!/bin/sh\n%s=%s %s=%s exec %s \"$@\"\n", testFrontCore, core.sock, testFrontSelf, self, strconv.Quote(testBinary))
	if err = os.WriteFile(self, []byte(wrapper), 0o700); err != nil { //nolint:gosec // a test's own program
		t.Fatal(err)
	}
	audit := &auditEvents{}
	pipe := mcpBrokerPipe(t, self, box, audit, []string{"PATH=/usr/bin:/bin", "HOME=" + box, "FROSTLINE_SERVE_CHILD=1"})
	tlsDir := filepath.Join(box, "tls")
	if err = os.Mkdir(tlsDir, 0o700); err != nil {
		t.Fatal(err)
	}
	id, err := https.LoadIdentity(t.Context(), tlsDir, time.Now())
	if err != nil {
		t.Fatal(err)
	}
	srv, err := https.NewServer(&https.Config{Auth: oneToken{}, Policy: openPolicy{}, Blobs: emptyStore{}, Core: noCore{}, Unpinned: true,
		Pipes: map[wire.VerbName]https.Pipe{"mcp": pipe}, Log: slog.New(slog.NewTextHandler(io.Discard, nil))})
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

	tool := func(n, name, arguments string) string {
		return `{"jsonrpc":"2.0","id":` + n + `,"method":"tools/call","params":{"name":"` + name + `","arguments":` + arguments + `}}` + "\n"
	}
	r := newRig(t, tool("1", "execute", `{"script":"return [d.all(() => 1), 'secret-word']","device":"d1"}`)+
		tool("2", "execute", `{"script":"return d.all(() => 2)","device":"d2"}`)+
		tool("3", "search", `{"query":"tap"}`)+tool("4", "execute", `{"script":"return 1","device":"hunter2 not a name"}`))
	r.save(t, "box", "")
	r.app.dial = func(remote.Resolved) (remoteCaller, error) {
		return remote.Dial(&remote.Resolved{Context: remote.Context{URL: ts.URL, Pin: id.Pin.String()}, Token: loginToken},
			https.Build{Target: "linux-arm64"}, t.TempDir())
	}
	if code := r.run(t, "mcp", "--keep"); code != 0 {
		t.Fatalf("exit %d: %s %s", code, r.stdout, r.stderr)
	}
	lines := strings.Split(strings.TrimSpace(r.stdout.String()), "\n")
	if len(lines) != 4 {
		t.Fatalf("the agent read %d lines: %s %s", len(lines), r.stdout, r.stderr)
	}
	for _, line := range lines[:2] {
		if !strings.Contains(line, `\"cmd\":\"run\"`) || strings.Contains(line, `\"error\":\"disabled\"`) {
			t.Errorf("execute did not reach its run: %s", line)
		}
	}
	core.mu.Lock()
	defer core.mu.Unlock()
	// each run's device list, and search's (its live devices, as the member's MCP tool call)
	if !slices.Equal(core.origins, []string{"device list", "device list", "device list"}) || len(core.remote) != 0 || core.parked != 0 {
		t.Fatalf("core calls %v, taken for serve's %v, %d outputs parked", core.origins, core.remote, core.parked)
	}
	if !slices.Equal(core.callers, []string{string(wire.OriginCodeMode), string(wire.OriginCodeMode), string(wire.OriginMCP)}) {
		t.Fatalf("core call origins %v", core.callers)
	}
	got := audit.tools()
	if len(got) != 8 || got[0] != "t mcp:execute d1 start" || got[2] != "t mcp:execute d2 start" {
		t.Fatalf("audit %q", got)
	}
	if !strings.HasPrefix(got[4], "t mcp:search ") || !strings.HasSuffix(got[4], " start") || got[6] != "t mcp:execute invalid start" ||
		got[7] != "t mcp:execute invalid error:usage" {
		t.Errorf("audit %q", got[4:])
	}
	for _, line := range got {
		if strings.Contains(line, "secret-word") || strings.Contains(line, "hunter2") {
			t.Errorf("the audit holds an argument: %s", line)
		}
	}
}

// A run's inner calls are the member's own Code Mode calls, made by the front in the MCP server's process with the run's
// environment: an output over 4 MiB and a record stop arrive as files, never parked as serve's.
func TestAnExecutesInnerCallsArriveAsFiles(t *testing.T) {
	for _, name := range []string{"LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE", "LC_MESSAGES", "TZ"} { // the test core keeps none
		t.Setenv(name, "")
		_ = os.Unsetenv(name)
	}
	core := newTestCore(t)
	out := t.TempDir()
	app, _, _ := mcpApp(t, t.TempDir(), "/bin/true", "")
	app.client = clientlocal.Client{Socket: core.sock}
	environ := []string{"HOME=" + t.TempDir(), session.PipeEnv + "=id", session.Env + "=s1", "FROSTLINE_MCP_CHILD=1",
		"FROSTLINE_RUN_ID=r-1", "FROSTLINE_OUTPUT=json"}
	for _, device := range []string{"d1", "d2"} {
		shot, take := filepath.Join(out, device+"-shot.png"), filepath.Join(out, device+"-take")
		for _, argv := range [][]string{
			{"--json", "--device", device, "look", "--out", shot},                       // look --out: the front's public route
			{"_dispatch", "--", "--json", "--device", device, "record", "--stop", take}, // every other call
		} {
			var reply bytes.Buffer
			if code := app.inner(t.Context(), argv, environ, nil, &reply); code != 0 {
				t.Fatalf("%q: %d %s", argv, code, reply.String())
			}
		}
		for _, file := range []string{device + "-shot.png", device + "-take/video.mp4"} {
			if info, err := os.Stat(filepath.Join(out, file)); err != nil || info.Size() != testOutputSize {
				t.Errorf("%s: %v %v", file, info, err)
			}
		}
	}
	core.mu.Lock()
	defer core.mu.Unlock()
	if len(core.origins) != 4 || len(core.remote) != 0 || core.parked != 0 ||
		slices.ContainsFunc(core.callers, func(origin string) bool { return origin != string(wire.OriginCodeMode) }) {
		t.Fatalf("core calls %v from %v, taken for serve's %v, %d outputs parked", core.origins, core.callers, core.remote, core.parked)
	}
}

// A tool call in the pipe is the member's own MCP call: its origin is MCP (Code Mode for the calls a check makes), never
// serve, which the core would answer with parked outputs nothing could fetch (REVIEW-1685 finding 1). It stays on the box.
func TestPipedToolCallsAreNotServeOriginAndStayOnTheBox(t *testing.T) {
	for name, c := range map[string]struct {
		env  map[string]string
		want wire.Origin
	}{
		"the piped front":      {map[string]string{session.PipeEnv: "id"}, wire.OriginCLI},
		"its tool call":        {map[string]string{session.PipeEnv: "id", "FROSTLINE_MCP_CHILD": "1"}, wire.OriginMCP},
		"a check's inner call": {map[string]string{session.PipeEnv: "id", "FROSTLINE_MCP_CHILD": "1", "FROSTLINE_RUN_ID": "r"}, wire.OriginCodeMode},
		"its session keeper":   {map[string]string{session.PipeEnv: session.PipeKeeper}, wire.OriginCLI},
		"Python serve's child": {map[string]string{"FROSTLINE_SERVE_CHILD": "1"}, wire.OriginServe},
	} {
		if got := callOrigin(func(k string) (string, bool) { v, ok := c.env[k]; return v, ok }); got != c.want {
			t.Errorf("%s: origin %q, want %q", name, got, c.want)
		}
		r := newRig(t, "")
		r.save(t, "elsewhere", "d9")
		r.app.getenv = func(k string) string { return c.env[k] }
		if caller, _, err := r.app.resolveRemote(""); caller != nil || err != nil {
			t.Errorf("%s followed a saved context: %v (%v)", name, caller, err)
		}
	}
}

// REVIEW-1685's probe of finding 1, with the mark the pipe gives its front now. serveMCP builds its tool calls'
// environment from os.Environ(), so a tool call inherits whatever the pipe gave the front: under a mark that callOrigin
// read as serve's, the core would park every artifact over 4 MiB as an output the local front cannot fetch. A run's inner
// calls get the same environment (TestExecuteThroughThePipe); search's device list is a tool call the server still starts as
// its own child, whose environment the test reads.
func TestRV1685ServedMCPToolCallsAreNotServeOrigin(t *testing.T) {
	t.Setenv(session.PipeEnv, "id") // what MCPPipe gives the front
	dir := t.TempDir()
	self, mark := filepath.Join(dir, "frostline"), filepath.Join(dir, "env")
	script := "#!/bin/sh\n[ \"$1\" = --json ] || exit 0\nenv > " + mark + ".new && mv " + mark + ".new " + mark + "\necho '{\"ok\":true}'\n"
	if err := os.WriteFile(self, []byte(script), 0o700); err != nil { //nolint:gosec // a test's own program
		t.Fatal(err)
	}
	request := `{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"search","arguments":{"query":"tap"}}}` + "\n"
	app, _, stderr := mcpApp(t, t.TempDir(), self, request)
	env := app.getenv
	app.getenv = func(k string) string {
		if k == session.PipeEnv {
			return "id"
		}
		return env(k)
	}
	_ = app.run(t.Context(), []string{"mcp", "--keep"})
	var data []byte
	for deadline := time.Now().Add(10 * time.Second); ; time.Sleep(10 * time.Millisecond) {
		var err error
		if data, err = os.ReadFile(mark); err == nil { //nolint:gosec // the test's own file
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("the tool call did not start: %s", stderr)
		}
	}
	seen := map[string]string{}
	for _, line := range strings.Split(string(data), "\n") {
		if k, v, ok := strings.Cut(line, "="); ok {
			seen[k] = v
		}
	}
	lookup := func(k string) (string, bool) { v, ok := seen[k]; return v, ok }
	if origin := callOrigin(lookup); origin != wire.OriginMCP {
		t.Fatalf("a tool call inside the MCP pipe reaches the core as origin %q, not mcp (serve's would park its outputs)", origin)
	}
	if seen[session.PipeEnv] != "id" || seen[session.PipeAuditEnv] != "" {
		t.Fatalf("a tool call's pipe mark %q, audit descriptor %q", seen[session.PipeEnv], seen[session.PipeAuditEnv])
	}
}

// mcpBrokerPipe is the box end of an MCP session as the box has it: serve's pipe, and an MCP broker (in this process, for this
// process's own cgroup) that runs front as the session's front with env.
func mcpBrokerPipe(t *testing.T, front, dir string, audit https.Auditor, env []string) *serve.MCPPipe {
	t.Helper()
	sockDir, err := os.MkdirTemp("/tmp", "mcpb")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(sockDir) })
	cgroup, err := os.ReadFile("/proc/self/cgroup")
	if err != nil {
		t.Fatal(err)
	}
	broker := &serve.MCPBroker{Front: front, Dir: dir, Env: env, Cgroup: strings.TrimSuffix(string(cgroup), "\n")}
	listener, err := net.ListenUnix("unix", &net.UnixAddr{Name: filepath.Join(sockDir, "t.sock"), Net: "unix"})
	if err != nil {
		t.Fatal(err)
	}
	ctx, stop := context.WithCancel(context.Background())
	served := make(chan struct{})
	go func() { _ = broker.Serve(ctx, listener); close(served) }()
	pipe := &serve.MCPPipe{Socket: filepath.Join(sockDir, "t.sock"), Audit: audit}
	t.Cleanup(func() { pipe.Wait(); stop(); <-served })
	return pipe
}

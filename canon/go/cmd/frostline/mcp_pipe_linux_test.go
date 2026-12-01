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

	"frostline/adapters/hostfacts"
	"frostline/api/https"
	"frostline/api/local"
	"frostline/api/wire"
	"frostline/cli/argparse"
	clientlocal "frostline/cli/local"
	"frostline/cli/remote"
	"frostline/cli/serve"
	"frostline/domain/principal"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
	"frostline/session"
)

// The test binary stands in for the box's front when these are set (testPipeFront): the core it calls, the program it
// starts itself as, and the folder its stand-in Code Mode writes outputs in.
const (
	testFrontCore = "FROSTLINE_TEST_PIPE_CORE"
	testFrontSelf = "FROSTLINE_TEST_PIPE_SELF"
	testFrontOut  = "FROSTLINE_TEST_PIPE_OUT"
)

// testPipeFront is the real front (its routes, its MCP server, its core calls) with one part stood in for: the legacy
// route, where Python Code Mode runs. The stand-in sets the run's id, as Code Mode does, and sends the two calls a
// check would make, a screenshot and a record stop, through the front's own parser, origin and core call.
func testPipeFront(core string) int {
	out := os.Getenv(testFrontOut)
	app := &frontend{stdin: os.Stdin, stdout: os.Stdout, stderr: os.Stderr, getenv: os.Getenv, lookupEnv: os.LookupEnv,
		isTeam: func() bool { return false }, isService: func() bool { return false }, uid: os.Getuid,
		client: clientlocal.Client{Socket: core}, executable: os.Getenv(testFrontSelf),
		exec: func(string, []string, []string) int { return 98 }}
	app.legacy = func(_ string, argv []string) int {
		at := slices.Index(argv, "run")
		if at < 0 {
			return 0
		}
		device := flagValue(argv, "--device")
		_ = os.Setenv("FROSTLINE_RUN_ID", "run-1")
		var report bytes.Buffer
		app.stdout, app.stderr = &report, &report
		shot, take := filepath.Join(out, device+"-shot.png"), filepath.Join(out, device+"-take")
		inner := func(words ...string) int {
			catalog, err := schema.Commands()
			if err != nil {
				return 90
			}
			parsed, err := argparse.Parse(&catalog, words, argparse.Options{JSON: true})
			if err != nil {
				_, _ = fmt.Fprintln(&report, err)
				return 91
			}
			return app.callCore(context.Background(), &catalog, parsed, callTarget{device: wire.DeviceID(device)}, wire.TTY{},
				callOrigin(app.lookupEnv), true)
		}
		codes := []int{inner("screenshot", shot), inner("record", "--stop", take)}
		result, _ := json.Marshal(map[string]any{"ok": codes[0] == 0 && codes[1] == 0, "output": fmt.Sprint(codes, report.String())})
		_, _ = fmt.Fprintln(os.Stdout, string(result))
		return 0
	}
	return app.run(context.Background(), os.Args[1:])
}

const testOutputSize = wire.MaxInlineArtifact + 1<<20

// testCore is the real box service, with handlers that send outputs as the real ones do: a screenshot's file, and a
// record stop's archive, which a call the core takes for serve's is announced as parked instead.
type testCore struct {
	sock    string
	remote  []string
	origins []string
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
		if c.Remote {
			core.remote = append(core.remote, string(c.Verb))
		}
	}
	failed := func(err error) service.Reply {
		return service.Reply{Code: 1, Err: &wire.Error{Code: wire.CodeDeviceFailure, Message: err.Error()}}
	}
	handlers := map[string]service.Handler{
		"screenshot": func(_ context.Context, c *service.Request) (service.Reply, error) {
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
			if err = c.Artifact(wire.Artifact{Name: "path", Kind: wire.ArtifactFile, Size: int64(len(big)), Mode: 0o600}, f); err != nil {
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
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	var rows []service.Verb
	var verbs []service.Native
	decoders := map[string]service.ArgsDecoder{}
	for name, handle := range handlers {
		native := service.Native{Name: name, Handle: handle, Repeat: service.Converges, Gate: service.GrantRequired}
		if authz.IsRead(name) {
			native.Repeat = service.ReadOnly
		}
		if authz.LateReadGate(name) {
			native.Gate, native.Read = service.LateRead, service.ReadOwn
		}
		verbs = append(verbs, native)
		rows = append(rows, service.Verb{Name: name, Impl: service.ImplGo, Guard: service.Guard{DeviceGate: "exempt", SharedBox: "member"}})
		decoders[name] = service.SchemaDecoder(&cat, name)
	}
	state := t.TempDir()
	group := filepath.Join(state, "group")
	if err = os.WriteFile(group, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	natives, err := service.NewNatives(verbs...)
	if err != nil {
		t.Fatal(err)
	}
	srv, err := service.NewServer(&service.Config{
		Admission: local.NewAdmission(local.StaticPolicy(local.Policy{SvcUID: uint32(os.Getuid())}), local.SystemAccounts()), //nolint:gosec // a uid
		Facts: hostfacts.Host{State: state, GroupFile: group, PasswdFile: "/etc/passwd"},
		Verbs: service.NewManifest(rows, nil), Decoders: decoders, Natives: natives,
		Park: func(context.Context, principal.Principal, int64, *os.File) (string, error) {
			core.mu.Lock()
			defer core.mu.Unlock()
			core.parked++
			return strings.Repeat("b", 64), nil
		},
	})
	if err != nil {
		t.Fatal(err)
	}
	dir, err := os.MkdirTemp("/tmp", "fl-core-") // a unix socket path must stay short
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	core.sock = filepath.Join(dir, "core.sock")
	listener, err := net.ListenUnix("unix", &net.UnixAddr{Name: core.sock, Net: "unix"})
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
	return core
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

// execute through the whole pipe: a laptop front, serve's transport and MCPPipe, the box's real front and MCP server,
// a tool call, and the real box service. The tool call is an ordinary call of the member, never one of serve's, so an
// output over 4 MiB and a record stop arrive as files; and every tool call is audited.
func TestExecuteThroughThePipe(t *testing.T) {
	core := newTestCore(t)
	box, out := t.TempDir(), t.TempDir()
	self := filepath.Join(box, "frostline")
	testBinary, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	wrapper := fmt.Sprintf("#!/bin/sh\n%s=%s %s=%s %s=%s exec %s \"$@\"\n", testFrontCore, core.sock, testFrontSelf, self, testFrontOut, out,
		strconv.Quote(testBinary))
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
	r := newRig(t, tool("1", "execute", `{"script":"return 'secret-word'","device":"d1"}`)+tool("2", "execute", `{"script":"return 2","device":"d2"}`)+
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
		if !strings.Contains(line, `"isError":false`) {
			t.Errorf("execute failed: %s", line)
		}
	}
	for _, device := range []string{"d1", "d2"} {
		for _, file := range []string{device + "-shot.png", device + "-take/video.mp4"} {
			if info, err := os.Stat(filepath.Join(out, file)); err != nil || info.Size() != testOutputSize {
				t.Errorf("%s: %v %v", file, info, err)
			}
		}
	}
	core.mu.Lock()
	defer core.mu.Unlock()
	if len(core.origins) != 4 || len(core.remote) != 0 || core.parked != 0 {
		t.Fatalf("core calls %v, taken for serve's %v, %d outputs parked", core.origins, core.remote, core.parked)
	}
	want := []string{"t mcp:execute d1 start", "t mcp:execute d1 ok", "t mcp:execute d2 start", "t mcp:execute d2 ok"}
	got := audit.tools()
	if len(got) != 8 || !slices.Equal(got[:4], want) {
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
// read as serve's, the core would park every artifact over 4 MiB as an output the local front cannot fetch.
func TestRV1685ServedMCPToolCallsAreNotServeOrigin(t *testing.T) {
	t.Setenv(session.PipeEnv, "id") // what MCPPipe gives the front
	dir := t.TempDir()
	self, mark := filepath.Join(dir, "frostline"), filepath.Join(dir, "env")
	script := "#!/bin/sh\n[ \"$1\" = --json ] || exit 0\nenv > " + mark + ".new && mv " + mark + ".new " + mark + "\necho '{\"ok\":true}'\n"
	if err := os.WriteFile(self, []byte(script), 0o700); err != nil { //nolint:gosec // a test's own program
		t.Fatal(err)
	}
	request := `{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"execute","arguments":{"script":"return 1"}}}` + "\n"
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
	pipe := &serve.MCPPipe{Dir: sockDir, Member: "t", Audit: audit}
	t.Cleanup(func() { pipe.Wait(); stop(); <-served })
	return pipe
}

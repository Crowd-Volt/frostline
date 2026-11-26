//go:build linux

package main

import (
	"io"
	"log/slog"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/cli/remote"
	"frostline/cli/serve"
	"frostline/cli/session"
)

// `frostline mcp` through a context reaches the box's MCP pipe over the real transport: the box gets the agent's lines
// with a check file already read on this machine, and a file that is not here is answered here.
func TestRemoteMCPIsAPipe(t *testing.T) {
	box := t.TempDir()
	front := filepath.Join(box, "front")
	// The box's front stands in for its MCP server: it reports its argv, then echoes each request.
	if err := os.WriteFile(front, []byte("#!/bin/sh\necho \"$*\" >&2\nwhile read -r line; do printf '%s\\n' \"$line\"; done\n"), 0o700); err != nil { //nolint:gosec // a test's own program
		t.Fatal(err)
	}
	pipe := &serve.MCPPipe{Front: front, Dir: box, Audit: &auditEvents{}, Env: []string{"PATH=/usr/bin:/bin"}}
	t.Cleanup(pipe.Wait)
	tls := filepath.Join(box, "tls")
	if err := os.Mkdir(tls, 0o700); err != nil {
		t.Fatal(err)
	}
	id, err := https.LoadIdentity(t.Context(), tls, time.Now())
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

	check := filepath.Join(t.TempDir(), "login.ts")
	if err = os.WriteFile(check, []byte("return d.status()\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	list := `{"jsonrpc":"2.0","id":1,"method":"tools/list"}`
	execute := func(id, file string) string {
		return `{"jsonrpc":"2.0","id":` + id + `,"method":"tools/call","params":{"name":"execute","arguments":{"file":"` + file + `"}}}`
	}
	r := newRig(t, list+"\n"+execute("2", check)+"\n"+execute("3", check+".gone.ts")+"\n")
	r.save(t, "box", "d1")
	r.app.dial = func(remote.Resolved) (remoteCaller, error) {
		return remote.Dial(&remote.Resolved{Context: remote.Context{URL: ts.URL, Pin: id.Pin.String()}, Token: loginToken}, https.Build{Target: "linux-arm64"}, t.TempDir())
	}
	if code := r.run(t, "mcp", "--keep", "--grace", "30"); code != 0 {
		t.Fatalf("exit %d: %s %s", code, r.stdout, r.stderr)
	}
	if got := r.stderr.String(); got != "--device=d1 mcp --client-files --keep --grace=30\n" {
		t.Fatalf("the box ran %q", got)
	}
	lines := strings.Split(strings.TrimSpace(r.stdout.String()), "\n")
	if len(lines) != 3 {
		t.Fatalf("the agent read %q", lines)
	}
	all := r.stdout.String()
	for _, want := range []string{list + "\n", `"script":"return d.status()\n"`, `"source":"login.ts"`, `"id":3`, `\"error\":\"file-not-found\"`} {
		if !strings.Contains(all, want) {
			t.Errorf("the agent's lines lack %q: %s", want, all)
		}
	}
	if strings.Contains(all, `"file"`) {
		t.Errorf("a file path reached the box: %s", all)
	}
	if *r.local != 0 {
		t.Fatal("the pipe ran something locally")
	}

	for _, args := range [][]string{{"mcp", "call", "search"}, {"mcp", "--list-tools"}, {"mcp", "--grace", "soon"}} {
		if code := r.run(t, args...); code != 2 {
			t.Errorf("%v: exit %d %s", args, code, r.stderr)
		}
	}
}

// serve ends a cut session by closing its input and sending SIGTERM. The MCP server under serve then stops its running
// tool call, which has its own process group and so is not reached by the signal itself.
func TestServedMCPStopsItsToolCallOnSIGTERM(t *testing.T) {
	dir := t.TempDir()
	self, mark := filepath.Join(dir, "frostline"), filepath.Join(dir, "pid")
	// The keeper is started from the same program: only a tool call (argv starts with --json) stays.
	script := "#!/bin/sh\n[ \"$1\" = --json ] || exit 0\necho $$ > " + mark + ".new && mv " + mark + ".new " + mark + "\nexec sleep 60\n"
	if err := os.WriteFile(self, []byte(script), 0o700); err != nil { //nolint:gosec // a test's own program
		t.Fatal(err)
	}
	input, agent := io.Pipe()
	app, stdout, stderr := mcpApp(t, t.TempDir(), self, "")
	app.stdin = input
	env := app.getenv
	app.getenv = func(k string) string {
		if k == session.PipeEnv {
			return "id"
		}
		return env(k)
	}
	done := make(chan int, 1)
	go func() { done <- app.run(t.Context(), []string{"mcp"}) }()
	request := `{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"execute","arguments":{"script":"return 1"}}}` + "\n"
	if _, err := io.WriteString(agent, request); err != nil {
		t.Fatal(err)
	}
	var pid int
	for deadline := time.Now().Add(10 * time.Second); pid == 0; time.Sleep(10 * time.Millisecond) {
		if data, err := os.ReadFile(mark); err == nil { //nolint:gosec // the test's own file
			if pid, err = strconv.Atoi(strings.TrimSpace(string(data))); err != nil {
				t.Fatal(err)
			}
		} else if time.Now().After(deadline) {
			t.Fatalf("the tool call did not start: %s", stderr)
		}
	}
	t.Cleanup(func() { _ = syscall.Kill(pid, syscall.SIGKILL) })
	_ = agent.Close()
	if err := syscall.Kill(os.Getpid(), syscall.SIGTERM); err != nil { // the server under test is this process
		t.Fatal(err)
	}
	select {
	case code := <-done:
		if code != 0 || !strings.Contains(stdout.String(), "timed out") {
			t.Fatalf("exit %d: %s %s", code, stdout, stderr)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("the server waited for its tool call")
	}
	if err := syscall.Kill(pid, 0); err == nil {
		t.Fatal("the tool call outlived the server")
	}
}

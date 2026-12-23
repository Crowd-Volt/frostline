//go:build linux

package main

import (
	"bytes"
	"context"
	"fmt"
	"io"
	"log/slog"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/cli/remote"
	"frostline/schema"
	"frostline/session"
)

// remoteBox serves the box's MCP pipe (a broker around front) over the real transport and returns the dial of a context to it.
func remoteBox(t *testing.T, front, box string) func(remote.Resolved) (remoteCaller, error) {
	t.Helper()
	pipe := mcpBrokerPipe(t, front, box, &auditEvents{}, []string{"PATH=/usr/bin:/bin"})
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
	return func(remote.Resolved) (remoteCaller, error) {
		return remote.Dial(&remote.Resolved{Context: remote.Context{URL: ts.URL, Pin: id.Pin.String()}, Token: loginToken}, https.Build{Target: "linux-arm64"}, t.TempDir())
	}
}

// `frostline mcp` through a context reaches the box's MCP pipe over the real transport: the box gets the agent's lines
// with a check file already read on this machine, and a file that is not here is answered here.
func TestRemoteMCPIsAPipe(t *testing.T) {
	box := t.TempDir()
	front := filepath.Join(box, "front")
	// The box's front stands in for its MCP server: it reports its argv, then echoes each request.
	if err := os.WriteFile(front, []byte("#!/bin/sh\necho \"$*\" >&2\nwhile read -r line; do printf '%s\\n' \"$line\"; done\n"), 0o700); err != nil { //nolint:gosec // a test's own program
		t.Fatal(err)
	}
	dial := remoteBox(t, front, box)
	project := t.TempDir()
	t.Chdir(project) // the agent's working folder, the one its check files are read from
	check := filepath.Join(project, "login.ts")
	if err := os.WriteFile(check, []byte("return d.status()\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	list := `{"jsonrpc":"2.0","id":1,"method":"tools/list"}`
	execute := func(id, file string) string {
		return `{"jsonrpc":"2.0","id":` + id + `,"method":"tools/call","params":{"name":"execute","arguments":{"file":"` + file + `"}}}`
	}
	r := newRig(t, list+"\n"+execute("2", check)+"\n"+execute("3", check+".gone.ts")+"\n")
	r.save(t, "box", "d1")
	closed := 0
	r.app.dial = func(rc remote.Resolved) (remoteCaller, error) {
		c, err := dial(rc)
		return &sshCaller{remoteCaller: c, closed: &closed}, err
	}
	if code := r.run(t, "mcp", "--keep", "--grace", "30"); code != 0 {
		t.Fatalf("exit %d: %s %s", code, r.stdout, r.stderr)
	}
	if closed != 1 { // a connected box's ssh master (a shell there) ends with the agent's session
		t.Fatalf("the ssh master was closed %d times", closed)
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

	for _, args := range [][]string{{"mcp", "--list-tools"}, {"mcp", "--grace", "soon"}} {
		if code := r.run(t, args...); code != 2 {
			t.Errorf("%v: exit %d %s", args, code, r.stderr)
		}
	}
}

// sshCaller is a connected box's caller: it has an ssh master to close.
type sshCaller struct {
	remoteCaller
	closed *int
}

func (c *sshCaller) CloseSSH(context.Context) { *c.closed++ }

// BUG-skill-copies-never-refresh: on a laptop, `frostline mcp` through a context brings this machine's skill copy to the text of
// this front, which `frostline update` replaced; the box is sent nothing about it.
func TestRemoteMCPRefreshesThisMachinesSkill(t *testing.T) {
	box := t.TempDir()
	front := filepath.Join(box, "front")
	if err := os.WriteFile(front, []byte("#!/bin/sh\nwhile read -r line; do printf '%s\\n' \"$line\"; done\n"), 0o700); err != nil { //nolint:gosec // a test's own program
		t.Fatal(err)
	}
	r := newRig(t, "")
	r.save(t, "box", "")
	r.app.dial = remoteBox(t, front, box)
	home := t.TempDir()
	skill := writeOldSkill(t, home)
	getenv := r.app.getenv
	r.app.getenv = func(key string) string {
		if key == "HOME" {
			return home
		}
		return getenv(key)
	}
	if code := r.run(t, "mcp"); code != 0 {
		t.Fatalf("exit %d: %s %s", code, r.stdout, r.stderr)
	}
	if got, err := os.ReadFile(skill); err != nil || string(got) != schema.AgentSkillText() { //nolint:gosec // the test's own folder
		t.Fatalf("%v %.60q %s", err, got, r.stderr)
	}
}

// `frostline mcp call TOOL JSON` (in `mcp --help`) works through a context: one tools/call, asked of this front's own `mcp` in that
// context, which is the pipe to the box's server. The stand-in front writes down how it was started and answers the request.
func TestMCPCallThroughAContextAsksThatContextsServer(t *testing.T) {
	dir := t.TempDir()
	self, log := filepath.Join(dir, "front"), filepath.Join(dir, "log")
	script := "#!/bin/sh\necho \"$* [config=$FROSTLINE_CONFIG|device=$FROSTLINE_DEVICE|session=$FROSTLINE_SESSION|ctx=$FROSTLINE_CONTEXT]\" >> " + log + "\n" +
		"read -r line\ncase \"$line\" in *'\"name\":\"look\"'*) ;; *) echo \"bad request: $line\" >&2; exit 3;; esac\n" +
		"echo '{\"jsonrpc\":\"2.0\",\"id\":1,\"result\":{\"content\":[{\"type\":\"text\",\"text\":\"seen\"}],\"isError\":false}}'\n"
	if err := os.WriteFile(self, []byte(script), 0o700); err != nil { //nolint:gosec // a test's own program
		t.Fatal(err)
	}
	t.Setenv("FROSTLINE_SESSION", "leaked") // the box names a context's session: a local one never reaches it
	r := newRig(t, "")
	r.app.executable = self
	r.app.getenv = os.Getenv
	r.save(t, "box", "d1")
	if code := r.run(t, "mcp", "call", "look", `{"labels":3}`); code != 0 || !strings.Contains(r.stdout.String(), `"text":"seen"`) {
		t.Fatalf("exit %d: %s %s", code, r.stdout, r.stderr)
	}
	got := lines(t, log)
	if len(got) != 1 || !strings.HasPrefix(got[0], "--context box --device d1 mcp [config="+r.conf+"|device=|session=|ctx=]") {
		t.Fatalf("the context's server was started as %q", got)
	}
	if code := r.run(t, "mcp", "call", "look", "{broken"); code != 2 || !strings.Contains(r.stdout.String(), "usage") {
		t.Fatalf("broken JSON through a context: exit %d: %s %s", code, r.stdout, r.stderr)
	}
}

func lines(t *testing.T, path string) []string {
	t.Helper()
	data, err := os.ReadFile(path) //nolint:gosec // the test's own file
	if err != nil {
		t.Fatal(err)
	}
	return strings.Split(strings.TrimSpace(string(data)), "\n")
}

// serve ends a cut session by closing its input and sending SIGTERM. The MCP server under serve then stops its running
// tool call, which has its own process group and so is not reached by the signal itself: here search's device list, a call
// the server starts as its own child (a run runs in the server's process).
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
	request := `{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"search","arguments":{"query":"tap"}}}` + "\n"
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
		if code != 0 {
			t.Fatalf("exit %d: %s %s", code, stdout, stderr)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("the server waited for its tool call")
	}
	if err := syscall.Kill(pid, 0); err == nil {
		t.Fatal("the tool call outlived the server")
	}
}

type syncBuffer struct {
	data bytes.Buffer
	mu   sync.Mutex
}

func (b *syncBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.data.Write(p)
}

func (b *syncBuffer) String() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.data.String()
}

func waitFor(t *testing.T, out *syncBuffer, want string) {
	t.Helper()
	for deadline := time.Now().Add(10 * time.Second); !strings.Contains(out.String(), want); time.Sleep(5 * time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatalf("the agent never read %q: %s", want, out.String())
		}
	}
}

// REVIEW-1818 B1, end to end: a context with no device, so the box gives the session its own device (a-s1) and says so in its
// first answer. rn and net then run on that device, never on the context's default; and when the agent's input ends,
// the forwards and the RN session it started are ended on that device.
func TestRemoteMCPMachineToolsRunOnTheSessionsDeviceAndEndWithIt(t *testing.T) {
	box := t.TempDir()
	front := filepath.Join(box, "front")
	// The box's front stands in for its MCP server: it answers initialize with the session's device in the instructions.
	boxScript := `#!/bin/sh
while read -r line; do
case "$line" in
*'"initialize"'*) printf '{"jsonrpc":"2.0","id":1,"result":{"instructions":"Use execute.\\nAgent session s1 uses device a-s1. Reconnect with frostline mcp --session s1."}}\n';;
*) printf '%s\n' "$line";;
esac
done
`
	if err := os.WriteFile(front, []byte(boxScript), 0o700); err != nil { //nolint:gosec // a test's own program
		t.Fatal(err)
	}
	local := filepath.Join(t.TempDir(), "machine-front")
	log := filepath.Join(t.TempDir(), "log")
	// The machine's front answers as the real one does: the forward's daemon and the RN session's keeper are named, and status
	// reports them, so the end of the session finds them still the agent's.
	machineFront := `#!/bin/sh
echo "$* [$FROSTLINE_DEVICE|$FROSTLINE_FORWARD_ADDED_BY]" >> ` + log + `
case "$*" in
*"net forward 8081"*) echo '{"ok":true,"forward":{"id":"8081","pid":4242,"since":1.5}}';;
*"net status"*) echo '{"ok":true,"carried":[{"id":"8081","pid":4242,"since":1.5}]}';;
*"rn up"*) echo '{"ok":true,"keeper_pid":777}';;
*"rn status"*) echo '{"ok":true,"keeper_pid":777}';;
*) echo '{"ok":true}';;
esac
`
	if err := os.WriteFile(local, []byte(machineFront), 0o700); err != nil { //nolint:gosec // a test's own program
		t.Fatal(err)
	}
	agent, input := io.Pipe()
	r := newRig(t, "")
	out := &syncBuffer{}
	r.app.stdin, r.app.stdout, r.app.executable = agent, out, local
	r.save(t, "box", "") // no device: the session has its own
	r.app.dial = remoteBox(t, front, box)
	done := make(chan int, 1)
	go func() { done <- r.app.run(t.Context(), []string{"mcp"}) }()
	call := func(id int, tool, arguments string) string {
		return fmt.Sprintf(`{"jsonrpc":"2.0","id":%d,"method":"tools/call","params":{"name":%q,"arguments":%s}}`+"\n", id, tool, arguments)
	}
	send := func(line string) {
		t.Helper()
		if _, err := io.WriteString(input, line); err != nil {
			t.Fatal(err)
		}
	}
	send(`{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"t","version":"1"}}}` + "\n")
	waitFor(t, out, "uses device a-s1")
	send(call(2, "rn", `{"action":"up","app":"RnShell"}`))
	send(call(3, "net", `{"action":"forward","port":8081}`))
	send(call(4, "net", `{"action":"status"}`))
	waitFor(t, out, `"id":4`)
	_ = input.Close() // the agent goes away
	select {
	case code := <-done:
		if code != 0 {
			t.Fatalf("exit %d: %s", code, out.String())
		}
	case <-time.After(20 * time.Second):
		t.Fatal("the session did not end")
	}
	got, err := os.ReadFile(log) //nolint:gosec // the test's own file
	if err != nil {
		t.Fatal(err)
	}
	want := []string{
		"--context box --device a-s1 device claim s1 --json [|]",
		"--context box --device a-s1 rn up --running-metro RnShell --json [|]",
		"--context box --device a-s1 net forward 8081 --json [|]",
		"--context box --device a-s1 net status --json [|]",
		"--context box --device a-s1 net status --json [|]",
		"--context box --device a-s1 net forward 8081 --end --json [|]",
		"--context box --device a-s1 rn status --json [|]",
		"--context box --device a-s1 rn down --json [|]",
	}
	if lines := strings.Split(strings.TrimSpace(string(got)), "\n"); !slices.Equal(lines, want) {
		t.Fatalf("the machine front ran:\n%s\nwant:\n%s", strings.Join(lines, "\n"), strings.Join(want, "\n"))
	}
}

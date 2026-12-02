//go:build linux

package serve

import (
	"context"
	"errors"
	"net"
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
)

// fwdAudit records what the forward pipe audits.
type fwdAudit struct {
	events []https.Event
	mu     sync.Mutex
}

func (a *fwdAudit) Record(ev *https.Event) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.events = append(a.events, *ev)
}

func (a *fwdAudit) outcomes() []string {
	a.mu.Lock()
	defer a.mu.Unlock()
	var out []string
	for i := range a.events {
		out = append(out, a.events[i].Outcome)
	}
	return out
}

// fwdBox is a box whose `forward agent` goes to a broker (in this process, for the account's own cgroup) that runs script as the
// member's own agent; the script prints its arguments as the agent would receive them.
func fwdBox(t *testing.T, script string, with ...func(*ForwardPipe, *Broker)) (*box, *ForwardPipe) {
	t.Helper()
	dir, err := os.MkdirTemp("/tmp", "fwd")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	agent := filepath.Join(dir, "agent")
	if err = os.WriteFile(agent, []byte("#!/bin/sh\n"+script), 0o700); err != nil { //nolint:gosec // a test's own program
		t.Fatal(err)
	}
	broker := &Broker{Kit: "/kit", State: "/state", Grace: 400 * time.Millisecond, Cgroup: peerCgroup(os.Getpid()),
		Env: []string{"PATH=/usr/bin:/bin"},
		Launch: func(kit, state string, argv []string) (string, []string, []string) {
			return agent, argv, []string{"PATH=/usr/bin:/bin", "SSH_ORIGINAL_COMMAND=x", "UNLISTED=1", "FROSTLINE_HOME=" + kit, "FROSTLINE_STATE=" + state, "XDG_RUNTIME_DIR=/run/user/1"}
		}}
	sock := filepath.Join(dir, "forward.sock")
	pipe := &ForwardPipe{Socket: sock, Audit: &fwdAudit{}}
	for _, change := range with {
		change(pipe, broker)
	}
	listener, err := net.ListenUnix("unix", &net.UnixAddr{Name: sock, Net: "unix"})
	if err != nil {
		t.Fatal(err)
	}
	ctx, stop := context.WithCancel(context.Background())
	served := make(chan struct{})
	go func() { _ = broker.Serve(ctx, listener); close(served) }()
	t.Cleanup(func() { pipe.Wait(); stop(); <-served })
	return newBox(t, false, func(c *https.Config) { c.Pipes = map[wire.VerbName]https.Pipe{"forward agent": pipe} }), pipe
}

func fwdCall(args string, device wire.DeviceID) *wire.Call {
	call := e2eCall("forward", device)
	call.Args = []byte(args)
	return call
}

func TestForwardPipeCarriesAnAgent(t *testing.T) {
	b, _ := fwdBox(t, `echo "argv: $*" >&2
env | grep -E '^(SSH|UNLISTED|FROSTLINE|XDG)' | sort >&2
while read -r line; do echo "got $line"; done
exit 3
`)
	pinned := b.token(t, "laptop", []wire.DeviceID{"d1"}, ScopeForward)
	var stdout, stderr syncBuffer
	exit, err := pinned.Call(context.Background(), fwdCall(`{"action":"agent","id":"rn-8081","port":8081,"name":"api.test","localhost":true,"why":null,"hard_timeout":null}`, ""), nil,
		https.Streams{Stdin: strings.NewReader("one\ntwo\n"), Stdout: &stdout, Stderr: &stderr}, nil, nil)
	if err != nil || exit.Code != 3 {
		t.Fatalf("forward: %v %+v %s", err, exit, stderr.String())
	}
	if stdout.String() != "got one\ngot two\n" {
		t.Fatalf("stdout %q", stdout.String())
	}
	// the pin forced the device, which is the front's own option before `forward agent`; no SSH_ORIGINAL_COMMAND or other variable
	// reaches the agent, and the kit's own variables and the runtime directory do
	want := "argv: --device d1 forward agent --id rn-8081 --port 8081 --name api.test --localhost\nFROSTLINE_HOME=/kit\nFROSTLINE_STATE=/state\nXDG_RUNTIME_DIR=/run/user/1\n"
	if stderr.String() != want {
		t.Fatalf("stderr:\n%s", stderr.String())
	}
}

func TestForwardPipeRefusals(t *testing.T) {
	mark := filepath.Join(t.TempDir(), "ran")
	b, _ := fwdBox(t, "touch "+mark+"\n")
	for name, c := range map[string]struct {
		client *https.Client
		args   string
		device wire.DeviceID
	}{
		"a drive token":         {b.token(t, "driver", nil, ScopeDrive), `{"action":"agent","id":"a","port":1}`, ""},
		"another device":        {b.token(t, "pinned", []wire.DeviceID{"d1"}, ScopeForward), `{"action":"agent","id":"a","port":1}`, "d2"},
		"a pinned install only": {b.token(t, "inst", []wire.DeviceID{"d1"}, ScopeInstall), `{"action":"agent","id":"a","port":1}`, ""},
	} {
		_, err := run(c.client, fwdCall(c.args, c.device))
		var refused *https.RemoteError
		if !errors.As(err, &refused) || refused.Kind != https.KindScope {
			t.Errorf("%s: %v, want a scope refusal", name, err)
		}
	}
	member := b.token(t, "member", nil, ScopeForward)
	for _, args := range []string{`{"action":"agent","id":"A","port":1}`, `{"action":"agent","id":"a","port":0}`, `{"action":"agent","id":"a","port":70000}`,
		`{"action":"agent"}`, `{"action":"agent","id":"a","port":1,"name":"bad name"}`, `{"action":"agent","id":"a","port":1,"deadline":5}`,
		`{"action":"agent","id":"a","port":1,"name":"a;b"}`, `{"action":"agent","id":"--device","port":1}`} {
		var stderr syncBuffer
		exit, err := member.Call(context.Background(), fwdCall(args, ""), nil, https.Streams{Stdout: os.Stdout, Stderr: &stderr}, nil, nil)
		if err != nil || exit.Code != 2 {
			t.Errorf("%s: %v %+v %s", args, err, exit, stderr.String())
		}
	}
	if _, err := os.Stat(mark); err == nil {
		t.Fatal("a refused forward started the agent")
	}
}

func TestForwardPipeLimitAndCut(t *testing.T) {
	dir := t.TempDir()
	pidFile := filepath.Join(dir, "pid")
	b, pipe := fwdBox(t, `echo $$ > `+pidFile+`
trap '' TERM
while :; do sleep 0.1; done
`, func(p *ForwardPipe, _ *Broker) { p.PerToken = 1 })
	member := b.token(t, "member", nil, ScopeForward)
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() {
		_, err := member.Call(ctx, fwdCall(`{"action":"agent","id":"a","port":1}`, ""), nil, https.Streams{Stdin: strings.NewReader(""), Stdout: os.Stdout, Stderr: os.Stderr}, nil, nil)
		done <- err
	}()
	var pid int
	for deadline := time.Now().Add(5 * time.Second); pid == 0 && time.Now().Before(deadline); time.Sleep(10 * time.Millisecond) {
		if data, err := os.ReadFile(pidFile); err == nil { //nolint:gosec // the test's own file
			pid = atoi(strings.TrimSpace(string(data)))
		}
	}
	if pid == 0 {
		t.Fatal("the agent never started")
	}
	_, err := run(member, fwdCall(`{"action":"agent","id":"b","port":2}`, ""))
	var refused *https.RemoteError
	if !errors.As(err, &refused) || refused.Kind != https.KindLimit {
		t.Fatalf("a second forward of one token: %v, want a limit refusal", err)
	}
	cancel() // a dropped client: the agent ignores SIGTERM, so it takes SIGKILL after Grace
	<-done
	for deadline := time.Now().Add(5 * time.Second); time.Now().Before(deadline); time.Sleep(20 * time.Millisecond) {
		if syscall.Kill(pid, 0) != nil {
			pipe.Wait()
			return
		}
	}
	t.Fatalf("the agent (pid %d) outlived its connection", pid)
}

func atoi(s string) int {
	n := 0
	for _, r := range s {
		if r < '0' || r > '9' {
			return 0
		}
		n = n*10 + int(r-'0')
	}
	return n
}

// An agent that ignores TERM and is blocked reading its input ends when the broker closes that input: EOF, not a signal, is what
// ends an agent (REVIEW-1704 S3).
func TestForwardBrokerEndsAnAgentThroughItsInput(t *testing.T) {
	dir := t.TempDir()
	started, done := filepath.Join(dir, "started"), filepath.Join(dir, "done")
	b, pipe := fwdBox(t, `trap '' TERM
touch `+started+`
read -r line
touch `+done+`
`, func(_ *ForwardPipe, br *Broker) { br.Grace = time.Minute })
	member := b.token(t, "member", nil, ScopeForward)
	ctx, cancel := context.WithCancel(context.Background())
	finished := make(chan error, 1)
	go func() {
		_, err := member.Call(ctx, fwdCall(`{"action":"agent","id":"a","port":1}`, ""), nil, https.Streams{Stdin: strings.NewReader(""), Stdout: os.Stdout, Stderr: os.Stderr}, nil, nil)
		finished <- err
	}()
	for deadline := time.Now().Add(5 * time.Second); time.Now().Before(deadline); time.Sleep(10 * time.Millisecond) {
		if _, err := os.Stat(started); err == nil {
			break
		}
	}
	cancel()
	<-finished
	pipe.Wait()
	for deadline := time.Now().Add(5 * time.Second); time.Now().Before(deadline); time.Sleep(10 * time.Millisecond) {
		if _, err := os.Stat(done); err == nil {
			return
		}
	}
	t.Fatal("the agent did not end when its input closed (a minute of grace would be the only other way)")
}

// The pipe records a forward when it starts and again when it ends, and a pipe without an auditor opens nothing.
func TestForwardPipeAuditsStartAndEnd(t *testing.T) {
	b, pipe := fwdBox(t, "exit 0\n")
	member := b.token(t, "member", nil, ScopeForward)
	if _, err := run(member, fwdCall(`{"action":"agent","id":"a","port":1}`, "")); err != nil {
		t.Fatal(err)
	}
	pipe.Wait()
	recorder, _ := pipe.Audit.(*fwdAudit)
	if got := strings.Join(recorder.outcomes(), ","); got != "started,ended" {
		t.Fatalf("audit: %q", got)
	}
	pipe.Audit = nil
	if _, err := pipe.Open(context.Background(), https.Grant{Name: "x"}); !errors.Is(err, errNoForwardAuditor) {
		t.Fatalf("an unaudited pipe opened: %v", err)
	}
}

// The broker serves its own member's serve unit and nothing else, and checks the words again: a peer in another cgroup gets
// nothing, and a request serve's own check would have refused never starts the command.
func TestForwardBrokerRefusesAStrangerAndBadWords(t *testing.T) {
	mark := filepath.Join(t.TempDir(), "ran")
	b, _ := fwdBox(t, "touch "+mark+"\n", func(_ *ForwardPipe, br *Broker) { br.Cgroup = "0::/somewhere/else" })
	member := b.token(t, "member", nil, ScopeForward)
	var stderr syncBuffer
	exit, err := member.Call(context.Background(), fwdCall(`{"action":"agent","id":"a","port":1}`, ""), nil, https.Streams{Stdout: os.Stdout, Stderr: &stderr}, nil, nil)
	if err != nil || exit.Code != 1 || !strings.Contains(stderr.String(), "without an answer from its broker") {
		t.Fatalf("a stranger's forward: %v %+v %q", err, exit, stderr.String())
	}
	if _, err = ParseForwardWords([]string{"--id", "a", "--port", "1", "--rm-rf", "x"}); err == nil {
		t.Fatal("an option the agent call does not carry was accepted")
	}
	if _, err = ParseForwardWords([]string{"--id", "a", "--port", "1", "--port", "2"}); err == nil {
		t.Fatal("a repeated option was accepted")
	}
	if _, statErr := os.Stat(mark); statErr == nil {
		t.Fatal("a refused request started the command")
	}
}

// peerCgroup is the cgroup line of a process (cgroup v2), the one the broker requires of its peer.
func peerCgroup(pid int) string {
	data, err := os.ReadFile("/proc/" + strconv.Itoa(pid) + "/cgroup")
	if err != nil {
		return ""
	}
	return strings.TrimSuffix(string(data), "\n")
}

// The agent's argv is the front's own: the device is the front's global option, then `forward agent` and its flags. No device, no option.
func TestForwardWordsMakeTheFrontsArgv(t *testing.T) {
	w := ForwardWords{Device: "d1", ID: "rn-8081", Port: 8081, Name: "api.test", Localhost: true}
	if got, want := strings.Join(w.AgentArgv(), " "), "--device d1 forward agent --id rn-8081 --port 8081 --name api.test --localhost"; got != want {
		t.Fatalf("AgentArgv %q, want %q", got, want)
	}
	if got, want := strings.Join(w.Argv(), " "), "--device d1 --id rn-8081 --port 8081 --name api.test --localhost"; got != want {
		t.Fatalf("Argv %q, want %q", got, want)
	}
	if got, want := strings.Join((ForwardWords{ID: "a", Port: 1}).AgentArgv(), " "), "forward agent --id a --port 1"; got != want {
		t.Fatalf("AgentArgv without a device %q, want %q", got, want)
	}
	back, err := ParseForwardWords(w.Argv())
	if err != nil || back != w {
		t.Fatalf("the words do not survive serve's hop: %+v %v", back, err)
	}
}

// Without the launcher's unit the agent starts through the kit's Python client, as the account, with the kit's own variables and
// no sudo anywhere in the command.
func TestAgentCommandFallsBackToTheLegacyClient(t *testing.T) {
	if _, err := os.Stat("/etc/systemd/user/frostline-core.service"); err == nil {
		t.Skip("this box runs the core under the launcher: agentCommand would start it")
	}
	path, args, env := agentCommand("/kit", "/state", []string{"--device", "d1", "forward", "agent", "--id", "a", "--port", "1"})
	if path != "/usr/bin/python3" || strings.Join(args, " ") != "-B /kit/stack/tools/frostline_client.py --device d1 forward agent --id a --port 1" {
		t.Fatalf("command %s %v", path, args)
	}
	if !slices.Contains(env, "FROSTLINE_HOME=/kit") || !slices.Contains(env, "FROSTLINE_STATE=/state") || !slices.Contains(env, "FROSTLINE_WRAPPER=/usr/local/bin/frostline") {
		t.Fatalf("env %v", env)
	}
	for _, word := range append(args, path) {
		if strings.Contains(word, "sudo") {
			t.Fatalf("a sudo in the agent's command: %v", args)
		}
	}
}

func TestBrokerSocketsAreInTheMembersRuntimeDirectory(t *testing.T) {
	t.Setenv("XDG_RUNTIME_DIR", "/run/user/1001/")
	if RuntimeDir() != "/run/user/1001" || MCPSocket(RuntimeDir()) != "/run/user/1001/frostline/mcp.sock" || ForwardSocket(RuntimeDir()) != "/run/user/1001/frostline/forward.sock" {
		t.Fatalf("%s %s %s", RuntimeDir(), MCPSocket(RuntimeDir()), ForwardSocket(RuntimeDir()))
	}
	t.Setenv("XDG_RUNTIME_DIR", "")
	if got, want := RuntimeDir(), "/run/user/"+strconv.Itoa(os.Getuid()); got != want {
		t.Fatalf("RuntimeDir() = %q, want %q", got, want)
	}
}

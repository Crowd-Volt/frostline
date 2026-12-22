//go:build linux

package serve

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/schema"
)

// pipeBox is a box whose mcp verb goes to a broker (in this process, for the account's own cgroup) that runs script as the front.
func pipeBox(t *testing.T, script string, with ...func(*MCPPipe, *https.Config)) (*box, *MCPPipe) {
	t.Helper()
	return pipeBoxWith(t, script, nil, with...)
}

func pipeBoxWith(t *testing.T, script string, tweak func(*MCPBroker), with ...func(*MCPPipe, *https.Config)) (*box, *MCPPipe) {
	t.Helper()
	var changes []func(*MCPBroker)
	if tweak != nil {
		changes = append(changes, tweak)
	}
	pipe := mcpRig(t, script, changes...)
	return newBox(t, false, func(c *https.Config) {
		pipe.Audit = c.Audit
		c.Pipes = map[wire.VerbName]https.Pipe{"mcp": pipe}
		for _, change := range with {
			change(pipe, c)
		}
	}), pipe
}

// mcpRig is a broker (in this process, for the account's own cgroup) that runs script as the front, and the pipe that reaches it.
func mcpRig(t *testing.T, script string, tweak ...func(*MCPBroker)) *MCPPipe {
	t.Helper()
	dir, err := os.MkdirTemp("/tmp", "mcp")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	front := filepath.Join(dir, "front")
	if err = writeExec(front, []byte("#!/bin/sh\n"+script), 0o700); err != nil {
		t.Fatal(err)
	}
	broker := &MCPBroker{Front: front, Dir: dir, Grace: 500 * time.Millisecond, Cgroup: peerCgroup(os.Getpid()),
		Env: []string{"PATH=/usr/bin:/bin", "UNLISTED=yes", "LC_ALL=C",
			"FROSTLINE_STATE=/state", "FROSTLINE_MCP_RUN_AUTH={}", "SSH_ORIGINAL_COMMAND=x", "FROSTLINE_CONTEXT=elsewhere", "FROSTLINE_SERVE_CHILD=1",
			"FROSTLINE_JOURNAL_VIA=x", "FROSTLINE_GATED=1", "FROSTLINE_CHILD_ENV_DYLD_INSERT_LIBRARIES=x", "FROSTLINE_SERVE_PIPE=old"}}
	for _, change := range tweak {
		change(broker)
	}
	pipe := &MCPPipe{Socket: filepath.Join(dir, "t.sock"), Grace: 500 * time.Millisecond}
	listener, err := net.ListenUnix("unix", &net.UnixAddr{Name: filepath.Join(dir, "t.sock"), Net: "unix"})
	if err != nil {
		t.Fatal(err)
	}
	ctx, stop := context.WithCancel(context.Background())
	served := make(chan struct{})
	go func() { _ = broker.Serve(ctx, listener); close(served) }()
	t.Cleanup(func() { pipe.Wait(); stop(); <-served }) // registered before the server's own cleanup, so it runs after the server closed
	return pipe
}

// writeExec is os.WriteFile for a file that a test then runs. Tests run in parallel and start processes: a child forked
// while the file is open for writing holds that descriptor until its exec, and running the file meanwhile fails with
// "text file busy" (golang/go#22315). Holding the fork lock keeps every fork out until the file is closed. (12-11: the
// broker's start of a front failed so, "the box could not start the MCP server", in parallel subtests on a loaded runner.)
func writeExec(path string, data []byte, mode os.FileMode) error {
	syscall.ForkLock.RLock()
	defer syscall.ForkLock.RUnlock()
	return os.WriteFile(path, data, mode) //nolint:wrapcheck // the caller reports it as os.WriteFile's
}

type syncBuffer struct {
	b  bytes.Buffer
	mu sync.Mutex
}

func (s *syncBuffer) Write(p []byte) (int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.b.Write(p)
}

func (s *syncBuffer) String() string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.b.String()
}

func mcpCall(args string, device wire.DeviceID) *wire.Call {
	call := e2eCall("mcp", device)
	call.Args = []byte(args)
	return call
}

func TestMCPPipeCarriesASession(t *testing.T) {
	b, pipe := pipeBox(t, `echo "argv: $*" >&2
env | grep -E '^(FROSTLINE|SSH|UNLISTED|LC_)' | sed -E 's/^(FROSTLINE_SERVE_PIPE)=[A-Z2-7]{26}$/\1=ID/' | sort >&2
basename "$PWD" | cut -c1-9 >&2
while read -r line; do echo "got $line"; done
exit 3
`)
	admin := b.token(t, "everything", nil, ScopeAdmin)
	var stdout, stderr syncBuffer
	big := strings.Repeat("x", 3<<19) // longer than a frame either way
	exit, err := admin.Call(context.Background(), mcpCall(`{"session":"agent-1","keep":true,"grace":30}`, "d1"), nil,
		https.Streams{Stdin: strings.NewReader("one\n" + big + "\n"), Stdout: &stdout, Stderr: &stderr}, nil, nil)
	if err != nil || exit.Code != 3 {
		t.Fatalf("session: %v %+v %s", err, exit, stderr.String())
	}
	if stdout.String() != "got one\ngot "+big+"\n" {
		t.Fatalf("stdout is %d bytes", len(stdout.String()))
	}
	want := "argv: --device=d1 mcp --client-files --session=agent-1 --keep --grace=30\n" +
		"FROSTLINE_SERVE_PIPE=ID\nFROSTLINE_SERVE_PIPE_AUDIT=3\nFROSTLINE_STATE=/state\nLC_ALL=C\nmcp-sessi\n"
	if stderr.String() != want {
		t.Fatalf("stderr:\n%s", stderr.String())
	}
	audited := false
	for deadline := time.Now().Add(5 * time.Second); !audited && time.Now().Before(deadline); time.Sleep(10 * time.Millisecond) {
		for _, line := range readAudit(t, b.audit) {
			audited = audited || (line["verb"] == "mcp" && line["token"] == "everything" && line["outcome"] == "exit")
		}
	}
	if !audited {
		t.Fatal("the session is not in the audit log")
	}
	if left, err := filepath.Glob(filepath.Join(filepath.Dir(pipe.Socket), "mcp-session-*")); err != nil || len(left) != 0 {
		t.Fatalf("session folders left: %v %v", left, err)
	}
}

func TestMCPPipeRefusals(t *testing.T) {
	mark := filepath.Join(t.TempDir(), "ran")
	b, _ := pipeBox(t, "touch "+mark+"\n")
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	policy, err := NewPolicy(&cat)
	if err != nil {
		t.Fatal(err)
	}
	// A pinned grant with the admin scope (an old token file; the store no longer makes one) is admitted by its drive scope,
	// as a pinned drive token: the session's tool calls hold that token's drive scope and its device pin, never admin.
	old := https.Grant{Name: "old", Scopes: []https.Scope{ScopeAdmin, ScopeDrive}, Devices: []wire.DeviceID{"d1"}}
	if err = policy.Admit(context.Background(), old, mcpCall(`{}`, "d1")); err != nil {
		t.Errorf("a pinned admin grant with drive: %v", err)
	}
	// A token with no drive scope is refused: forward and install carry nothing an MCP session needs, and a Code Mode policy
	// does not know the forward scope.
	for name, scope := range map[string]https.Scope{"a forward token": ScopeForward, "an install token": ScopeInstall} {
		if err = policy.Admit(context.Background(), https.Grant{Name: "x", Scopes: []https.Scope{scope}}, mcpCall(`{}`, "")); !errors.Is(err, https.ErrScope) {
			t.Errorf("%s: %v, want a scope refusal", name, err)
		}
	}
	forward := b.token(t, "forwarder", nil, ScopeForward)
	if _, err = run(forward, mcpCall(`{}`, "")); err == nil {
		t.Error("a forward token opened an MCP session")
	}
	admin := b.token(t, "everything", nil, ScopeAdmin)
	for _, args := range []string{`{"session":"../x"}`, `{"session":"--keep"}`, `{"argv":["serve"]}`} {
		var stderr syncBuffer
		exit, err := admin.Call(context.Background(), mcpCall(args, ""), nil, https.Streams{Stdout: io.Discard, Stderr: &stderr}, nil, nil)
		if err != nil || exit.Code != 2 {
			t.Errorf("%s: %v %+v %s", args, err, exit, stderr.String())
		}
	}
	if _, err := os.Stat(mark); err == nil {
		t.Fatal("a refused session started the front")
	}
}

// A session that does not end by itself is stopped when its token is revoked or its client goes away, also when it is
// not reading its input and ignores SIGTERM.
func TestMCPPipeStopsACutSession(t *testing.T) {
	pids := filepath.Join(t.TempDir(), "pids")
	b, pipe := pipeBox(t, `trap '' TERM
sleep 60 &
echo "$$ $!" > `+pids+`.new && mv `+pids+`.new `+pids+`
echo up
wait
`)
	for name, cut := range map[string]func(cancel context.CancelFunc){
		"revoked": func(context.CancelFunc) {
			if err := testTokens(b.tokens.dir, time.Now).Revoke(context.Background(), "revoked"); err != nil {
				t.Error(err)
			}
		},
		"dropped": func(cancel context.CancelFunc) { cancel() },
	} {
		_ = os.Remove(pids)
		client := b.token(t, name, nil, ScopeAdmin)
		ctx, cancel := context.WithCancel(context.Background())
		input, write := io.Pipe()
		done := make(chan error, 1)
		var stdout syncBuffer
		go func() {
			_, err := client.Call(ctx, mcpCall(`{}`, ""), nil, https.Streams{Stdin: input, Stdout: &stdout, Stderr: io.Discard}, nil, nil)
			done <- err
		}()
		go func() { _, _ = write.Write(bytes.Repeat([]byte("unread\n"), 100_000)) }() // more than a pipe holds
		for deadline := time.Now().Add(10 * time.Second); stdout.String() != "up\n"; time.Sleep(10 * time.Millisecond) {
			if time.Now().After(deadline) {
				t.Fatalf("%s: the session did not start", name)
			}
		}
		data, err := os.ReadFile(pids) //nolint:gosec // the test's own file
		if err != nil {
			t.Fatal(err)
		}
		begin := time.Now()
		cut(cancel)
		for _, field := range strings.Fields(string(data)) {
			pid, err := strconv.Atoi(field)
			if err != nil {
				t.Fatal(err)
			}
			for processAlive(pid) {
				if time.Since(begin) > 5*time.Second {
					_ = syscall.Kill(pid, syscall.SIGKILL)
					t.Fatalf("%s: process %d outlived its session", name, pid)
				}
				time.Sleep(10 * time.Millisecond)
			}
		}
		select {
		case err := <-done:
			if err == nil {
				t.Errorf("%s: the cut call reported success", name)
			}
		case <-time.After(5 * time.Second):
			t.Fatalf("%s: the call did not end", name)
		}
		cancel()
		_ = write.Close()
	}
	waited := make(chan struct{})
	go func() { pipe.Wait(); close(waited) }()
	select {
	case <-waited:
	case <-time.After(5 * time.Second):
		t.Fatal("a session's goroutines outlived it")
	}
}

// processAlive reports a process that exists and is not a zombie.
func processAlive(pid int) bool {
	stat, err := os.ReadFile("/proc/" + strconv.Itoa(pid) + "/stat") // #nosec G304 -- a test child's own record
	if err != nil {
		return false
	}
	_, rest, found := strings.Cut(string(stat), ") ")
	return found && !strings.HasPrefix(rest, "Z")
}

// Input a cut session had not read yet is dropped, never handed on.
func TestPipeInputDiscardDropsWhatItHolds(t *testing.T) {
	for name, c := range map[string]struct {
		end  func(*pipeIn)
		want string
	}{"ended": {(*pipeIn).close, "one two"}, "cut": {(*pipeIn).discard, ""}} {
		queue := newPipeIn(pipeStdinCap)
		queue.push([]byte("one "))
		queue.push([]byte("two"))
		c.end(queue)
		queue.push([]byte("late"))
		var got closingBuffer
		queue.drain(&got)
		if got.String() != c.want || !got.closed {
			t.Errorf("%s: wrote %q (closed %v), want %q", name, got.String(), got.closed, c.want)
		}
	}
}

type closingBuffer struct {
	bytes.Buffer
	closed bool
}

func (b *closingBuffer) Close() error { b.closed = true; return nil }

// live is a pipe session held open by the test.
type live struct {
	cancel context.CancelFunc
	write  *io.PipeWriter
	done   chan error
	exit   wire.Exit
	stdout syncBuffer
	stderr syncBuffer
}

func openSession(t *testing.T, client *https.Client) *live {
	t.Helper()
	ctx, cancel := context.WithCancel(context.Background())
	input, write := io.Pipe()
	s := &live{cancel: cancel, write: write, done: make(chan error, 1)}
	t.Cleanup(func() { cancel(); _ = write.Close() })
	go func() {
		exit, err := client.Call(ctx, mcpCall(`{}`, ""), nil, https.Streams{Stdin: input, Stdout: &s.stdout, Stderr: &s.stderr}, nil, nil)
		s.exit = exit
		s.done <- err
	}()
	return s
}

func eventually(t *testing.T, what string, ok func() bool) {
	t.Helper()
	for deadline := time.Now().Add(10 * time.Second); !ok(); time.Sleep(10 * time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatal("timed out waiting for " + what)
		}
	}
}

func (s *live) end(t *testing.T) error {
	t.Helper()
	select {
	case err := <-s.done:
		return err
	case <-time.After(10 * time.Second):
		t.Fatalf("the session did not end: %q %q", s.stdout.String(), s.stderr.String())
		return nil
	}
}

func readPids(t *testing.T, path string) []int {
	t.Helper()
	var data []byte
	eventually(t, "the pid file", func() bool {
		var err error
		data, err = os.ReadFile(path) //nolint:gosec // the test's own file
		return err == nil
	})
	var pids []int
	for _, field := range strings.Fields(string(data)) {
		pid, err := strconv.Atoi(field)
		if err != nil {
			t.Fatal(err)
		}
		pids = append(pids, pid)
		t.Cleanup(func() { _ = syscall.Kill(pid, syscall.SIGKILL) })
	}
	return pids
}

// A tool call has its own process group and the process that runs a check its own session. Every one of them ends with
// the session (REVIEW-1685 finding 3; the reviewer's probe, and its variants), however the session ends: a front that
// ignores SIGTERM, one that has already gone, and a child that dropped the environment. A session keeper stays.
func TestMCPPipeReaps(t *testing.T) {
	// The names are short: the fake core's socket lives in a folder named after the test, and its path is limited.
	for name, c := range map[string]struct {
		script string
		cut    bool
	}{
		// a call in its own session, under a front that ignores SIGTERM
		"session": {"trap '' TERM\nsetsid sleep 60 &\necho \"$!\" > P.new && mv P.new P\necho up\nwait\n", true},
		// a child that dropped the environment, and so the pipe's mark
		"no env": {"trap '' TERM\nenv -i setsid sleep 60 &\necho \"$!\" > P.new && mv P.new P\necho up\nwait\n", true},
		// left behind by a front that ended by itself
		"ended": {"setsid sleep 60 </dev/null >/dev/null 2>&1 &\necho \"$!\" > P.new && mv P.new P\necho up\n", false},
		// left behind by a front that died on SIGTERM
		"died": {"setsid sh -c 'trap \"\" TERM; exec sleep 60' </dev/null >/dev/null 2>&1 &\necho \"$!\" > P.new && mv P.new P\necho up\nexec sleep 60\n", true},
	} {
		t.Run(name, func(t *testing.T) {
			pids, keeper := filepath.Join(t.TempDir(), "pids"), filepath.Join(t.TempDir(), "keeper")
			// The keeper carries its own mark; it is a child of the front when the session ends. It says itself that it runs, and the
			// front goes on only then: a process the shell has just forked still carries the front's mark, and is rightly ended with it.
			script := "FROSTLINE_SERVE_PIPE=keeper setsid sh -c 'echo $$ > K.new && mv K.new K; exec sleep 60' </dev/null >/dev/null 2>&1 &\n" +
				"while [ ! -e K ]; do sleep 0.01; done\n"
			script = strings.ReplaceAll(script, "K", keeper) + strings.ReplaceAll(c.script, "P", pids)
			b, pipe := pipeBox(t, script)
			s := openSession(t, b.token(t, "admin", nil, ScopeAdmin))
			t.Cleanup(pipe.Wait)
			eventually(t, "the session", func() bool { return s.stdout.String() == "up\n" })
			call, kept := readPids(t, pids)[0], readPids(t, keeper)[0]
			begin := time.Now()
			if c.cut {
				s.cancel()
			}
			_ = s.end(t)
			if c.cut {
				// The one bound on the clock: the broker's grace here is 500 ms, so a call that ignores SIGTERM and lasts as long
				// as the default grace was not ended with the configured one.
				eventually(t, "the call to end", func() bool { return !processAlive(call) })
				if took := time.Since(begin); took >= pipeGrace {
					t.Errorf("the call took %s to end: the broker's grace of 500 ms was not used", took)
				}
			} else if processAlive(call) {
				// Nothing was cut: the broker reaps what the front left behind before it says how the front ended.
				t.Error("the session ended while the call its front left behind still ran")
			}
			pipe.Wait()
			if !processAlive(kept) {
				t.Error("the session keeper was stopped")
			}
		})
	}
}

// A token has its own number of sessions, the account another, and neither is the transport's limit on requests.
func TestMCPPipeLimits(t *testing.T) {
	b, _ := pipeBox(t, "echo up\nexec cat >/dev/null\n", func(p *MCPPipe, c *https.Config) {
		p.PerToken, p.MemberN = 2, 3
		c.Limits.PerToken, c.Limits.Member = 2, 3
	})
	admin, other := b.token(t, "admin", nil, ScopeAdmin), b.token(t, "other", nil, ScopeAdmin)
	up := func(s *live) *live {
		eventually(t, "a session", func() bool { return s.stdout.String() == "up\n" })
		return s
	}
	first := up(openSession(t, admin))
	up(openSession(t, admin))
	busy := func(client *https.Client) {
		t.Helper()
		_, err := run(client, mcpCall(`{}`, ""))
		var refused *https.RemoteError
		if !errors.As(err, &refused) || refused.Kind != https.KindLimit || !strings.Contains(refused.Message, "MCP sessions open") {
			t.Fatalf("%v, want a session limit refusal", err)
		}
	}
	busy(admin)
	// The two open sessions hold none of the token's two request slots.
	if exit, err := run(admin, e2eCall("tap", "d1")); err != nil || exit.Code != 0 {
		t.Fatalf("an ordinary call beside two sessions: %v %+v", err, exit)
	}
	up(openSession(t, other))
	busy(other)
	_ = first.write.Close() // ended by its client: its place is free once its processes are gone
	if err := first.end(t); err != nil {
		t.Fatal(err)
	}
	var next *live
	eventually(t, "the freed place", func() bool {
		next = openSession(t, admin)
		eventually(t, "an answer", func() bool { return next.stdout.String() == "up\n" || len(next.done) > 0 })
		return next.stdout.String() == "up\n"
	})
}

// A session with no input and no tool call running is closed, with the reason; one running a tool call is not.
func TestMCPPipeClosesAnIdleSession(t *testing.T) {
	report := func(outcome string) string {
		return `echo '{"tool":"execute","device":"d1","outcome":"` + outcome + `","ms":1}' >&3` + "\n"
	}
	b, _ := pipeBox(t, "read -r line\n"+report("start")+"sleep 1.2\n"+report("ok")+"echo finished\nexec cat >/dev/null\n",
		func(p *MCPPipe, _ *https.Config) { p.Idle = 300 * time.Millisecond })
	s := openSession(t, b.token(t, "admin", nil, ScopeAdmin))
	begin := time.Now()
	if _, err := s.write.Write([]byte("go\n")); err != nil {
		t.Fatal(err)
	}
	_ = s.end(t)
	if s.stdout.String() != "finished\n" || !strings.Contains(s.stderr.String(), "session closed after 300ms idle") || time.Since(begin) < 1400*time.Millisecond {
		t.Fatalf("after %s: stdout %q stderr %q", time.Since(begin), s.stdout.String(), s.stderr.String())
	}
}

func TestMCPPipeSaysWhyItEndedAFullQueue(t *testing.T) {
	b, _ := pipeBoxWith(t, "exec sleep 600\n", func(m *MCPBroker) { m.stdinCap = 2 << 20 })
	var stderr syncBuffer
	exit, err := b.token(t, "admin", nil, ScopeAdmin).Call(context.Background(), mcpCall(`{}`, ""), nil,
		https.Streams{Stdin: bytes.NewReader(make([]byte, 6<<20)), Stdout: io.Discard, Stderr: &stderr}, nil, nil)
	if err != nil || exit.Code == 0 || !strings.Contains(stderr.String(), "more than 2 MiB of input queued") {
		t.Fatalf("%v %+v %q", err, exit, stderr.String())
	}
}

// The audit gets one line per report, with only names: whatever else a front put in a field is not logged.
func TestMCPPipeAuditHoldsOnlyNames(t *testing.T) {
	b, pipe := pipeBox(t, `printf '%s\n' '{"tool":"execute","device":"d2","outcome":"error:timeout","ms":7}' >&3
printf '%s\n' '{"tool":"pass=hunter2","device":"hunter2 hunter2","outcome":"hunter2","ms":-4}' >&3
printf '%s\n' 'not json' >&3
printf '%s\n' '{"tool":"search","device":"","outcome":"start","ms":0}' >&3
head -c 20000 /dev/zero | tr '\0' x >&3
`)
	if _, err := run(b.token(t, "admin", nil, ScopeAdmin), mcpCall(`{}`, "")); err != nil {
		t.Fatal(err)
	}
	pipe.Wait()
	var got []string
	for _, line := range readAudit(t, b.audit) {
		if line["route"] == "mcp" {
			ms := line["ms"]
			if line["outcome"] == "error:session-ended" {
				ms = "-"
			}
			got = append(got, fmt.Sprint(line["token"], " ", line["verb"], " ", line["device"], " ", line["outcome"], " ", ms))
		}
	}
	// The last call never reported its end: the session ending is its outcome.
	want := []string{"admin mcp:execute d2 error:timeout 7", "admin mcp:unknown invalid invalid 0", "admin mcp:search  start 0",
		"admin mcp:search  error:session-ended -"}
	if !slices.Equal(got, want) {
		t.Fatalf("audit %q", got)
	}
}

// A front that ends while its client is behind loses nothing: what it wrote before it exited all arrives, however long
// the transport takes to carry it. The sizes straddle what the connection's buffers hold, so that at some of them the
// front exits with output still waiting to be sent.
func TestMCPPipeLosesNoOutputOfAFrontThatEnded(t *testing.T) {
	for _, size := range []int{128 << 10, 192 << 10, 240 << 10, 272 << 10, 304 << 10, 336 << 10, 400 << 10} {
		t.Run(strconv.Itoa(size>>10)+"k", func(t *testing.T) {
			t.Parallel()
			pipe := mcpRig(t, "head -c "+strconv.Itoa(size)+" /dev/zero\necho end >&2\nexit 3\n")
			pipe.Audit = noAudit{}
			conn, err := pipe.Open(t.Context(), https.Grant{Name: "slow", Scopes: []https.Scope{ScopeAdmin}})
			if err != nil {
				t.Fatal(err)
			}
			defer func() { _ = conn.Close() }()
			if err = conn.Send(*mcpCall(`{}`, "")); err != nil {
				t.Fatal(err)
			}
			time.Sleep(2 * time.Second) // the client is behind for longer than the front lives
			got, said := 0, ""
			for {
				frame, _, err := conn.Recv()
				if err != nil {
					t.Fatalf("after %d of %d bytes: %v", got, size, err)
				}
				switch v := frame.(type) {
				case wire.Out:
					got += len(v.B64)
				case wire.Err:
					said += string(v.B64)
				case wire.Exit:
					if got != size || v.Code != 3 {
						t.Fatalf("exit %d after %d of %d bytes: %q", v.Code, got, size, said)
					}
					pipe.Wait()
					return
				}
			}
		})
	}
}

// A process serve does not stop (a session keeper) that holds the front's streams open does not hold the session open. The
// holder's own life is the measure: a session that waited for the streams to close would end only when the holder does, 60 s
// on, so the session must end while the holder still runs. The end scans every process (reap) and drains the streams for
// pipeDrain, and a loaded check runner took 9.65 s against the 5 s bound this test had (12-08); the 30 s left is a net for a
// bounded slowdown (a much longer drain) that load does not reach.
func TestMCPPipeDoesNotWaitForAHolderItDoesNotStop(t *testing.T) {
	held := filepath.Join(t.TempDir(), "pid")
	// The keeper names itself once it runs under its own mark, and the front goes on only then, as session.StartKeeper's exec
	// returns only once the keeper's exec is done. A shell's & returns at the fork: a child still before its exec carries the
	// pipe's id, and the reap rightly ends it (12-09: "holder alive false" in a full check).
	b, pipe := pipeBox(t, "FROSTLINE_SERVE_PIPE=keeper setsid sh -c 'echo \"$$\" > "+held+".new && mv "+held+".new "+held+" && exec sleep 60' </dev/null 3>&- &\n"+
		"i=0; while [ ! -e "+held+" ] && [ $i -lt 6000 ]; do sleep 0.01; i=$((i+1)); done\necho said\n")
	var stdout syncBuffer
	begin := time.Now()
	exit, err := b.token(t, "admin", nil, ScopeAdmin).Call(context.Background(), mcpCall(`{}`, ""), nil,
		https.Streams{Stdout: &stdout, Stderr: io.Discard}, nil, nil)
	pids := readPids(t, held)
	if len(pids) != 1 {
		t.Fatalf("holders %v", pids)
	}
	holder := pids[0]
	t.Cleanup(func() { _ = syscall.Kill(holder, syscall.SIGKILL) })
	pipe.Wait()
	if err != nil || exit.Code != 0 || stdout.String() != "said\n" || time.Since(begin) > 30*time.Second || !processAlive(holder) {
		t.Fatalf("after %s: %v %+v %q, holder alive %v", time.Since(begin), err, exit, stdout.String(), processAlive(holder))
	}
}

type noAudit struct{}

func (noAudit) Record(*https.Event) {}

// A pipe wired without an auditor opens nothing: the front never starts, and no place is taken (REVIEW-1685b).
func TestMCPPipeNeedsAnAuditor(t *testing.T) {
	mark := filepath.Join(t.TempDir(), "ran")
	b, pipe := pipeBox(t, "touch "+mark+"\n", func(p *MCPPipe, _ *https.Config) { p.Audit = nil })
	conn, err := pipe.Open(context.Background(), https.Grant{Name: "admin"})
	if !errors.Is(err, errNoAuditor) || conn != nil {
		t.Fatalf("open: %v %v, want the auditor refusal", conn, err)
	}
	_, err = run(b.token(t, "admin", nil, ScopeAdmin), mcpCall(`{}`, ""))
	var refused *https.RemoteError
	if !errors.As(err, &refused) || refused.Kind != https.KindUnavailable {
		t.Fatalf("through serve: %v, want an unavailable refusal", err)
	}
	pipe.Wait()
	if _, err := os.Stat(mark); err == nil || len(pipe.open) != 0 || pipe.total != 0 {
		t.Fatalf("the front ran (%v) or a place was taken (%v, %d)", err, pipe.open, pipe.total)
	}
}

// A tool call running when serve cuts its session is logged as cut: when the front then reports it as a timeout, and
// when the front is killed before it reports. A call that failed in a session that ended by itself keeps its own error
// (TestMCPPipeAuditHoldsOnlyNames).
func TestMCPPipeLogsACutCallAsCut(t *testing.T) {
	report := func(outcome string) string {
		return `echo '{"tool":"execute","device":"d1","outcome":"` + outcome + `","ms":5}' >&3`
	}
	for name, onTerm := range map[string]string{
		"reported": "trap '" + strings.ReplaceAll(report("error:timeout"), "'", `'\''`) + "; exit 0' TERM\n",
		"killed":   "trap '' TERM\n",
	} {
		t.Run(name, func(t *testing.T) {
			b, pipe := pipeBox(t, onTerm+report("start")+"\necho up\nsleep 60 &\nwait\n")
			s := openSession(t, b.token(t, "admin", nil, ScopeAdmin))
			eventually(t, "the session", func() bool { return s.stdout.String() == "up\n" })
			s.cancel()
			_ = s.end(t)
			pipe.Wait()
			var got []string
			for _, line := range readAudit(t, b.audit) {
				if line["route"] == "mcp" {
					got = append(got, fmt.Sprint(line["verb"], " ", line["device"], " ", line["outcome"]))
				}
			}
			if want := []string{"mcp:execute d1 start", "mcp:execute d1 cut"}; !slices.Equal(got, want) {
				t.Fatalf("audit %q", got)
			}
		})
	}
}

// A session's tool calls hold exactly the scopes and device pin of the token that opened it, and nothing a client sent: the
// administrator's has no policy variable, any other carries one (frostline_run_policy.mcp_run_auth reads it).
func TestMCPPipeCarriesTheTokensAuthority(t *testing.T) {
	b, _ := pipeBox(t, "echo \"auth: $FROSTLINE_MCP_RUN_AUTH\" >&2\necho \"argv: $*\" >&2\n")
	uid := strconv.Itoa(os.Getuid())
	for name, c := range map[string]struct {
		client *https.Client
		device wire.DeviceID
		want   string
	}{
		"an administrator":     {b.token(t, "adm", nil, ScopeAdmin), "", "auth: \nargv: mcp --client-files\n"},
		"a drive token":        {b.token(t, "drv", nil, ScopeDrive), "", `auth: {"devices":[],"hash":"H","name":"drv","scopes":["drive"],"uid":` + uid + "}\nargv: mcp --client-files\n"},
		"a drive and forward":  {b.token(t, "drvfwd", nil, ScopeDrive, ScopeForward), "", `auth: {"devices":[],"hash":"H","name":"drvfwd","scopes":["drive"],"uid":` + uid + "}\nargv: mcp --client-files\n"},
		"a pinned drive token": {b.token(t, "pin", []wire.DeviceID{"d1"}, ScopeDrive), "d1", `auth: {"devices":["d1"],"hash":"H","name":"pin","scopes":["drive"],"uid":` + uid + "}\nargv: --device=d1 mcp --client-files\n"},
		"an install and drive": {b.token(t, "insdrv", nil, ScopeInstall, ScopeDrive), "", `auth: {"devices":[],"hash":"H","name":"insdrv","scopes":["drive","install"],"uid":` + uid + "}\nargv: mcp --client-files\n"},
		"a pinned install too": {b.token(t, "pinins", []wire.DeviceID{"d2"}, ScopeDrive, ScopeInstall), "d2", `auth: {"devices":["d2"],"hash":"H","name":"pinins","scopes":["drive","install"],"uid":` + uid + "}\nargv: --device=d2 mcp --client-files\n"},
	} {
		var stderr syncBuffer
		exit, err := c.client.Call(context.Background(), mcpCall(`{}`, c.device), nil, https.Streams{Stdout: io.Discard, Stderr: &stderr}, nil, nil)
		got := regexp.MustCompile(`"hash":"[a-f0-9]{64}"`).ReplaceAllString(stderr.String(), `"hash":"H"`)
		if err != nil || exit.Code != 0 || got != c.want {
			t.Errorf("%s: %v %+v\n got %q\nwant %q", name, err, exit, got, c.want)
		}
	}
}

// A pinned grant is never an administrator in a session, whatever its scopes.
func TestPipeAuthority(t *testing.T) {
	pinned, err := pipeAuthority(https.Grant{Name: "ci", Scopes: []https.Scope{ScopeAdmin, ScopeDrive, ScopeForward}, Devices: []wire.DeviceID{"d1"}})
	if err != nil || strings.Join(pinned.Scopes, ",") != "drive" || strings.Join(pinned.Devices, ",") != "d1" || pinned.admin() {
		t.Errorf("a pinned admin grant: %+v %v", pinned, err)
	}
	if value := pinned.env(7); !strings.HasPrefix(value, mcpAuthEnv+"=") || strings.Contains(value, "admin") {
		t.Errorf("env %q", value)
	}
	adm, err := pipeAuthority(https.Grant{Name: "adm", Scopes: []https.Scope{ScopeAdmin, ScopeForward}})
	if err != nil || !adm.admin() || adm.env(7) != "" {
		t.Errorf("an administrator: %+v %v", adm, err)
	}
	if _, err = pipeAuthority(https.Grant{Name: "fw", Scopes: []https.Scope{ScopeForward}}); err == nil {
		t.Error("a forward-only grant has an MCP authority")
	}
	if _, err = pipeAuthority(https.Grant{Name: "ci", Scopes: []https.Scope{ScopeDrive}, Devices: []wire.DeviceID{"d 1"}}); err == nil {
		t.Error("a device name with a space")
	}
}

// The broker takes nothing but the words and the authority of one session: another program, an extra word, a scope it does not
// know and a device that is not a name are refused, and a peer that is not this member's serve is not answered.
func TestMCPBrokerChecksWhatItIsAsked(t *testing.T) {
	for argv, ok := range map[string]bool{
		"mcp --client-files": true, "--device=d1 mcp --client-files --session=a-1 --keep --grace=30": true,
		"serve": false, "mcp": false, "mcp --client-files --client-files": false, "--device=d1 --device=d2 mcp --client-files": false,
		"mcp --client-files --session=../x": false, "mcp --client-files --grace=-1": false, "mcp --client-files --grace=x": false,
		"mcp --client-files --list-tools": false, "mcp --client-files --device=d1": false, "--device=-x mcp --client-files": false,
		"--device= mcp --client-files": false, "mcp --client-files --keep --keep": false, "mcp --client-files --context=x": false,
	} {
		_, err := ParseMCPWords(strings.Fields(argv))
		if (err == nil) != ok {
			t.Errorf("%q: %v, want ok=%v", argv, err, ok)
		}
	}
	for name, a := range map[string]MCPAuthority{
		"no scope": {}, "an unknown scope": {Scopes: []string{"root"}}, "forward": {Scopes: []string{"forward"}}, "a bad device": {Scopes: []string{"drive"}, Devices: []string{"d/1"}},
		"too many": {Scopes: []string{"drive", "install", "admin", "drive"}}, "many devices": {Scopes: []string{"drive"}, Devices: make([]string, 17)},
	} {
		if err := a.check(); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
	named := MCPAuthority{Name: "ci", Hash: strings.Repeat("a", 64), Scopes: []string{"drive"}}
	for name, a := range map[string]MCPAuthority{"no name": {Hash: named.Hash, Scopes: named.Scopes}, "a path as a name": {Name: "../x", Hash: named.Hash, Scopes: named.Scopes},
		"no id": {Name: "ci", Scopes: named.Scopes}, "a short id": {Name: "ci", Hash: "abc", Scopes: named.Scopes}} {
		if err := a.check(); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
	fine := MCPAuthority{Name: "ci", Hash: named.Hash, Scopes: []string{"drive", "install"}, Devices: []string{"d1"}}
	if err := fine.check(); err != nil {
		t.Errorf("a normal authority: %v", err)
	}
	dir := t.TempDir()
	front := filepath.Join(dir, "front")
	mark := filepath.Join(dir, "ran")
	if err := writeExec(front, []byte("#!/bin/sh\ntouch "+mark+"\n"), 0o700); err != nil {
		t.Fatal(err)
	}
	sockDir, err := os.MkdirTemp("/tmp", "mcpb")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(sockDir) })
	for name, cgroup := range map[string]string{"another cgroup": "0::/user.slice/elsewhere", "the right one": peerCgroup(os.Getpid())} {
		broker := &MCPBroker{Front: front, Dir: dir, Cgroup: cgroup, Env: []string{"PATH=/usr/bin:/bin"}}
		sock := filepath.Join(sockDir, strings.ReplaceAll(name, " ", "")+".sock")
		listener, lerr := net.ListenUnix("unix", &net.UnixAddr{Name: sock, Net: "unix"})
		if lerr != nil {
			t.Fatal(lerr)
		}
		ctx, stop := context.WithCancel(context.Background())
		served := make(chan struct{})
		go func() { _ = broker.Serve(ctx, listener); close(served) }()
		conn, derr := (&net.Dialer{}).DialContext(context.Background(), "unix", sock)
		if derr != nil {
			t.Fatal(derr)
		}
		_, _ = conn.Write([]byte(`{"argv":["serve"],"scopes":["drive"],"devices":[]}` + "\n")) // not a session's words
		_ = conn.SetReadDeadline(time.Now().Add(5 * time.Second))
		got, _ := io.ReadAll(conn)
		_ = conn.Close()
		stop()
		<-served
		if name == "another cgroup" && len(got) != 0 {
			t.Errorf("%s: a stranger was answered: %q", name, got)
		}
		if name == "the right one" && !strings.Contains(string(got), "the box carries") {
			t.Errorf("%s: %q", name, got)
		}
	}
	if _, err = os.Stat(mark); err == nil {
		t.Error("a refused request started the front")
	}
}

// REVIEW-1712b B1: a scoped session names its token, so Code Mode gives it its own file area and quota (not the member's shared
// state/code-mode-files, where a pinned token would list every device's takes and reports).
func TestScopedAuthorityNamesItsToken(t *testing.T) {
	grant := https.Grant{Name: "ci", Key: 7, Scopes: []https.Scope{"drive"}, Devices: []wire.DeviceID{"lap1"}}
	authority, err := pipeAuthority(grant)
	if err != nil {
		t.Fatal(err)
	}
	raw, ok := strings.CutPrefix(authority.env(1000), mcpAuthEnv+"=")
	var record map[string]any
	if !ok || json.Unmarshal([]byte(raw), &record) != nil || record["name"] != "ci" || len(fmt.Sprint(record["hash"])) != 64 {
		t.Fatalf("a pinned drive authority carries no token name and id: %q", raw)
	}
	again, _ := pipeAuthority(https.Grant{Name: "ci", Key: 8, Scopes: grant.Scopes, Devices: grant.Devices})
	if again.Hash == authority.Hash || again.tokenState() == authority.tokenState() {
		t.Error("a token made again under the same name shares the old one's area")
	}
}

// REVIEW-1712b S2: each token has its own session store, so a token that names another token's session id (--session=NAME)
// gets a session of its own: it cannot attach to, keep or take down the other's device.
func TestSessionsAreBoundToTheirToken(t *testing.T) {
	dir, err := os.MkdirTemp("/tmp", "mcps")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	front := filepath.Join(dir, "front")
	if err = writeExec(front, []byte("#!/bin/sh\necho \"$XDG_STATE_HOME\" >&2\n"), 0o700); err != nil {
		t.Fatal(err)
	}
	broker := &MCPBroker{Front: front, Dir: dir, State: filepath.Join(dir, "state"), Cgroup: peerCgroup(os.Getpid()), Env: []string{"PATH=/usr/bin:/bin"}}
	listener, err := net.ListenUnix("unix", &net.UnixAddr{Name: filepath.Join(dir, "t.sock"), Net: "unix"})
	if err != nil {
		t.Fatal(err)
	}
	ctx, stop := context.WithCancel(context.Background())
	served := make(chan struct{})
	go func() { _ = broker.Serve(ctx, listener); close(served) }()
	pipe := &MCPPipe{Socket: filepath.Join(dir, "t.sock"), Audit: noAudit{}}
	t.Cleanup(func() { pipe.Wait(); stop(); <-served })
	homes := map[string]string{}
	for _, name := range []string{"a", "b", "a"} {
		conn, oerr := pipe.Open(t.Context(), https.Grant{Name: https.TokenName(name), Key: 1, Scopes: []https.Scope{ScopeAdmin}})
		if oerr != nil {
			t.Fatal(oerr)
		}
		if err = conn.Send(*mcpCall(`{"session":"shared"}`, "")); err != nil {
			t.Fatal(err)
		}
		said := ""
		for done := false; !done; {
			frame, _, rerr := conn.Recv()
			if rerr != nil {
				t.Fatal(rerr)
			}
			switch v := frame.(type) {
			case wire.Err:
				said += string(v.B64)
			case wire.Exit:
				done = true
			}
		}
		_ = conn.Close()
		home := strings.TrimSpace(said)
		if prev, seen := homes[name]; seen && prev != home {
			t.Errorf("token %s moved between sessions: %s then %s", name, prev, home)
		}
		homes[name] = home
	}
	if homes["a"] == homes["b"] || !strings.HasPrefix(homes["a"], filepath.Join(dir, "state")+"/a-") {
		t.Errorf("two tokens naming one session share a store: %v", homes)
	}
}

package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/api/https"
	"frostline/cli/lforward"
	"frostline/cli/remote"
)

// helloFrames is what a box end says first: one HELLO frame.
func helloFrames(t *testing.T, dir, session string) string {
	t.Helper()
	payload := []byte(`{"address":"10.0.0.2","session":"` + session + `"}`)
	frame := []byte{lforward.FrameHello, 0, 0, 0, 0, 0, 0, 0, byte(len(payload))}
	path := filepath.Join(dir, "hello.bin")
	if err := os.WriteFile(path, append(frame, payload...), 0o600); err != nil {
		t.Fatal(err)
	}
	return path
}

func fakeFront(t *testing.T, body string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "front")
	if err := os.WriteFile(path, []byte("#!/bin/sh\n"+body), 0o700); err != nil { //nolint:gosec // a fake program the test runs
		t.Fatal(err)
	}
	return path
}

// `net forward` runs on this machine; `net status` is the box's own reply with what this machine carries added to it.
func TestNetForwardEndRunsOnThisMachine(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "d1")
	if code := r.run(t, "--context", "one", "net", "forward", "8081", "--end", "--json"); code != 2 || !strings.Contains(r.stdout.String(), "no forward 8081 from this machine") {
		t.Fatalf("end: %d %s", code, r.stdout)
	}
	if r.got.n != 0 || *r.local != 0 {
		t.Fatalf("these ran somewhere else: %d remote, %d local", r.got.n, *r.local)
	}
}

// A target that is not on this machine's loopback is refused before any daemon starts: the start is the consent, so no list is
// asked for first.
func TestNetForwardRefusesATargetOffTheLoopbackAndStartsNothing(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "d1")
	marker := filepath.Join(t.TempDir(), "ran")
	r.app.executable = fakeFront(t, "touch "+marker+"\n")
	code := r.run(t, "--context", "one", "net", "forward", "8081", "--to", "db.internal.example:5432", "--json")
	if code != 3 || !strings.Contains(r.stdout.String(), `"error":"permission"`) || !strings.Contains(r.stdout.String(), "not on this machine's loopback") {
		t.Fatalf("%d %s", code, r.stdout)
	}
	if _, err := os.Stat(marker); err == nil {
		t.Fatal("a daemon was started")
	}
}

func TestForwardNeedsADirectShellToChangeAnything(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "d1")
	r.app.lookupEnv = func(k string) (string, bool) { return "1", k == "FROSTLINE_MCP_CHILD" }
	for _, argv := range [][]string{{"net", "forward", "8081"}, {"net", "forward", "8081", "--end"}} {
		if code := r.run(t, append([]string{"--context", "one"}, argv...)...); code != 2 {
			t.Errorf("%v: %d %s", argv, code, r.stderr)
		}
	}
}

func TestForwardStartReportsTheListeningAddress(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "d1")
	state := filepath.Join(r.conf, "forward", "one.d1.8081.json")
	doc, _ := json.Marshal(lforward.State{ID: "8081", Context: "one", Device: "d1", Address: "10.0.0.2", Reach: "10.0.0.2:8081", To: "localhost:8081", Port: 8081})
	r.app.executable = fakeFront(t, "umask 077\nprintf '%s' '"+string(doc)+"' > "+state+"\nsleep 2\n")
	if code := r.run(t, "--context", "one", "net", "forward", "8081"); code != 0 || !strings.Contains(r.stdout.String(), "10.0.0.2:8081") || !strings.Contains(r.stdout.String(), "net forward 8081 --end") {
		t.Fatalf("%d %s %s", code, r.stdout, r.stderr)
	}
}

// The daemon speaks to the box through this front, brings a dropped line back, stops for good when the token is refused, and
// stops on Ctrl-C (SIGTERM from `net forward --end`) leaving nothing behind.
func TestForwardDaemonStopsOnInterruptAndLeavesNothing(t *testing.T) {
	r := newRig(t, "")
	hello := helloFrames(t, t.TempDir(), "s1")
	argvLog := filepath.Join(t.TempDir(), "argv")
	r.app.executable = fakeFront(t, "echo \"$@\" >> "+argvLog+"\ncat "+hello+"\ncat > /dev/null\n")
	store := lforward.Store{Root: r.conf}
	payload, _ := json.Marshal(forwardDaemonSpec{Context: "one", Device: "d1", Config: r.conf, Spec: lforward.Spec{ID: "8081", Port: 8081, To: "localhost:8081", Name: "api.example.test", Localhost: true}})
	done := make(chan int, 1)
	go func() { done <- r.app.forwardDaemon(t.Context(), string(payload)) }()
	deadline := time.Now().Add(5 * time.Second)
	for len(store.List("one", "d1")) == 0 || store.List("one", "d1")[0].Address == "" {
		if time.Now().After(deadline) {
			t.Fatal("the daemon never listened")
		}
		time.Sleep(10 * time.Millisecond)
	}
	if err := syscall.Kill(os.Getpid(), syscall.SIGTERM); err != nil {
		t.Fatal(err)
	}
	select {
	case code := <-done:
		if code != 0 {
			t.Fatalf("exit %d", code)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("the daemon ignored SIGTERM")
	}
	got, _ := os.ReadFile(argvLog) //nolint:gosec // the test's own log
	if !strings.Contains(string(got), "--context one --device d1 _forward-agent --id 8081 --port 8081 --name api.example.test --localhost") {
		t.Fatalf("the box end was run as %q", got)
	}
	if len(store.List("one", "d1")) != 0 {
		t.Fatal("the state file stayed")
	}
}

func TestForwardDaemonStopsWhenTheTokenIsRefused(t *testing.T) {
	r := newRig(t, "")
	r.app.executable = fakeFront(t, "echo 'x The box refused the token (revoked)' >&2\nexit 77\n")
	payload, _ := json.Marshal(forwardDaemonSpec{Context: "one", Device: "d1", Config: r.conf, Spec: lforward.Spec{ID: "8081", Port: 8081, To: "localhost:8081"}})
	if code := r.app.forwardDaemon(t.Context(), string(payload)); code != 1 {
		t.Fatalf("exit %d", code)
	}
	note, err := os.ReadFile(filepath.Join(r.conf, "forward", "one.d1.8081.err"))
	if err != nil || !strings.Contains(string(note), "unauthorized") {
		t.Fatalf("%q %v", note, err)
	}
}

func TestForwardDaemonRefusesWhatIsNotAForward(t *testing.T) {
	r := newRig(t, "")
	for _, payload := range []string{"", "{}", `{"context":"one","config":"/x","spec":{"id":"1","port":2,"to":"localhost:2"}}`,
		`{"context":"one","config":"/x","spec":{"id":"2","port":2,"to":"*:2"}}`} {
		if code := r.app.forwardDaemon(t.Context(), payload); code != 2 {
			t.Errorf("%q: %d", payload, code)
		}
	}
}

// The forward agent's exit code tells the daemon why it was refused (REVIEW-1709 nit 9): the token (77), the scope (78), anything
// else 2; other verbs keep 2.
func TestForwardAgentExitCodesNameTheRefusal(t *testing.T) {
	for _, c := range []struct {
		err  error
		argv []string
		want int
	}{
		{https.ErrAuth, []string{"_forward-agent", "--id", "8081", "--port", "8081"}, lforward.ExitTokenRefused},
		{&https.RemoteError{Kind: https.KindScope, Message: "forward requires forward permission"}, []string{"_forward-agent", "--id", "8081", "--port", "8081"}, lforward.ExitOutsideScope},
		{&https.RemoteError{Kind: https.KindLimit, Message: "slow down"}, []string{"_forward-agent", "--id", "8081", "--port", "8081"}, 2},
		{https.ErrAuth, []string{"tap", "1", "2"}, 2},
	} {
		r := newRig(t, "")
		r.save(t, "one", "d1")
		r.app.dial = func(remote.Resolved) (remoteCaller, error) { return &fakeRemote{got: r.got, err: c.err}, nil }
		if code := r.run(t, append([]string{"--context", "one"}, c.argv...)...); code != c.want {
			t.Errorf("%v on %v: exit %d, want %d (%s)", c.err, c.argv, code, c.want, r.stderr)
		}
	}
}

// A device or context name that is not a plain name never reaches a file path (nit 4).
func TestForwardRefusesANameThatIsNotAPlainName(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "d1")
	marker := filepath.Join(t.TempDir(), "ran")
	r.app.executable = fakeFront(t, "touch "+marker+"\n")
	if code := r.run(t, "--context", "one", "--device", "/../../tmp/evil", "net", "forward", "8081", "--end"); code != 2 {
		t.Fatalf("exit %d", code)
	}
	if _, err := os.Stat(filepath.Join(r.conf, "forward")); err == nil {
		t.Fatal("a folder was made for a bad name")
	}
	payload, _ := json.Marshal(forwardDaemonSpec{Context: "one", Device: "../x", Config: r.conf, Spec: lforward.Spec{ID: "8081", Port: 8081, To: "localhost:8081"}})
	if code := r.app.forwardDaemon(t.Context(), string(payload)); code != 2 {
		t.Fatalf("the daemon took a bad device: %d", code)
	}
}

// Text the box put in a start failure is cleaned before it is printed.
func TestForwardStartFailureTextHasNoEscapes(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "d1")
	errFile := filepath.Join(r.conf, "forward", "one.d1.8081.err")
	r.app.executable = fakeFront(t, "umask 077\nprintf '%s' '{\"error\":\"no-forward\",\"message\":\"bad \\u001b]52;c;aGk=\\u0007 news\"}' > "+errFile+"\nsleep 2\n")
	code := r.run(t, "--context", "one", "net", "forward", "8081")
	if code != 1 || strings.ContainsRune(r.stderr.String(), 0x1b) || !strings.Contains(r.stderr.String(), "Bad ]52;c;aGk= news") {
		t.Fatalf("%d %q", code, r.stderr.String())
	}
}

// The daemon's launch strips every origin marker, so one here is a restricted caller (an MCP, serve, Code Mode, gated or journal
// child, or a forced-command key) running `frostline _forward-daemon JSON` itself: it starts no forward that `net forward` refuses.
func TestForwardDaemonNeedsADirectShell(t *testing.T) {
	for _, marker := range []string{"FROSTLINE_MCP_CHILD", "FROSTLINE_SERVE_CHILD", "FROSTLINE_RUN_ID", "FROSTLINE_GATED", "SSH_ORIGINAL_COMMAND"} {
		r := newRig(t, "")
		argvLog := filepath.Join(t.TempDir(), "argv")
		r.app.executable = fakeFront(t, "echo \"$@\" >> "+argvLog+"\nexit 1\n")
		r.app.lookupEnv = func(k string) (string, bool) { return "1", k == marker }
		payload, _ := json.Marshal(forwardDaemonSpec{Context: "one", Device: "d1", Config: r.conf, Spec: lforward.Spec{ID: "8081", Port: 8081, To: "localhost:8081"}})
		code := r.run(t, forwardDaemonCommand, string(payload))
		if _, err := os.Stat(argvLog); code != 2 || err == nil || !strings.Contains(r.stderr.String(), "direct shell") {
			t.Errorf("%s: exit %d, box end started: %t, %s", marker, code, err == nil, r.stderr)
		}
	}
}

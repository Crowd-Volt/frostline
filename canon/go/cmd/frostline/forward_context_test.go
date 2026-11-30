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

func TestForwardWordsTheBoxAnswersStillGoToTheBox(t *testing.T) {
	for _, words := range [][]string{{"forward", "ls"}, {"forward", "address"}, {"forward", "ended"}, {"forward", "agent", "--id", "1", "--port", "1"}} {
		if forwardOwnWords(words) {
			t.Errorf("%v is answered on this machine", words)
		}
	}
	for _, words := range [][]string{{"forward"}, {"forward", "8081"}, {"forward", "api.example.test:443"}, {"forward", "allow", "a:1"}, {"forward", "status"}, {"forward", "rm", "8081"}} {
		if !forwardOwnWords(words) {
			t.Errorf("%v goes to the box", words)
		}
	}
}

func TestForwardAllowlistAndStatusRunOnThisMachine(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "d1")
	if code := r.run(t, "--context", "one", "forward", "allow", "localhost:8081", "--json"); code != 0 || !strings.Contains(r.stdout.String(), `"allowed":["localhost:8081"]`) {
		t.Fatalf("allow: %d %s %s", code, r.stdout, r.stderr)
	}
	if code := r.run(t, "--context", "one", "forward", "allow", "*:80"); code != 2 {
		t.Fatalf("a wildcard was allowed: %d", code)
	}
	if code := r.run(t, "--context", "one", "forward", "status", "--json"); code != 0 || !strings.Contains(r.stdout.String(), `"forwards":[]`) {
		t.Fatalf("status: %d %s", code, r.stdout)
	}
	if code := r.run(t, "--context", "one", "forward", "disallow", "localhost:8081", "--json"); code != 0 || !strings.Contains(r.stdout.String(), `"allowed":[]`) {
		t.Fatalf("disallow: %d %s", code, r.stdout)
	}
	if code := r.run(t, "--context", "one", "forward", "rm", "8081", "--json"); code != 2 || !strings.Contains(r.stdout.String(), "no forward 8081 from this machine") {
		t.Fatalf("rm: %d %s", code, r.stdout)
	}
	if r.got.n != 0 || *r.local != 0 {
		t.Fatalf("these ran somewhere else: %d remote, %d local", r.got.n, *r.local)
	}
}

// An agent's `forward allow` is marked in the allowlist file, shown as the agent's by `forward allow` and `forward status`, and
// the person's own CLI keeps working with it: it still starts a forward, and the person's allow makes the entry theirs.
func TestAnAgentsForwardAllowIsMarkedAndThePersonsCLIStillUsesIt(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "d1")
	env := r.app.getenv
	r.app.getenv = func(k string) string {
		if k == lforward.AddedByEnv {
			return "agent:s1"
		}
		return env(k)
	}
	if code := r.run(t, "--context", "one", "forward", "allow", "localhost:8081", "--json"); code != 0 ||
		!strings.Contains(r.stdout.String(), `"added_by":{"localhost:8081":{"source":"agent","session":"s1"}}`) {
		t.Fatalf("an agent's allow: %d %s %s", code, r.stdout, r.stderr)
	}
	file, _ := os.ReadFile(filepath.Join(r.conf, "forward", "allow.one.targets")) //nolint:gosec // the test's own file
	if !strings.Contains(string(file), `"source": "agent"`) || !strings.Contains(string(file), `"localhost:8081"`) {
		t.Fatalf("the allowlist file does not say the agent added it: %s", file)
	}
	r.app.getenv = env // the person's own shell
	if code := r.run(t, "--context", "one", "forward", "allow"); code != 0 || !strings.Contains(r.stdout.String(), "localhost:8081 (added by an agent session s1)") {
		t.Fatalf("allow list: %d %s", code, r.stdout)
	}
	if code := r.run(t, "--context", "one", "forward", "status"); code != 0 || !strings.Contains(r.stdout.String(), "Allowed targets: localhost:8081 (added by an agent session s1)") {
		t.Fatalf("status: %d %s", code, r.stdout)
	}
	r.app.executable = fakeFront(t, "exit 0\n")
	if code := r.run(t, "--context", "one", "forward", "8081", "--json"); strings.Contains(r.stdout.String(), `"error":"permission"`) {
		t.Fatalf("the person's CLI refused an entry an agent added: %d %s", code, r.stdout)
	}
	if code := r.run(t, "--context", "one", "forward", "allow", "localhost:8081", "--json"); code != 0 || !strings.Contains(r.stdout.String(), `"added_by":{}`) {
		t.Fatalf("the person's allow kept the agent's mark: %d %s", code, r.stdout)
	}
}

// A target that was never allowed is refused before any daemon starts.
func TestForwardRefusesATargetThatIsNotAllowedAndStartsNothing(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "d1")
	marker := filepath.Join(t.TempDir(), "ran")
	r.app.executable = fakeFront(t, "touch "+marker+"\n")
	code := r.run(t, "--context", "one", "forward", "8081", "--json")
	if code != 3 || !strings.Contains(r.stdout.String(), `"error":"permission"`) || !strings.Contains(r.stdout.String(), "frostline forward allow localhost:8081") {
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
	for _, argv := range [][]string{{"forward", "8081"}, {"forward", "allow", "localhost:8081"}} {
		if code := r.run(t, append([]string{"--context", "one"}, argv...)...); code != 2 {
			t.Errorf("%v: %d %s", argv, code, r.stderr)
		}
	}
}

func TestForwardStartReportsTheListeningAddress(t *testing.T) {
	r := newRig(t, "")
	r.save(t, "one", "d1")
	if code := r.run(t, "--context", "one", "forward", "allow", "localhost:8081"); code != 0 {
		t.Fatal(code)
	}
	state := filepath.Join(r.conf, "forward", "one.d1.8081.json")
	doc, _ := json.Marshal(lforward.State{ID: "8081", Context: "one", Device: "d1", Address: "10.0.0.2", Reach: "10.0.0.2:8081", To: "localhost:8081", Port: 8081})
	r.app.executable = fakeFront(t, "umask 077\nprintf '%s' '"+string(doc)+"' > "+state+"\nsleep 2\n")
	if code := r.run(t, "--context", "one", "forward", "8081"); code != 0 || !strings.Contains(r.stdout.String(), "10.0.0.2:8081") || !strings.Contains(r.stdout.String(), "forward rm 8081") {
		t.Fatalf("%d %s %s", code, r.stdout, r.stderr)
	}
}

// The daemon speaks to the box through this front, brings a dropped line back, stops for good when the token is refused, and
// stops on Ctrl-C (SIGTERM from `forward rm`) leaving nothing behind.
func TestForwardDaemonStopsOnInterruptAndLeavesNothing(t *testing.T) {
	r := newRig(t, "")
	hello := helloFrames(t, t.TempDir(), "s1")
	argvLog := filepath.Join(t.TempDir(), "argv")
	r.app.executable = fakeFront(t, "echo \"$@\" >> "+argvLog+"\ncat "+hello+"\ncat > /dev/null\n")
	store := lforward.Store{Root: r.conf}
	if _, err := store.Allow("one", "localhost:8081"); err != nil {
		t.Fatal(err)
	}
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
	if !strings.Contains(string(got), "--context one --device d1 forward agent --id 8081 --port 8081 --name api.example.test --localhost") {
		t.Fatalf("the box end was run as %q", got)
	}
	if len(store.List("one", "d1")) != 0 {
		t.Fatal("the state file stayed")
	}
}

func TestForwardDaemonStopsWhenTheTokenIsRefused(t *testing.T) {
	r := newRig(t, "")
	r.app.executable = fakeFront(t, "echo 'x The box refused the token (revoked)' >&2\nexit 77\n")
	store := lforward.Store{Root: r.conf}
	_, _ = store.Allow("one", "localhost:8081")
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
		{https.ErrAuth, []string{"forward", "agent", "--id", "8081", "--port", "8081"}, lforward.ExitTokenRefused},
		{&https.RemoteError{Kind: https.KindScope, Message: "forward requires forward permission"}, []string{"forward", "agent", "--id", "8081", "--port", "8081"}, lforward.ExitOutsideScope},
		{&https.RemoteError{Kind: https.KindLimit, Message: "slow down"}, []string{"forward", "agent", "--id", "8081", "--port", "8081"}, 2},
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
	if code := r.run(t, "--context", "one", "--device", "/../../tmp/evil", "forward", "status"); code != 2 {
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
	if code := r.run(t, "--context", "one", "forward", "allow", "localhost:8081"); code != 0 {
		t.Fatal(code)
	}
	errFile := filepath.Join(r.conf, "forward", "one.d1.8081.err")
	r.app.executable = fakeFront(t, "umask 077\nprintf '%s' '{\"error\":\"no-forward\",\"message\":\"bad \\u001b]52;c;aGk=\\u0007 news\"}' > "+errFile+"\nsleep 2\n")
	code := r.run(t, "--context", "one", "forward", "8081")
	if code != 1 || strings.ContainsRune(r.stderr.String(), 0x1b) || !strings.Contains(r.stderr.String(), "Bad ]52;c;aGk= news") {
		t.Fatalf("%d %q", code, r.stderr.String())
	}
}

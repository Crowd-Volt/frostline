package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/cli/lforward"
)

// onBoxRig is a front on the box itself, by the account whose device it is: no context.
func onBoxRig(t *testing.T) *rig {
	t.Helper()
	if os.Getuid() == 0 {
		t.Skip("root has no device of its own: this is about an ordinary account")
	}
	r := newRig(t, "")
	r.app.boxFront = fakeFront(t, "exit 1\n")
	return r
}

// `net forward` typed on the box starts a forward whose both ends are here, says where the app reaches it, and `--end` finds it.
func TestNetForwardOnTheBoxItself(t *testing.T) {
	r := onBoxRig(t)
	payload := filepath.Join(t.TempDir(), "payload")
	state := filepath.Join(r.conf, "forward", "_box.d1.3000.json")
	doc, _ := json.Marshal(lforward.State{ID: "3000", Context: lforward.OnBox, Device: "d1", Address: "127.100.0.2", Reach: "localhost:3000", To: "localhost:3000", Port: 3000, LocalhostMapped: true})
	t.Setenv("FROSTLINE_SESSION", "s-1")
	t.Setenv("FROSTLINE_DEVICE_KEY", "my.key")
	r.app.executable = fakeFront(t, "umask 077\nprintf '%s' \"$2\" > "+payload+"\nprintf '%s' \"$FROSTLINE_SESSION\" > "+payload+".session\nprintf '%s' \"$FROSTLINE_DEVICE_KEY\" > "+payload+".key\nprintf '%s' '"+string(doc)+"' > "+state+"\nsleep 2\n")
	if code := r.run(t, "--device", "d1", "net", "forward", "3000", "--localhost"); code != 0 {
		t.Fatalf("%d %s %s", code, r.stdout, r.stderr)
	}
	if out := r.stdout.String(); !strings.Contains(out, "The device reaches it at its own localhost:3000, and at 127.100.0.2:3000.") || !strings.Contains(out, "net forward 3000 --end") {
		t.Fatalf("it says %q", out)
	}
	var spec forwardDaemonSpec
	raw, _ := os.ReadFile(payload) //nolint:gosec // the test's own file
	if err := json.Unmarshal(raw, &spec); err != nil || spec.Context != lforward.OnBox || spec.Device != "d1" || !spec.Spec.Localhost || spec.Spec.To != "localhost:3000" {
		t.Fatalf("the daemon was given %s (%v)", raw, err)
	}
	if session, _ := os.ReadFile(payload + ".session"); string(session) != "s-1" { //nolint:gosec // the test's own file
		t.Fatalf("the daemon was given the session %q", session)
	}
	here, _ := os.Getwd()
	if key, _ := os.ReadFile(payload + ".key"); string(key) != filepath.Join(here, "my.key") { //nolint:gosec // the test's own file
		t.Fatalf("the daemon was given the key's file %q", key)
	}
	if code := r.run(t, "--device", "d1", "net", "forward", "3001", "--end", "--json"); code != 2 || !strings.Contains(r.stdout.String(), "no forward 3001 from this machine") {
		t.Fatalf("end: %d %s", code, r.stdout)
	}
}

// The daemon runs the box end through the front it is given, without a context, and keeps its files under a name no context can have.
func TestForwardDaemonOnTheBoxCallsTheFrontWithoutAContext(t *testing.T) {
	r := onBoxRig(t)
	hello := helloFrames(t, t.TempDir(), "s1")
	log := filepath.Join(t.TempDir(), "log")
	t.Setenv("FROSTLINE_DEVICE_KEY", "/the/key")
	r.app.boxFront = fakeFront(t, "echo \"$@ device=$FROSTLINE_DEVICE config=$FROSTLINE_CONFIG key=$FROSTLINE_DEVICE_KEY\" >> "+log+"\ncat "+hello+"\ncat > /dev/null\n")
	payload, _ := json.Marshal(forwardDaemonSpec{Context: lforward.OnBox, Device: "d1", Config: r.conf, Spec: lforward.Spec{ID: "3000", Port: 3000, To: "localhost:3000", Localhost: true}})
	store := lforward.Store{Root: r.conf}
	done := make(chan int, 1)
	go func() { done <- r.app.forwardDaemon(t.Context(), string(payload)) }()
	for deadline := time.Now().Add(5 * time.Second); len(store.List(lforward.OnBox, "d1")) == 0 || store.List(lforward.OnBox, "d1")[0].Address == ""; time.Sleep(10 * time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatal("the daemon never listened")
		}
	}
	if removed, running, failure := lforward.Remove(t.Context(), store, lforward.OnBox, "d1", "3000", false, 5*time.Second); failure != nil || len(removed) != 1 || len(running) != 0 {
		t.Fatalf("end: %v %v %v", removed, running, failure)
	}
	if code := <-done; code != 0 {
		t.Fatalf("exit %d", code)
	}
	got, _ := os.ReadFile(log) //nolint:gosec // the test's own log
	if want := "--device d1 _forward-agent --id 3000 --port 3000 --localhost device=d1 config= key=/the/key\n"; string(got) != want {
		t.Fatalf("the box end was run as %q, want %q", got, want)
	}
}

// Root and a restricted caller start nothing here either, and a bare `net forward` says how it is written.
func TestNetForwardOnTheBoxRefusals(t *testing.T) {
	r := onBoxRig(t)
	marker := filepath.Join(t.TempDir(), "ran")
	r.app.executable = fakeFront(t, "touch "+marker+"\n")
	r.app.boxFront = r.app.executable
	for _, c := range []struct {
		mark string
		says string
		argv []string
		code int
	}{
		{"", "frostline net forward [NAME:]PORT", []string{"net", "forward"}, 2},
		{"", "Not on this machine's loopback", []string{"net", "forward", "3000", "--to", "db.internal.example:5432"}, 3},
		{"", "letters, digits", []string{"--device", "../x", "net", "forward", "3000"}, 2},
		{"FROSTLINE_MCP_CHILD", "direct shell", []string{"net", "forward", "3000"}, 2},
		{"FROSTLINE_RUN_ID", "direct shell", []string{"net", "forward", "3000", "--end"}, 2},
	} {
		r.app.lookupEnv = func(k string) (string, bool) { return "1", c.mark != "" && k == c.mark }
		code := r.run(t, c.argv...)
		if said := r.stdout.String() + r.stderr.String(); code != c.code || !strings.Contains(strings.ToLower(said), strings.ToLower(c.says)) {
			t.Errorf("%v: %d %s", c.argv, code, said)
		}
	}
	r.app.lookupEnv = func(string) (string, bool) { return "", false }
	r.app.boxFront = "/nonexistent/frostline" // a laptop with no login
	if code := r.run(t, "net", "forward", "3000"); code != 2 || !strings.Contains(r.stderr.String(), "needs a login to the box") {
		t.Errorf("no box: %d %s", code, r.stderr)
	}
	if _, err := os.Stat(marker); err == nil {
		t.Fatal("a daemon was started")
	}
}

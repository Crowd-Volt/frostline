package machine

import (
	"context"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/cli/codemode"
	"frostline/cli/remote"
)

func number(n string) json.Number { return json.Number(n) }

func raw(args map[string]any) json.RawMessage {
	data, _ := json.Marshal(args)
	return data
}

func TestArgvIsTheCommandAPersonWouldType(t *testing.T) {
	for _, c := range []struct { //nolint:govet // a test table read top to bottom
		name string
		args map[string]any
		want []string
		dev  string
	}{
		{codemode.ToolRN, map[string]any{"action": "up", "app": "RnShell", "port": number("8081"), "forward": []any{number("18990"), number("3000")}, "waitFor": "Home"},
			[]string{"rn", "up", "RnShell", "--port", "8081", "--forward", "18990", "--forward", "3000", "--wait-for", "Home", "--json"}, ""},
		{codemode.ToolRN, map[string]any{"action": "up"}, []string{"rn", "up", "--json"}, ""},
		{codemode.ToolRN, map[string]any{"action": "down", "device": "d2"}, []string{"rn", "down", "--json"}, "d2"},
		{codemode.ToolRN, map[string]any{"action": "status"}, []string{"rn", "status", "--json"}, ""},
		{codemode.ToolForward, map[string]any{"action": "address"}, []string{"forward", "address", "--json"}, ""},
		{codemode.ToolForward, map[string]any{"action": "status"}, []string{"forward", "status", "--json"}, ""},
		{codemode.ToolForward, map[string]any{"action": "allow", "target": "LocalHost:8081"}, []string{"forward", "allow", "localhost:8081", "--json"}, ""},
		{codemode.ToolForward, map[string]any{"action": "allow", "target": "127.0.0.1:3000"}, []string{"forward", "allow", "127.0.0.1:3000", "--json"}, ""},
		{codemode.ToolForward, map[string]any{"action": "allow", "target": "[::1]:3000"}, []string{"forward", "allow", "[::1]:3000", "--json"}, ""},
		{codemode.ToolForward, map[string]any{"action": "start", "port": number("8081")}, []string{"forward", "8081", "--json"}, ""},
		{codemode.ToolForward, map[string]any{"action": "start", "port": number("18080"), "to": "localhost:8081"}, []string{"forward", "18080", "--to", "localhost:8081", "--json"}, ""},
		{codemode.ToolForward, map[string]any{"action": "rm", "port": number("8081")}, []string{"forward", "rm", "8081", "--json"}, ""},
	} {
		got, device, refusal := argvOf(c.name, c.args)
		if refusal != nil || !slices.Equal(got, c.want) || device != c.dev {
			t.Errorf("%s %v: %v device %q refusal %v, want %v %q", c.name, c.args, got, device, refusal, c.want, c.dev)
		}
	}
}

// What the agent may not do from here: the allowlist is the person's, so only this machine's own loopback goes on it; an
// argument the action does not take, an out-of-range port or an option-shaped word is refused before any command is built.
func TestArgvRefusesWhatOnlyThePersonMayDo(t *testing.T) {
	for _, c := range []struct {
		name   string
		args   map[string]any
		reason string
	}{
		{codemode.ToolForward, map[string]any{"action": "allow", "target": "192.0.2.5:5432"}, "not on this machine's own loopback"},
		{codemode.ToolForward, map[string]any{"action": "allow", "target": "internal.example.com:443"}, "not on this machine's own loopback"},
		{codemode.ToolForward, map[string]any{"action": "allow", "target": "localhost:0"}, "port"},
		{codemode.ToolForward, map[string]any{"action": "allow", "target": "localhost"}, "localhost:PORT"},
		{codemode.ToolForward, map[string]any{"action": "allow"}, "needs target"},
		{codemode.ToolForward, map[string]any{"action": "start", "port": number("8081"), "to": "169.254.169.254:80"}, "not on this machine's own loopback"},
		{codemode.ToolForward, map[string]any{"action": "start", "port": number("70000")}, "port number"},
		{codemode.ToolForward, map[string]any{"action": "start", "port": "8081"}, "port number"},
		{codemode.ToolForward, map[string]any{"action": "start", "port": number("8081"), "--all": true}, `does not take "--all"`},
		{codemode.ToolForward, map[string]any{"action": "status", "port": number("8081")}, `does not take "port"`},
		{codemode.ToolForward, map[string]any{"action": "agent"}, "forward action is"},
		{codemode.ToolRN, map[string]any{"action": "up", "app": "--forward=22"}, "name of an added app"},
		{codemode.ToolRN, map[string]any{"action": "up", "app": "A", "forward": []any{number("1"), number("2"), number("3"), number("4"), number("5"), number("6"), number("7"), number("8")}}, "up to 7"},
		{codemode.ToolRN, map[string]any{"action": "up", "forward": []any{number("0")}}, "port number"},
		{codemode.ToolRN, map[string]any{"action": "up", "waitFor": "bad\nlabel"}, "label"},
		{codemode.ToolRN, map[string]any{"action": "adapter"}, "up, down, status or reload"},
		{codemode.ToolRN, map[string]any{"action": "down", "app": "A"}, `does not take "app"`},
		{codemode.ToolRN, map[string]any{"action": "up", "device": "../x"}, "device"},
		{"no-such-tool", map[string]any{"action": "up"}, "not a machine tool"},
	} {
		argv, _, refusal := argvOf(c.name, c.args)
		if refusal == nil || !strings.Contains(refusal.Message, c.reason) || argv != nil {
			t.Errorf("%s %v: %v %v, want a refusal naming %q", c.name, c.args, argv, refusal, c.reason)
		}
	}
}

// A runner answers the command's own JSON line, with the context and device words first and none of the caller's
// FROSTLINE_* variables; a command that fails with text only is a typed failure; a daemon that keeps the pipe open does not hold
// the answer.
func TestCallRunsThisFrontWithTheContextAndANormalisedEnvironment(t *testing.T) {
	dir := t.TempDir()
	front := filepath.Join(dir, "front")
	script := "#!/bin/sh\nif [ \"$FROSTLINE_SECRET\" != \"\" ]; then echo '{\"ok\":false,\"error\":\"leak\"}'; exit 1; fi\n" +
		"case \"$*\" in *'rn down'*) (sleep 30 &) ; echo '{\"ok\":true,\"cmd\":\"rn\",\"words\":\"'\"$*\"'\",\"config\":\"'\"$FROSTLINE_CONFIG\"'\"}'; exit 0;;\n" +
		"*'rn status'*) echo 'x it broke' >&2; exit 2;; esac\necho '{\"ok\":true,\"words\":\"'\"$*\"'\",\"config\":\"'\"$FROSTLINE_CONFIG\"'\"}'\n"
	if err := os.WriteFile(front, []byte(script), 0o700); err != nil { //nolint:gosec // a test script
		t.Fatal(err)
	}
	run := &Runner{Executable: front, Context: "evalbox", ConfigDir: "/conf", Environ: []string{"FROSTLINE_SECRET=1", "PATH=/usr/bin:/bin"}, device: "d1"}
	answer := run.Call(context.Background(), codemode.ToolForward, raw(map[string]any{"action": "status", "device": "d2"}))
	if !answer.IsTrue("ok") || answer.Text("words") != "--context evalbox --device d2 forward status --json" || answer.Text("config") != "/conf" {
		t.Fatalf("%s", answer.JSON(codemode.JSONStyle{Compact: true}))
	}
	if got := run.Call(context.Background(), codemode.ToolRN, raw(map[string]any{"action": "down"})); !got.IsTrue("ok") || !strings.Contains(got.Text("words"), "--device d1 rn down") {
		t.Fatalf("a daemon holding the pipe held the answer: %s", got.JSON(codemode.JSONStyle{Compact: true}))
	}
	failed := run.Call(context.Background(), codemode.ToolRN, raw(map[string]any{"action": "status"}))
	if failed.IsTrue("ok") || failed.Text("error") != "cli" || !strings.Contains(failed.Text("message"), "it broke") {
		t.Fatalf("%s", failed.JSON(codemode.JSONStyle{Compact: true}))
	}
	refused := run.Call(context.Background(), codemode.ToolForward, raw(map[string]any{"action": "allow", "target": "10.1.1.1:22"}))
	if refused.IsTrue("ok") || refused.Text("error") != "usage" || !strings.Contains(refused.Text("next"), "in your terminal") {
		t.Fatalf("%s", refused.JSON(codemode.JSONStyle{Compact: true}))
	}
}

// A front that records its words and the allowlist mark, and keeps what a real one keeps: the forwards (a daemon's pid and start
// time each) and the RN session (its keeper's pid), so the tests can see whose is whose. It answers as the real front does:
// `forward PORT` the new forward, `forward status` the live ones, `rn up` the keeper's pid, `rn status` the live keeper's, and
// ok to the rest. `claim ID` answers ok, or a refusal while a file `refuse-claim` exists. A file `slow-up` makes `rn up` take a second and end early (as an interrupted front does) on SIGTERM; a file
// `deaf-up` makes it take a second and ignore SIGTERM.
func recordingFront(t *testing.T) (front, log string) {
	t.Helper()
	dir := t.TempDir()
	front, log = filepath.Join(dir, "front"), filepath.Join(dir, "log")
	body := `#!/bin/sh
S=` + dir + `
echo "$* [$FROSTLINE_DEVICE|$FROSTLINE_FORWARD_ADDED_BY]" >> $S/log
shift 4
next() { n=$(cat $S/counter 2>/dev/null || echo 100); n=$((n+1)); echo $n > $S/counter; }
case "$1 $2" in
"forward status")
  rows=""
  for f in $S/fwd-*; do
    [ -e "$f" ] || continue
    read pid since < $f
    rows="$rows{\"id\":\"${f##*/fwd-}\",\"pid\":$pid,\"since\":$since},"
  done
  echo "{\"ok\":true,\"forwards\":[${rows%,}]}";;
"forward rm") rm -f $S/fwd-$3; echo '{"ok":true}';;
"rn up")
  if [ -e $S/slow-up ]; then trap 'echo "{\"ok\":false,\"error\":\"rn\",\"message\":\"interrupted while the RN session started\"}"; exit 130' TERM; sleep 1 & wait $!; fi
  if [ -e $S/deaf-up ]; then trap '' TERM; sleep 1; fi
  next; echo $n > $S/keeper
  echo "{\"ok\":true,\"keeper_pid\":$n,\"run\":\"/state/run-$n\"}";;
"rn status")
  if [ -e $S/keeper ]; then echo "{\"ok\":true,\"keeper_pid\":$(cat $S/keeper)}"; else echo '{"ok":false,"error":"rn","message":"no RN session"}'; exit 1; fi;;
"rn down") rm -f $S/keeper; echo '{"ok":true}';;
claim\ *)
  if [ -e $S/refuse-claim ]; then echo '{"ok":false,"error":"permission","message":"device a-s1 belongs to another account, so it cannot be claimed"}'; exit 1; fi
  echo "{\"ok\":true,\"device\":\"a-$2\",\"owner\":\"alice\"}";;
forward\ [0-9]*) next; echo "$n $n.5" > $S/fwd-$2; echo "{\"ok\":true,\"forward\":{\"id\":\"$2\",\"pid\":$n,\"since\":$n.5}}";;
*) echo '{"ok":true}';;
esac
`
	if err := os.WriteFile(front, []byte(body), 0o700); err != nil { //nolint:gosec // a test script
		t.Fatal(err)
	}
	return front, log
}

// person runs the front as the person at the keyboard would, on the same state the agent's calls changed.
func person(t *testing.T, front string, words ...string) {
	t.Helper()
	if out, err := exec.CommandContext(t.Context(), front, append([]string{"--context", "box", "--device", "a-s1"}, words...)...).CombinedOutput(); err != nil { //nolint:gosec // the test's own script
		t.Fatalf("%v: %v %s", words, err, out)
	}
}

func lines(t *testing.T, path string) []string {
	t.Helper()
	data, err := os.ReadFile(path) //nolint:gosec // the test's own file
	if err != nil {
		return []string{}
	}
	return strings.Split(strings.TrimSpace(string(data)), "\n")
}

func upCall() json.RawMessage { return raw(map[string]any{"action": "up", "app": "RnShell"}) }

// REVIEW-1818 B1: a call that names no device runs on the session's device, however the session got it, and never on the
// context's default device (which is the person's own).
func TestACallThatNamesNoDeviceRunsOnTheSessionsDevice(t *testing.T) {
	front, log := recordingFront(t)
	t.Setenv("FROSTLINE_DEVICE", "persons-own")
	session := New(front, &remote.Resolved{Context: remote.Context{Name: "box", Device: "persons-own"}}, func() (string, error) { return t.TempDir(), nil }, "rowan-2")
	if got := session.Call(t.Context(), codemode.ToolRN, upCall()); !got.IsTrue("ok") {
		t.Fatalf("%s", got.JSON(codemode.JSONStyle{Compact: true}))
	}
	if got := lines(t, log); len(got) != 1 || got[0] != "--context box --device rowan-2 rn up RnShell --json [|]" {
		t.Fatalf("the front ran %q", got)
	}
	// The box names a device too: the one the session was given stays.
	session.Learn("s1", "a-s1")
	session.Call(t.Context(), codemode.ToolForward, raw(map[string]any{"action": "status"}))
	if got := lines(t, log); got[1] != "--context box --device rowan-2 forward status --json [|]" {
		t.Fatalf("a learned device replaced the given one: %q", got)
	}
	// A device the call names is that device.
	session.Call(t.Context(), codemode.ToolForward, raw(map[string]any{"action": "status", "device": "other"}))
	if got := lines(t, log); got[2] != "--context box --device other forward status --json [|]" {
		t.Fatalf("%q", got)
	}
}

// An anonymous session has no device until the box names one in its first answer. Until then a call that names none is refused,
// and the front does not run; the box's answer to initialize (and nothing else it sends) names it.
func TestAnAnonymousSessionLearnsItsDeviceFromTheBox(t *testing.T) {
	front, log := recordingFront(t)
	session := New(front, &remote.Resolved{Context: remote.Context{Name: "box"}}, func() (string, error) { return t.TempDir(), nil }, "")
	refused := session.Call(t.Context(), codemode.ToolRN, upCall())
	if refused.IsTrue("ok") || refused.Text("error") != "usage" || !strings.Contains(refused.Text("message"), "has not named yet") || len(lines(t, log)) != 0 {
		t.Fatalf("a call with no device ran or was not refused clearly: %s %q", refused.JSON(codemode.JSONStyle{Compact: true}), lines(t, log))
	}
	note := "Agent session s1 uses device a-s1. Reconnect with frostline mcp --session s1."
	session.Observe([]byte(`{"jsonrpc":"2.0","id":4,"result":{"content":[{"type":"text","text":"` + note + `"}]}}`)) // a tool's text is not the box's word
	session.Observe([]byte(`{"jsonrpc":"2.0","method":"notifications/message","params":{"instructions":"` + note + `"}}`))
	if got := session.Call(t.Context(), codemode.ToolRN, upCall()); got.IsTrue("ok") {
		t.Fatalf("text that was not the initialize answer named a device: %s", got.JSON(codemode.JSONStyle{Compact: true}))
	}
	session.Observe([]byte(`{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-06-18","instructions":"Use execute.\n` + note + `"}}`))
	if got := session.Call(t.Context(), codemode.ToolRN, upCall()); !got.IsTrue("ok") {
		t.Fatalf("%s", got.JSON(codemode.JSONStyle{Compact: true}))
	}
	if got := lines(t, log); len(got) != 2 || got[0] != "--context box --device a-s1 claim s1 --json [|]" || got[1] != "--context box --device a-s1 rn up RnShell --json [|]" {
		t.Fatalf("the front ran %q", got)
	}
	// Once named, a later line cannot rename it.
	session.Observe([]byte(`{"jsonrpc":"2.0","id":9,"result":{"instructions":"Agent session s2 uses device rowan-2. Reconnect with frostline mcp --session s2."}}`))
	session.Call(t.Context(), codemode.ToolRN, raw(map[string]any{"action": "status"}))
	if got := lines(t, log); got[2] != "--context box --device a-s1 rn status --json [|]" {
		t.Fatalf("%q", got)
	}
}

// What the agent starts ends with the session: its forwards and its RN session, on the device it started them on, and nothing
// else (the person's own forwards and the allowlist stay). A forward or RN session the agent ended itself is not ended twice.
// Each is ended only after the front says it is still the one the agent started (REVIEW-1822b N2).
func TestWhatTheAgentStartedEndsWithTheSession(t *testing.T) {
	front, log := recordingFront(t)
	session := New(front, &remote.Resolved{Context: remote.Context{Name: "box"}}, func() (string, error) { return t.TempDir(), nil }, "a-s1")
	call := func(tool string, args map[string]any) {
		t.Helper()
		if got := session.Call(t.Context(), tool, raw(args)); !got.IsTrue("ok") {
			t.Fatalf("%s %v: %s", tool, args, got.JSON(codemode.JSONStyle{Compact: true}))
		}
	}
	call(codemode.ToolRN, map[string]any{"action": "up", "app": "RnShell", "forward": []any{number("18990")}})
	call(codemode.ToolForward, map[string]any{"action": "start", "port": number("8081")})
	call(codemode.ToolForward, map[string]any{"action": "start", "port": number("9090")})
	call(codemode.ToolForward, map[string]any{"action": "start", "port": number("9090")}) // started again: ended once
	call(codemode.ToolForward, map[string]any{"action": "start", "port": number("7070"), "device": "other"})
	call(codemode.ToolForward, map[string]any{"action": "rm", "port": number("8081")}) // the agent ended it itself
	call(codemode.ToolForward, map[string]any{"action": "status"})
	before := len(lines(t, log))
	session.End(t.Context())
	got := lines(t, log)[before:]
	want := []string{
		"--context box --device a-s1 forward status --json [|]",
		"--context box --device a-s1 forward rm 9090 --json [|]",
		"--context box --device a-s1 rn status --json [|]",
		"--context box --device a-s1 rn down --json [|]",
		"--context box --device other forward status --json [|]",
		"--context box --device other forward rm 7070 --json [|]",
	}
	slices.Sort(got)
	slices.Sort(want)
	if !slices.Equal(got, want) {
		t.Fatalf("the session ended %q, want %q", got, want)
	}
	session.End(t.Context())
	if again := lines(t, log); len(again) != before+len(want) {
		t.Fatalf("a second end ran more: %q", again[before+len(want):])
	}
	session = New(front, &remote.Resolved{Context: remote.Context{Name: "box"}}, func() (string, error) { return t.TempDir(), nil }, "a-s1")
	call(codemode.ToolRN, map[string]any{"action": "up", "app": "RnShell"})
	call(codemode.ToolRN, map[string]any{"action": "down"})
	n := len(lines(t, log))
	session.End(t.Context())
	if len(lines(t, log)) != n {
		t.Fatalf("an RN session the agent took down was taken down again")
	}
	// A call that failed started nothing.
	failing := filepath.Join(t.TempDir(), "front")
	if err := os.WriteFile(failing, []byte("#!/bin/sh\necho '{\"ok\":false}'\nexit 1\n"), 0o700); err != nil { //nolint:gosec // a test script
		t.Fatal(err)
	}
	broken := New(failing, &remote.Resolved{Context: remote.Context{Name: "box"}}, func() (string, error) { return t.TempDir(), nil }, "a-s2")
	broken.Call(t.Context(), codemode.ToolForward, raw(map[string]any{"action": "start", "port": number("8081")}))
	if len(broken.started) != 0 {
		t.Fatalf("a forward that did not start is ended later: %v", broken.started)
	}
}

// An allowlist entry the agent adds is the agent's and says so: the front is told, for that one command, which session.
func TestAnAgentsAllowIsMarkedAsTheAgents(t *testing.T) {
	front, log := recordingFront(t)
	session := New(front, &remote.Resolved{Context: remote.Context{Name: "box"}}, func() (string, error) { return t.TempDir(), nil }, "a-s1")
	session.Learn("s1", "a-s1")
	session.Call(t.Context(), codemode.ToolForward, raw(map[string]any{"action": "allow", "target": "localhost:8081"}))
	session.Call(t.Context(), codemode.ToolForward, raw(map[string]any{"action": "status"}))
	got := lines(t, log)
	if got[0] != "--context box --device a-s1 forward allow localhost:8081 --json [|agent:s1]" || got[1] != "--context box --device a-s1 forward status --json [|]" {
		t.Fatalf("%q", got)
	}
}

// REVIEW-1822b N2: a forward or an RN session the person put in the place of the agent's, on the same device and port, is the
// person's: the end of the agent's session leaves it, and still ends the agent's own next to it.
func TestTheEndLeavesWhatThePersonPutInThePlaceOfTheAgents(t *testing.T) {
	front, log := recordingFront(t)
	session := New(front, &remote.Resolved{Context: remote.Context{Name: "box"}}, func() (string, error) { return t.TempDir(), nil }, "a-s1")
	call := func(tool string, args map[string]any) {
		t.Helper()
		if got := session.Call(t.Context(), tool, raw(args)); !got.IsTrue("ok") {
			t.Fatalf("%s %v: %s", tool, args, got.JSON(codemode.JSONStyle{Compact: true}))
		}
	}
	call(codemode.ToolForward, map[string]any{"action": "start", "port": number("9090")})
	call(codemode.ToolForward, map[string]any{"action": "start", "port": number("9091")})
	call(codemode.ToolRN, map[string]any{"action": "up", "app": "RnShell"})
	// The person ends the agent's 9090 and RN session and starts their own in the same places.
	person(t, front, "forward", "rm", "9090")
	person(t, front, "forward", "9090", "--json")
	person(t, front, "rn", "down")
	person(t, front, "rn", "up", "Theirs", "--json")
	before := len(lines(t, log))
	session.End(t.Context())
	var ran []string
	for _, line := range lines(t, log)[before:] {
		ran = append(ran, strings.TrimSuffix(strings.TrimPrefix(line, "--context box --device a-s1 "), " --json [|]"))
	}
	if want := []string{"forward status", "forward rm 9091", "rn status"}; !slices.Equal(ran, want) {
		t.Fatalf("the end ran %q, want %q: the person's forward on 9090 and their RN session stay", ran, want)
	}
	if data, err := os.ReadFile(filepath.Join(filepath.Dir(front), "keeper")); err != nil || len(data) == 0 {
		t.Fatalf("the person's RN session was taken down: %v", err)
	}
}

// REVIEW-1822b N1: a session that ends while an `rn up` is still running does not leave that RN session behind. The call is
// asked to stop (SIGTERM, as a person's Ctrl-C), End waits for it, and whatever it started is ended.
func TestTheEndWaitsForACallStillRunning(t *testing.T) {
	for _, c := range []struct{ name, mark, finishes string }{
		{"a call that stops when asked", "slow-up", "interrupted"},
		{"a call that ignores the request and finishes", "deaf-up", "ok"},
	} {
		t.Run(c.name, func(t *testing.T) {
			front, log := recordingFront(t)
			dir := filepath.Dir(front)
			if err := os.WriteFile(filepath.Join(dir, c.mark), nil, 0o600); err != nil {
				t.Fatal(err)
			}
			session := New(front, &remote.Resolved{Context: remote.Context{Name: "box"}}, func() (string, error) { return t.TempDir(), nil }, "a-s1")
			answered := make(chan *codemode.Record, 1)
			go func() { answered <- session.Call(t.Context(), codemode.ToolRN, upCall()) }()
			deadline := time.Now().Add(5 * time.Second)
			for len(lines(t, log)) < 1 || lines(t, log)[0] == "" {
				if time.Now().After(deadline) {
					t.Fatal("rn up never started")
				}
				time.Sleep(10 * time.Millisecond)
			}
			time.Sleep(200 * time.Millisecond) // it is inside its second now
			session.End(t.Context())
			select {
			case got := <-answered:
				if c.finishes == "ok" != got.IsTrue("ok") {
					t.Fatalf("the call answered %s", got.JSON(codemode.JSONStyle{Compact: true}))
				}
			default:
				t.Fatal("End returned before the call it was waiting for")
			}
			ran := strings.Join(lines(t, log), "\n")
			if !strings.Contains(ran, "rn down") {
				t.Fatalf("the RN session the call was starting was left: %s", ran)
			}
			if _, err := os.Stat(filepath.Join(dir, "keeper")); err == nil {
				t.Fatalf("the keeper of the call's RN session still holds the device after the session ended")
			}
			n := len(lines(t, log))
			if again := session.Call(t.Context(), codemode.ToolForward, raw(map[string]any{"action": "status"})); again.IsTrue("ok") || len(lines(t, log)) != n {
				t.Fatalf("a call after the end ran: %s", again.JSON(codemode.JSONStyle{Compact: true}))
			}
		})
	}
}

// A call refused by the front for a reason that does not need a device down (the device is up already, so nothing was started)
// leaves nothing to end.
func TestACallThatStartedNothingLeavesNothingToEnd(t *testing.T) {
	front := filepath.Join(t.TempDir(), "front")
	log := front + ".log"
	body := "#!/bin/sh\necho \"$*\" >> " + log + "\necho '{\"ok\":false,\"error\":\"rn\",\"device_started\":false,\"message\":\"the selected device is already up\"}'\nexit 1\n"
	if err := os.WriteFile(front, []byte(body), 0o700); err != nil { //nolint:gosec // a test script
		t.Fatal(err)
	}
	session := New(front, &remote.Resolved{Context: remote.Context{Name: "box"}}, func() (string, error) { return t.TempDir(), nil }, "a-s1")
	if got := session.Call(t.Context(), codemode.ToolRN, upCall()); got.IsTrue("ok") {
		t.Fatalf("%s", got.JSON(codemode.JSONStyle{Compact: true}))
	}
	session.End(t.Context())
	if got := lines(t, log); len(got) != 1 {
		t.Fatalf("the end ran more after a call that started nothing: %q", got)
	}
}

// The first rn up (or forward start) on the session's own fresh device claims it first, once: the box arms a forward only for a
// device's owner, and a session's device is owned after its first up, which an agent's first rn up cannot wait for.
func TestTheFirstRNOnTheSessionsOwnDeviceClaimsItFirst(t *testing.T) {
	front, log := recordingFront(t)
	session := New(front, &remote.Resolved{Context: remote.Context{Name: "box"}}, func() (string, error) { return t.TempDir(), nil }, "")
	session.Learn("s1", "a-s1")
	if got := session.Call(t.Context(), codemode.ToolRN, upCall()); !got.IsTrue("ok") {
		t.Fatalf("%s", got.JSON(codemode.JSONStyle{Compact: true}))
	}
	session.Call(t.Context(), codemode.ToolForward, raw(map[string]any{"action": "start", "port": number("18992")}))
	session.Call(t.Context(), codemode.ToolForward, raw(map[string]any{"action": "status"}))
	want := []string{
		"--context box --device a-s1 claim s1 --json [|]",
		"--context box --device a-s1 rn up RnShell --json [|]",
		"--context box --device a-s1 forward 18992 --json [|]",
		"--context box --device a-s1 forward status --json [|]",
	}
	if got := lines(t, log); !slices.Equal(got, want) {
		t.Fatalf("the front ran %q, want %q", got, want)
	}
}

// Only the session's own device is claimed: a device the session was given, another session's device named in a call, and calls
// that arm nothing (status, allow, rm) never run `claim`.
func TestOnlyTheSessionsOwnDeviceIsClaimed(t *testing.T) {
	front, log := recordingFront(t)
	given := New(front, &remote.Resolved{Context: remote.Context{Name: "box"}}, func() (string, error) { return t.TempDir(), nil }, "rowan-2")
	given.Learn("s1", "a-s1") // the box named a-s1, but the session was given rowan-2, which stays
	given.Call(t.Context(), codemode.ToolRN, upCall())
	own := New(front, &remote.Resolved{Context: remote.Context{Name: "box"}}, func() (string, error) { return t.TempDir(), nil }, "")
	own.Learn("s1", "a-s1")
	own.Call(t.Context(), codemode.ToolRN, raw(map[string]any{"action": "up", "app": "RnShell", "device": "a-s2"}))
	own.Call(t.Context(), codemode.ToolRN, raw(map[string]any{"action": "up", "app": "RnShell", "device": "a-s1x"}))
	own.Call(t.Context(), codemode.ToolRN, raw(map[string]any{"action": "status"}))
	own.Call(t.Context(), codemode.ToolForward, raw(map[string]any{"action": "rm", "port": number("1")}))
	for _, line := range lines(t, log) {
		if strings.Contains(line, "claim") {
			t.Fatalf("a claim was asked for: %q", lines(t, log))
		}
	}
}

// The box refuses a claim (another account owns the device): that is the call's answer, and nothing is armed. A refusal does not
// stick: the next call asks again.
func TestARefusedClaimIsTheAnswerAndArmsNothing(t *testing.T) {
	front, log := recordingFront(t)
	refuse := filepath.Join(filepath.Dir(front), "refuse-claim")
	if err := os.WriteFile(refuse, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	session := New(front, &remote.Resolved{Context: remote.Context{Name: "box"}}, func() (string, error) { return t.TempDir(), nil }, "")
	session.Learn("s1", "a-s1")
	got := session.Call(t.Context(), codemode.ToolRN, upCall())
	if got.IsTrue("ok") || got.Text("error") != "permission" || !strings.Contains(got.Text("message"), "another account") || got.Text("next") == "" {
		t.Fatalf("%s", got.JSON(codemode.JSONStyle{Compact: true}))
	}
	if err := os.Remove(refuse); err != nil {
		t.Fatal(err)
	}
	if again := session.Call(t.Context(), codemode.ToolRN, upCall()); !again.IsTrue("ok") {
		t.Fatalf("%s", again.JSON(codemode.JSONStyle{Compact: true}))
	}
	want := []string{"--context box --device a-s1 claim s1 --json [|]", "--context box --device a-s1 claim s1 --json [|]", "--context box --device a-s1 rn up RnShell --json [|]"}
	if all := lines(t, log); !slices.Equal(all, want) {
		t.Fatalf("the front ran %q, want %q", all, want)
	}
}

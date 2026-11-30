package machine

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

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

// A front that records its words and the allowlist mark, and answers ok.
func recordingFront(t *testing.T) (front, log string) {
	t.Helper()
	dir := t.TempDir()
	front, log = filepath.Join(dir, "front"), filepath.Join(dir, "log")
	body := "#!/bin/sh\necho \"$* [$FROSTLINE_DEVICE|$FROSTLINE_FORWARD_ADDED_BY]\" >> " + log + "\necho '{\"ok\":true}'\n"
	if err := os.WriteFile(front, []byte(body), 0o700); err != nil { //nolint:gosec // a test script
		t.Fatal(err)
	}
	return front, log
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
	if got := lines(t, log); len(got) != 1 || got[0] != "--context box --device a-s1 rn up RnShell --json [|]" {
		t.Fatalf("the front ran %q", got)
	}
	// Once named, a later line cannot rename it.
	session.Observe([]byte(`{"jsonrpc":"2.0","id":9,"result":{"instructions":"Agent session s2 uses device rowan-2. Reconnect with frostline mcp --session s2."}}`))
	session.Call(t.Context(), codemode.ToolRN, raw(map[string]any{"action": "status"}))
	if got := lines(t, log); got[1] != "--context box --device a-s1 rn status --json [|]" {
		t.Fatalf("%q", got)
	}
}

// What the agent starts ends with the session: its forwards and its RN session, on the device it started them on, and nothing
// else (the person's own forwards and the allowlist stay). A forward or RN session the agent ended itself is not ended twice.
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
		"--context box --device a-s1 forward rm 9090 --json [|]",
		"--context box --device a-s1 rn down --json [|]",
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

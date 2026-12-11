package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/api/mcp"
	"frostline/cli/frontdocs"
	"frostline/schema"
	"frostline/session"
)

func mcpApp(t *testing.T, state, self string, stdin string) (*frontend, *bytes.Buffer, *bytes.Buffer) {
	t.Helper()
	var stdout, stderr bytes.Buffer
	env := map[string]string{"XDG_STATE_HOME": state, "FROSTLINE_STATE": state, "USER": "alice"}
	app := &frontend{stdin: strings.NewReader(stdin), stdout: &stdout, stderr: &stderr,
		getenv:     func(key string) string { return env[key] },
		lookupEnv:  func(key string) (string, bool) { value, ok := env[key]; return value, ok },
		executable: self,
		legacy:     func(string, []string) int { t.Error("legacy route"); return 125 }}
	return app, &stdout, &stderr
}

func TestMCPHelpConnectAndInstall(t *testing.T) {
	app, stdout, _ := mcpApp(t, t.TempDir(), "/bin/true", "")
	if code := app.run(t.Context(), []string{"mcp", "--help"}); code != 0 || !strings.Contains(stdout.String(), "Usage\n  frostline mcp [flags]") ||
		!strings.Contains(stdout.String(), "--device NAME") || stdout.String() != frontdocs.MCPPage.Render(0, false) {
		t.Fatalf("help %d %q", code, stdout.String())
	}
	app, stdout, _ = mcpApp(t, t.TempDir(), "/bin/true", "")
	if code := app.run(t.Context(), []string{"mcp", "--connect"}); code != 0 || stdout.String() != "frostline mcp install --device alice\n" {
		t.Fatalf("connect %d %q", code, stdout.String())
	}
	app, stdout, _ = mcpApp(t, t.TempDir(), "/bin/true", "")
	if code := app.run(t.Context(), []string{"mcp", "install"}); code != 2 || !strings.Contains(stdout.String(), `"run mcp install on your own machine, after the install line your admin gave you has logged it in: it writes that machine's agent configs"`) {
		t.Fatalf("install %d %q", code, stdout.String())
	}
	app, _, stderr := mcpApp(t, t.TempDir(), "/bin/true", "")
	if code := app.run(t.Context(), []string{"mcp", "--bogus"}); code != 2 || !strings.Contains(stderr.String(), "unrecognized arguments: --bogus") {
		t.Fatalf("bogus %d %q", code, stderr.String())
	}
}

func TestServeMCPIsOneAgentSession(t *testing.T) {
	state := t.TempDir()
	requests := `{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}` + "\n" + `{"jsonrpc":"2.0","id":2,"method":"ping"}` + "\n"
	app, stdout, stderr := mcpApp(t, state, "/bin/true", requests)
	if code := app.run(t.Context(), []string{"mcp", "--name", "agent1", "--grace", "30"}); code != 0 {
		t.Fatalf("serve %d %s", code, stderr.String())
	}
	lines := strings.Split(strings.TrimSpace(stdout.String()), "\n")
	var init struct {
		Result struct {
			Instructions string `json:"instructions"`
		} `json:"result"`
	}
	if len(lines) != 2 || json.Unmarshal([]byte(lines[0]), &init) != nil ||
		!strings.HasSuffix(init.Result.Instructions, "\nAgent session agent1 uses device a-agent1. Reconnect with frostline mcp --session agent1.") {
		t.Fatalf("responses %q", lines)
	}
	store, err := session.Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state}[key] })
	if err != nil {
		t.Fatal(err)
	}
	// a connection that ran no tool ended its session itself: nothing of it was up, so no keeper waits out a grace
	if store.Has("agent1") {
		t.Fatalf("an unused session outlived its connection: %+v", store.Read("agent1"))
	}
	execute := `{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"execute","arguments":{"script":"return 1"}}}` + "\n"
	app, _, stderr = mcpApp(t, state, "/bin/true", requests+execute)
	if code := app.run(t.Context(), []string{"mcp", "--name", "agent1", "--grace", "30"}); code != 0 {
		t.Fatalf("serve %d %s", code, stderr.String())
	}
	record := store.Read("agent1")
	if record == nil || record.Kind != session.KindMCP || record.PID != os.Getpid() || record.LeftPID != os.Getpid() ||
		record.LeftAt == nil || record.GraceS == nil || *record.GraceS != 30 || record.Unused {
		t.Fatalf("session record %+v", record)
	}
	app, _, stderr = mcpApp(t, state, "/bin/true", "")
	if code := app.run(t.Context(), []string{"mcp", "--grace", "2"}); code != 2 || !strings.Contains(stderr.String(), "--grace takes 5 to 3600 seconds") {
		t.Fatalf("bad grace %d %q", code, stderr.String())
	}
}

// BUG-skill-copies-never-refresh: an agent's server start brings an installed skill copy to this build's text, also a member's
// own copies on the box when serve starts the server for their laptop. Root has no agent's copies.
func TestServeMCPRefreshesTheInstalledSkill(t *testing.T) {
	for _, as := range []string{"agent", "piped", "served", "root"} {
		home := t.TempDir()
		skill := writeOldSkill(t, home)
		app, _, stderr := mcpApp(t, t.TempDir(), "/bin/true", `{"jsonrpc":"2.0","id":1,"method":"ping"}`+"\n")
		getenv := app.getenv
		app.getenv = func(key string) string {
			switch {
			case key == "HOME":
				return home
			case key == session.PipeEnv && as == "piped", key == "FROSTLINE_SERVE_CHILD" && as == "served":
				return "1"
			}
			return getenv(key)
		}
		app.confDir = func() (string, error) { return filepath.Join(home, ".config", "frostline"), nil }
		if as == "root" {
			app.uid = func() int { return 0 }
		}
		app.run(t.Context(), []string{"mcp", "--name", "agent1"})
		got, err := os.ReadFile(skill) //nolint:gosec // the test's own folder
		if err != nil {
			t.Fatal(err)
		}
		refreshed := string(got) == schema.AgentSkillText() && strings.Contains(stderr.String(), skill+" now has this build's text")
		if refreshed != (as != "root") {
			t.Fatalf("%s: %.60q %q", as, got, stderr.String())
		}
	}
}

// writeOldSkill puts an older build's skill where Claude Code reads it under home and returns its path.
func writeOldSkill(t *testing.T, home string) string {
	t.Helper()
	skill := filepath.Join(home, ".claude", "skills", "frostline", "SKILL.md")
	if err := os.MkdirAll(filepath.Dir(skill), 0o750); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(skill, []byte(schema.StampSkill("---\nname: frostline\n---\nRun `frostline add APP`.\n")), 0o644); err != nil { //nolint:gosec // not a secret
		t.Fatal(err)
	}
	return skill
}

const fakeMCPServer = `#!/bin/sh
read -r line
case "$line" in *'"name":"execute"'*) ;; *) exit 3 ;; esac
printf '%s\n' '{"jsonrpc":"2.0","id":7,"result":{"isError":false}}'
printf '%s\n' '{"jsonrpc":"2.0","id":1,"result":{"content":[{"type":"text","text":"{\"ok\":false}"}],"isError":true}}'
`

func TestMCPCallPrintsTheToolResult(t *testing.T) {
	dir := t.TempDir()
	self := filepath.Join(dir, "frostline")
	err := os.WriteFile(self, []byte(fakeMCPServer), 0o700) // #nosec G306 -- a test executable
	if err != nil {
		t.Fatal(err)
	}
	app, stdout, _ := mcpApp(t, dir, self, "")
	if code := app.run(t.Context(), []string{"mcp", "call", "execute", `{"script":"x"}`}); code != 1 ||
		stdout.String() != `{"content":[{"type":"text","text":"{\"ok\":false}"}],"isError":true}`+"\n" {
		t.Fatalf("call %d %q", code, stdout.String())
	}
	app, stdout, _ = mcpApp(t, dir, self, "")
	if code := app.run(t.Context(), []string{"mcp", "call", "execute", "[1]"}); code != 2 ||
		stdout.String() != `{"ok":false,"error":"usage","message":"tool arguments must be a JSON object"}`+"\n" {
		t.Fatalf("bad arguments %d %q", code, stdout.String())
	}
}

func TestSelfInvokerHoldsItsDeadlineAgainstAStuckGrandchild(t *testing.T) {
	dir := t.TempDir()
	stuck := filepath.Join(dir, "frostline")
	err := os.WriteFile(stuck, []byte("#!/bin/sh\nsleep 30 &\nsleep 30\n"), 0o700) // #nosec G306 -- a test executable
	if err != nil {
		t.Fatal(err)
	}
	started := time.Now()
	_, _, err = selfInvoker{path: stuck, timeout: 300 * time.Millisecond}.Invoke(t.Context(), []string{"run"}, nil)
	if !errors.Is(err, mcp.ErrInvokeTimeout) || time.Since(started) > 5*time.Second {
		t.Fatalf("invoke returned %v after %v", err, time.Since(started))
	}
}

const recordingFront = `#!/bin/sh
case "$1" in _session-keep) exit 0 ;; esac
{ printf 'argv=%s\n' "$*"; printf 'child=%s session=%s\n' "$FROSTLINE_MCP_CHILD" "$FROSTLINE_SESSION"; printf 'stdin='; cat; printf '\n'; } >> "$RECORD"
printf '%s\n' '{"ok": true}'
`

// TestServedExecuteRunsTheFrontAsAnMCPChild checks what an execute's child receives: the run argv, the script on
// stdin, the MCP child marker (origin mcp and run custody in the front) and the session id.
func TestServedExecuteRunsTheFrontAsAnMCPChild(t *testing.T) {
	dir := t.TempDir()
	self := filepath.Join(dir, "frostline")
	err := os.WriteFile(self, []byte(recordingFront), 0o700) // #nosec G306 -- a test executable
	if err != nil {
		t.Fatal(err)
	}
	record := filepath.Join(dir, "record.txt")
	t.Setenv("RECORD", record)
	t.Setenv(session.Env, "")
	t.Setenv("FROSTLINE_MCP_CHILD", "")
	requests := `{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"execute","arguments":{"script":"return 2"}}}` + "\n"
	state := t.TempDir()
	app, stdout, stderr := mcpApp(t, state, self, requests)
	if code := app.run(t.Context(), []string{"--device", "sim-9", "mcp", "--name", "agent2"}); code != 0 {
		t.Fatalf("serve %d %s", code, stderr.String())
	}
	store, err := session.Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state}[key] })
	if err != nil {
		t.Fatal(err)
	}
	// the named device is the session's for the core's custody check (session.Store.Owners)
	if owners := store.Owners("sim-9"); len(owners) != 1 || owners[0] != "agent2" {
		t.Fatalf("owners of sim-9 = %v, want [agent2]", owners)
	}
	data, err := os.ReadFile(record) // #nosec G304 -- test file
	if err != nil {
		t.Fatal(err)
	}
	want := "argv=--json --device sim-9 run - --lang js --mcp-images\nchild=1 session=agent2\nstdin=return 2\n"
	if string(data) != want || !strings.Contains(stdout.String(), `"isError":false`) {
		t.Fatalf("child saw %q; response %s", data, stdout.String())
	}
}

// An MCP agent session's execute always names a device: its own a-ID when the connection names none (frostline mcp --session),
// never no device, so the core's rule for the session started without --device (custody.go soloRefusal) never meets an agent's
// normal path. A connection that names solo (frostline mcp --device solo) makes that session the agent session's own.
func TestAnMCPSessionsExecuteAlwaysNamesItsDevice(t *testing.T) {
	dir := t.TempDir()
	self := filepath.Join(dir, "frostline")
	err := os.WriteFile(self, []byte(recordingFront), 0o700) // #nosec G306 -- a test executable
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv(session.Env, "")
	t.Setenv("FROSTLINE_MCP_CHILD", "")
	requests := `{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"execute","arguments":{"script":"return 2"}}}` + "\n"
	for _, connect := range []struct {
		id, device, owned string
		argv              []string
	}{
		{"agent3", "a-agent3", "", []string{"mcp", "--session", "agent3"}},
		{"agent4", "solo", "solo", []string{"--device", "solo", "mcp", "--session", "agent4"}},
	} {
		record := filepath.Join(t.TempDir(), "record.txt")
		t.Setenv("RECORD", record)
		state := t.TempDir()
		app, stdout, stderr := mcpApp(t, state, self, requests)
		if code := app.run(t.Context(), connect.argv); code != 0 {
			t.Fatalf("%v: serve %d %s", connect.argv, code, stderr.String())
		}
		data, err := os.ReadFile(record) // #nosec G304 -- test file
		if err != nil {
			t.Fatal(err)
		}
		if want := "argv=--json --device " + connect.device + " run - --lang js --mcp-images\n"; !strings.HasPrefix(string(data), want) ||
			!strings.Contains(stdout.String(), `"isError":false`) {
			t.Fatalf("%v: child saw %q, want %q; response %s", connect.argv, data, want, stdout.String())
		}
		if connect.owned == "" {
			continue
		}
		store, err := session.Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state}[key] })
		if err != nil {
			t.Fatal(err)
		}
		if role, _ := store.Holding(session.ID(connect.id), connect.owned); role != "session" {
			t.Fatalf("%v: the session does not hold %s: role %q", connect.argv, connect.owned, role)
		}
	}
}

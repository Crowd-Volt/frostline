package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
	"time"

	"frostline/api/mcp"
	"frostline/cli/codemode"
	"frostline/cli/frontdocs"
	"frostline/cli/session"
)

func mcpApp(t *testing.T, state, self string, stdin string) (*frontend, *bytes.Buffer, *bytes.Buffer) {
	t.Helper()
	var stdout, stderr bytes.Buffer
	env := map[string]string{"XDG_STATE_HOME": state, "USER": "alice"}
	app := &frontend{stdin: strings.NewReader(stdin), stdout: &stdout, stderr: &stderr,
		getenv:    func(key string) string { return env[key] },
		lookupEnv: func(key string) (string, bool) { value, ok := env[key]; return value, ok },
		isTeam:    func() bool { return false }, executable: self,
		legacy: func(string, []string) int { t.Error("legacy route"); return 125 }}
	return app, &stdout, &stderr
}

// TestListToolsReportMatchesPython compares the --list-tools report with frostline_mcp.list_tools_report() as
// recorded before the Python server was deleted: key order and constant fields byte for byte; the byte counts, the
// schema hash and the server version follow the catalog and the kit, so they are recomputed independently here.
func TestListToolsReportMatchesPython(t *testing.T) {
	recorded, err := os.ReadFile("testdata/list-tools-report.json")
	if err != nil {
		t.Fatal(err)
	}
	surface, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	got := mcp.ListToolsReport(surface, "4.37.99")
	var report struct {
		Tools        map[string]int `json:"tools"`
		Schema       string         `json:"schema_sha256"`
		Server       string         `json:"server"`
		Bytes        int            `json:"bytes"`
		Count        int            `json:"count"`
		Instructions int            `json:"instructions_bytes"`
	}
	if err := json.Unmarshal([]byte(got), &report); err != nil {
		t.Fatal(err)
	}
	digest := sha256.Sum256([]byte(surface.MCPToolsJSON(codemode.JSONStyle{Compact: true, ASCII: true, SortKeys: true})))
	total := 0
	for _, name := range surface.MCPToolNames() {
		size := len(surface.MCPToolJSON(name, codemode.JSONStyle{Compact: true}))
		if report.Tools[name] != size {
			t.Fatalf("tool %s size %d, want %d", name, report.Tools[name], size)
		}
		total += size
	}
	if report.Bytes != total || report.Schema != hex.EncodeToString(digest[:]) || report.Server != "4.37.99" ||
		report.Count != 2 || report.Instructions != len(mcp.Instructions) {
		t.Fatalf("report values %+v", report)
	}
	masked := regexp.MustCompile(`"tools":\{[^}]*\}`).ReplaceAllString(got, `"tools":"{SIZES}"`)
	masked = strings.NewReplacer(
		fmt.Sprintf(`"bytes":%d`, total), `"bytes":"{BYTES}"`,
		`"schema_sha256":"`+report.Schema+`"`, `"schema_sha256":"{SHA256}"`,
		`"server":"4.37.99"`, `"server":"{SERVER}"`,
	).Replace(masked)
	if want := strings.TrimSuffix(string(recorded), "\n"); masked != want {
		t.Fatalf("list-tools report\n go: %s\n py: %s", masked, want)
	}
}

func TestMCPHelpConnectAndInstall(t *testing.T) {
	app, stdout, _ := mcpApp(t, t.TempDir(), "/bin/true", "")
	if code := app.run(t.Context(), []string{"mcp", "--help"}); code != 0 || !strings.HasPrefix(stdout.String(), "usage: frostline mcp [--connect]") ||
		!strings.Contains(stdout.String(), "--device NAME") || !strings.Contains(stdout.String(), frontdocs.MCPHelp) {
		t.Fatalf("help %d %q", code, stdout.String())
	}
	app, stdout, _ = mcpApp(t, t.TempDir(), "/bin/true", "")
	if code := app.run(t.Context(), []string{"mcp", "--connect"}); code != 0 || stdout.String() != "frostline mcp install --device alice\n" {
		t.Fatalf("connect %d %q", code, stdout.String())
	}
	app, stdout, _ = mcpApp(t, t.TempDir(), "/bin/true", "")
	if code := app.run(t.Context(), []string{"mcp", "install"}); code != 2 || !strings.Contains(stdout.String(), `"run mcp install on your own machine (after frostline login): it writes that machine's agent configs"`) {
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
	store, err := session.Open(func(key string) string { return map[string]string{"XDG_STATE_HOME": state}[key] })
	if err != nil {
		t.Fatal(err)
	}
	record := store.Read("agent1")
	if record == nil || record.Kind != session.KindMCP || record.PID != os.Getpid() || record.LeftPID != os.Getpid() ||
		record.LeftAt == nil || record.GraceS == nil || *record.GraceS != 30 {
		t.Fatalf("session record %+v", record)
	}
	app, _, stderr = mcpApp(t, state, "/bin/true", "")
	if code := app.run(t.Context(), []string{"mcp", "--grace", "2"}); code != 2 || !strings.Contains(stderr.String(), "--grace takes 5 to 3600 seconds") {
		t.Fatalf("bad grace %d %q", code, stderr.String())
	}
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
	app, stdout, stderr := mcpApp(t, t.TempDir(), self, requests)
	if code := app.run(t.Context(), []string{"--device", "sim-9", "mcp", "--name", "agent2"}); code != 0 {
		t.Fatalf("serve %d %s", code, stderr.String())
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

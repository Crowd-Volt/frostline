package mcpinstall

import (
	"bytes"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"frostline/cli/frontdocs"
	"frostline/schema"
)

const front = "/home/u/.local/bin/frostline"

// laptop is a caller's machine: a home folder and the environment the command reads.
type laptop struct {
	env       map[string]string
	euid      func() int // nil: this process
	rootsHome func() (string, error)
	home      string
	device    string
}

func newLaptop(t *testing.T) *laptop {
	t.Helper()
	home := t.TempDir()
	return &laptop{home: home, env: map[string]string{"HOME": home}, device: "sam"}
}

func (l *laptop) run(t *testing.T, args ...string) (string, error) {
	t.Helper()
	var out bytes.Buffer
	m := Machine{Out: &out, Getenv: func(key string) string { return l.env[key] }, Executable: front, Context: "box1",
		ContextDir: filepath.Join(l.home, ".config", "frostline"), Device: l.device, euid: l.euid, rootsHome: l.rootsHome}
	if dir := l.env[configEnv]; dir != "" {
		m.ContextDir = dir
	}
	err := m.Install(args)
	return out.String(), err
}

func (l *laptop) ok(t *testing.T, args ...string) string {
	t.Helper()
	out, err := l.run(t, args...)
	if err != nil {
		t.Fatalf("%v: %v", args, err)
	}
	return out
}

func (l *laptop) put(t *testing.T, name, text string) string {
	t.Helper()
	path := filepath.Join(l.home, name)
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
	return path
}

func (l *laptop) get(t *testing.T, name string) string {
	t.Helper()
	data, err := os.ReadFile(filepath.Join(l.home, name)) //nolint:gosec // a path under the test's own folder
	if err != nil {
		t.Fatal(err)
	}
	return string(data)
}

func (l *laptop) missing(t *testing.T, names ...string) {
	t.Helper()
	for _, name := range names {
		if _, err := os.Lstat(filepath.Join(l.home, name)); !errors.Is(err, os.ErrNotExist) {
			t.Errorf("%s was written", name)
		}
	}
}

type jsonServer struct {
	Env     map[string]string `json:"env"`
	Type    string            `json:"type"`
	Command string            `json:"command"`
	Args    []string          `json:"args"`
	Timeout int               `json:"timeout"`
}

func server(t *testing.T, text string) jsonServer {
	t.Helper()
	var config struct {
		Servers map[string]jsonServer `json:"mcpServers"`
	}
	if err := json.Unmarshal([]byte(text), &config); err != nil {
		t.Fatalf("%v: %s", err, text)
	}
	return config.Servers["frostline"]
}

var wantArgs = []string{"--context", "box1", "mcp", "--device", "sam"}

func isOurs(s jsonServer) bool {
	return s.Type == "stdio" && s.Command == front && slices.Equal(s.Args, wantArgs) && len(s.Env) == 0
}

func TestClaudeCodeFormat(t *testing.T) {
	l := newLaptop(t)
	out := l.ok(t, "--client", "claude", "--diff")
	if got := l.get(t, ".claude.json"); !isOurs(server(t, got)) {
		t.Fatalf("entry: %s", got)
	}
	if got := l.get(t, ".claude/skills/frostline/SKILL.md"); got != schema.AgentSkillText() {
		t.Fatalf("skill: %.100q", got)
	}
	info, err := os.Stat(filepath.Join(l.home, ".claude.json"))
	if err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("a new config must be private: %v %v", info.Mode(), err)
	}
	for _, want := range []string{"Claude Code: added frostline (~/.claude.json)\n--- " + filepath.Join(l.home, ".claude.json") + "\n", "@@ mcpServers.frostline @@\n+{\n", "\n+  \"command\": \"" + front + "\",\n", "\n+}\n", "Claude Code skill: added (~/.claude/skills/frostline/SKILL.md)\n"} {
		if !strings.Contains(out, want) {
			t.Errorf("output lacks %q:\n%s", want, out)
		}
	}
}

// Claude Code keeps its whole state in .claude.json: every byte outside the one entry stays.
func TestClaudeCodeKeepsTheRestOfItsFileAndItsKeysStayOutOfTheDiff(t *testing.T) {
	l := newLaptop(t)
	before := `{
  "numStartups": 12345678901234567890,
  "oauthAccount": {"emailAddress": "someone@example.com"},
  "mcpServers": {
    "other": {"command": "x", "env": {"API_KEY": "sk-other-secret"}}
  },
  "projects": {"/w": {"mcpServers": {"frostline": {"command": "a-project-entry"}}}},
  "html": "<a&b>"
}
`
	path := l.put(t, ".claude.json", before)
	if err := os.Chmod(path, 0o640); err != nil { //nolint:gosec // the test checks the mode is kept
		t.Fatal(err)
	}
	out := l.ok(t, "--client", "claude", "--diff")
	after := l.get(t, ".claude.json")
	head, tail, found := strings.Cut(before, "\"sk-other-secret\"}}\n")
	if !found || !strings.HasPrefix(after, head+`"sk-other-secret"}},`) || !strings.HasSuffix(after, "\n"+tail) {
		t.Fatalf("bytes outside the entry changed:\n%s", after)
	}
	if !isOurs(server(t, after)) {
		t.Fatalf("entry: %s", after)
	}
	if strings.Contains(out, "sk-other-secret") || strings.Contains(out, "someone@example.com") {
		t.Fatalf("the diff printed another server's keys:\n%s", out)
	}
	if info, err := os.Stat(path); err != nil || info.Mode().Perm() != 0o640 {
		t.Fatalf("mode: %v %v", info.Mode(), err)
	}
	again := l.ok(t, "--client", "claude", "--diff")
	if got := l.get(t, ".claude.json"); got != after || !strings.Contains(again, "Claude Code: unchanged (~/.claude.json)") || strings.Contains(again, "@@") || !strings.Contains(again, "nothing to change") {
		t.Fatalf("the second run must change nothing:\n%s\n%s", again, got)
	}
}

func TestClaudeCodeEntryWrittenByClaudeItselfIsLeftAlone(t *testing.T) {
	l := newLaptop(t)
	// what `claude mcp add --scope user` writes (2.1.332)
	before := "{\n  \"mcpServers\": {\n    \"frostline\": {\n      \"type\": \"stdio\",\n      \"command\": \"" + front +
		"\",\n      \"args\": [\"--context\", \"box1\", \"mcp\", \"--device\", \"sam\"],\n      \"env\": {}\n    }\n  }\n}"
	l.put(t, ".claude.json", before)
	l.ok(t, "--client", "claude")
	if got := l.get(t, ".claude.json"); got != before {
		t.Fatalf("rewritten:\n%s", got)
	}
}

func TestAnOldEntryIsReplacedKeepingSettingsAndHidingItsKeys(t *testing.T) {
	l := newLaptop(t)
	l.put(t, ".cursor/mcp.json", `{"mcpServers": {"frostline": {"url": "https://x/?token=tok-123", "headers": {"Authorization": "Bearer hdr-456"}, "env": {"K": "env-789"}, "timeout": 5}}}`)
	out := l.ok(t, "--client", "cursor", "--diff")
	got := server(t, l.get(t, ".cursor/mcp.json"))
	if got.Command != front || got.Timeout != 5 || len(got.Env) != 0 || strings.Contains(l.get(t, ".cursor/mcp.json"), "url") {
		t.Fatalf("%+v %s", got, l.get(t, ".cursor/mcp.json"))
	}
	for _, secret := range []string{"tok-123", "hdr-456", "env-789"} {
		if strings.Contains(out, secret) {
			t.Errorf("the diff printed %q:\n%s", secret, out)
		}
	}
	if !strings.Contains(out, "Cursor: updated frostline (~/.cursor/mcp.json)\n") || !strings.Contains(out, "\n-") || !strings.Contains(out, hidden) {
		t.Errorf("no diff of the old entry:\n%s", out)
	}
}

func TestClaudeCodeFollowsItsConfigFolderSettings(t *testing.T) {
	l := newLaptop(t)
	moved := filepath.Join(l.home, "cfg")
	l.env["CLAUDE_CONFIG_DIR"] = moved
	l.ok(t, "--client", "claude")
	if !isOurs(server(t, l.get(t, "cfg/.claude.json"))) || l.get(t, "cfg/skills/frostline/SKILL.md") != schema.AgentSkillText() {
		t.Fatal("CLAUDE_CONFIG_DIR was not followed")
	}
	l.missing(t, ".claude.json", ".claude")

	old := newLaptop(t)
	old.put(t, ".claude/.config.json", "{}\n")
	old.ok(t, "--client", "claude")
	if !isOurs(server(t, old.get(t, ".claude/.config.json"))) {
		t.Fatal("claude reads .config.json when it exists")
	}
	old.missing(t, ".claude.json")
}

func TestCursorFormat(t *testing.T) {
	l := newLaptop(t)
	l.put(t, ".cursor/mcp.json", "{\n\t\"mcpServers\": {}\n}\n")
	l.ok(t, "--client", "cursor")
	want := "{\n\t\"mcpServers\": {\n\t\t\"frostline\": {\n\t\t\t\"type\": \"stdio\",\n\t\t\t\"command\": \"" + front +
		"\",\n\t\t\t\"args\": [\n\t\t\t\t\"--context\",\n\t\t\t\t\"box1\",\n\t\t\t\t\"mcp\",\n\t\t\t\t\"--device\",\n\t\t\t\t\"sam\"\n\t\t\t]\n\t\t}\n\t}\n}\n"
	if got := l.get(t, ".cursor/mcp.json"); got != want {
		t.Fatalf("got %q\nwant %q", got, want)
	}
	for _, start := range []string{"", "  \n", "{}", `{"other": 1}`} {
		fresh := newLaptop(t)
		fresh.put(t, ".cursor/mcp.json", start)
		fresh.ok(t, "--client", "cursor")
		if got := fresh.get(t, ".cursor/mcp.json"); !isOurs(server(t, got)) {
			t.Fatalf("from %q: %s", start, got)
		}
	}
}

func TestCodexFormat(t *testing.T) {
	l := newLaptop(t)
	l.ok(t, "--client", "codex")
	want := "[mcp_servers.frostline]\ncommand = \"" + front + "\"\nargs = [\"--context\", \"box1\", \"mcp\", \"--device\", \"sam\"]\ntool_timeout_sec = 660\n"
	if got := l.get(t, ".codex/config.toml"); got != want {
		t.Fatalf("got %q\nwant %q", got, want)
	}
	if out := l.ok(t, "--client", "codex"); !strings.Contains(out, "unchanged") || l.get(t, ".codex/config.toml") != want {
		t.Fatalf("second run: %s", out)
	}
}

func TestCodexReplacesOnlyItsTables(t *testing.T) {
	l := newLaptop(t)
	head := "# mine\nmodel = \"x\"\nnotes = \"\"\"\n[mcp_servers.frostline]\ncommand = \"inside a string\"\n\"\"\"\nlist = [\n  \"]\", # [\n  '''[a]''',\n]\n\n[mcp_servers.other]\ncommand = \"o\"\nenv = { KEY = \"other-secret\" }\n\n"
	old := "[mcp_servers.\"frostline\"]\ncommand = \"old\"\nargs = [\n  \"a\",\n]\nstartup_timeout_sec = 30 # slow link\nbearer_token_env_var = \"T\"\n\n"
	middle := "# about p\n[profiles.p]\nmodel = \"y\"\n\n"
	env := "[mcp_servers.frostline.env]\nTOKEN = \"old-secret\"\n"
	tools := "\n[mcp_servers.frostline.tools.execute]\napproval_mode = \"approve\"\n"
	l.put(t, ".codex/config.toml", head+old+middle+env+tools)
	out := l.ok(t, "--client", "codex", "--diff")
	got := l.get(t, ".codex/config.toml")
	entry := "[mcp_servers.frostline]\ncommand = \"" + front + "\"\nargs = [\"--context\", \"box1\", \"mcp\", \"--device\", \"sam\"]\nstartup_timeout_sec = 30 # slow link\ntool_timeout_sec = 660\n\n[mcp_servers.frostline.tools.execute]\napproval_mode = \"approve\"\n"
	if want := head + entry + "\n" + middle; !strings.HasPrefix(got, want) || strings.TrimSpace(strings.TrimPrefix(got, want)) != "" {
		t.Fatalf("got:\n%s\nwant:\n%s", got, want)
	}
	if strings.Contains(out, "old-secret") || strings.Contains(out, "other-secret") || !strings.Contains(out, `-TOKEN = "`+hidden+`"`) {
		t.Fatalf("diff:\n%s", out)
	}
	if again := l.ok(t, "--client", "codex"); !strings.Contains(again, "Codex: unchanged (~/.codex/config.toml)") || l.get(t, ".codex/config.toml") != got {
		t.Fatalf("second run: %s\n%s", again, l.get(t, ".codex/config.toml"))
	}
}

// A user's key written quoted or dotted is still that key: a second tool_timeout_sec would make Codex refuse the whole
// file, and a dotted per-tool setting is kept; a dotted key that only ends in a shown name stays hidden.
func TestCodexReadsKeysHoweverTheyAreWritten(t *testing.T) {
	l := newLaptop(t)
	l.put(t, ".codex/config.toml", "[mcp_servers.frostline]\n\"tool_timeout_sec\" = 30\ntools.execute.approval_mode = \"approve\"\nenv.command = \"dotted-secret\"\n")
	out := l.ok(t, "--client", "codex", "--diff")
	want := "[mcp_servers.frostline]\ncommand = \"" + front + "\"\nargs = [\"--context\", \"box1\", \"mcp\", \"--device\", \"sam\"]\n\"tool_timeout_sec\" = 30\ntools.execute.approval_mode = \"approve\"\n"
	if got := l.get(t, ".codex/config.toml"); got != want {
		t.Fatalf("got %q\nwant %q", got, want)
	}
	if strings.Contains(out, "dotted-secret") {
		t.Fatalf("diff:\n%s", out)
	}
}

func TestCodexAppendsAndKeepsTheUsersTimeoutAndLineEnds(t *testing.T) {
	l := newLaptop(t)
	l.put(t, ".codex/config.toml", "model = \"x\"\r\n\r\n[mcp_servers.frostline]\r\ncommand = \"old\"\r\ntool_timeout_sec = 900\r\n")
	l.ok(t, "--client", "codex")
	want := "model = \"x\"\r\n\r\n[mcp_servers.frostline]\r\ncommand = \"" + front + "\"\r\nargs = [\"--context\", \"box1\", \"mcp\", \"--device\", \"sam\"]\r\ntool_timeout_sec = 900\r\n"
	if got := l.get(t, ".codex/config.toml"); got != want {
		t.Fatalf("got %q\nwant %q", got, want)
	}
	plain := newLaptop(t)
	plain.put(t, ".codex/config.toml", "model = \"x\"") // no last newline
	plain.ok(t, "--client", "codex")
	if got := plain.get(t, ".codex/config.toml"); !strings.HasPrefix(got, "model = \"x\"\n\n[mcp_servers.frostline]\n") {
		t.Fatalf("%q", got)
	}
}

func TestCodexHomeAndContextsKeptElsewhere(t *testing.T) {
	l := newLaptop(t)
	l.env["CODEX_HOME"] = filepath.Join(l.home, "cx")
	l.env[configEnv] = `/srv/my "contexts"`
	l.ok(t, "--client", "codex")
	if got := l.get(t, "cx/config.toml"); !strings.Contains(got, `env = { FROSTLINE_CONFIG = "/srv/my \"contexts\"" }`) {
		t.Fatalf("%s", got)
	}
	l.ok(t, "--client", "cursor")
	if got := server(t, l.get(t, ".cursor/mcp.json")); got.Env[configEnv] != `/srv/my "contexts"` {
		t.Fatalf("%+v", got)
	}
}

// A file this command cannot change safely is left alone, and so is every other agent's: the answer carries the entry.
func TestAConfigThatCannotBeEditedStopsEveryWrite(t *testing.T) {
	for name, bad := range map[string][2]string{
		"jsonc":           {".cursor/mcp.json", "{\n // mine\n \"mcpServers\": {}\n}"},
		"json list":       {".cursor/mcp.json", "[]"},
		"servers a list":  {".cursor/mcp.json", `{"mcpServers": []}`},
		"twice":           {".cursor/mcp.json", `{"mcpServers": {"frostline": {}, "frostline": {}}}`},
		"dotted keys":     {".codex/config.toml", "mcp_servers.frostline.command = \"x\"\n"},
		"inline table":    {".codex/config.toml", "[mcp_servers]\nfrostline = { command = \"x\" }\n"},
		"inline servers":  {".codex/config.toml", "mcp_servers = { frostline = { command = \"x\" } }\n"},
		"two tables":      {".codex/config.toml", "[mcp_servers.frostline]\n[mcp_servers.frostline]\n"},
		"a list of them":  {".codex/config.toml", "[[mcp_servers.frostline]]\n"},
		"open string":     {".codex/config.toml", "a = \"\"\"\n"},
		"open bracket":    {".codex/config.toml", "a = [1,\n"},
		"not toml at all": {".codex/config.toml", "{}\n"},
	} {
		t.Run(name, func(t *testing.T) {
			l := newLaptop(t)
			l.put(t, ".claude.json", "{}\n")
			l.put(t, ".codex/.keep", "")
			l.put(t, bad[0], bad[1])
			_, err := l.run(t, "--client", "claude", "--client", "codex", "--client", "cursor")
			var refusal *frontdocs.Refusal
			if !errors.As(err, &refusal) || !strings.Contains(refusal.Message, "Nothing was written") || !strings.Contains(refusal.Message, front) {
				t.Fatalf("%v", err)
			}
			if l.get(t, bad[0]) != bad[1] || l.get(t, ".claude.json") != "{}\n" {
				t.Fatal("a file changed")
			}
			l.missing(t, ".claude/skills")
		})
	}
}

func TestLinksOutOfTheConfigFolderAreNotFollowed(t *testing.T) {
	outside := t.TempDir()
	target := filepath.Join(outside, "elsewhere")
	if err := os.WriteFile(target, []byte("{}\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	for name, link := range map[string]string{"absolute": target, "relative": ""} {
		t.Run(name, func(t *testing.T) {
			l := newLaptop(t)
			path := l.put(t, ".cursor/.keep", "")
			path = filepath.Join(filepath.Dir(path), "mcp.json")
			if link == "" {
				rel, err := filepath.Rel(filepath.Dir(path), target)
				if err != nil {
					t.Fatal(err)
				}
				link = rel
			}
			if err := os.Symlink(link, path); err != nil {
				t.Fatal(err)
			}
			_, err := l.run(t, "--client", "cursor")
			if err == nil || !strings.Contains(err.Error(), "link out of its config folder") {
				t.Fatalf("%v", err)
			}
			if data, err := os.ReadFile(target); err != nil || string(data) != "{}\n" { //nolint:gosec // the test's own file
				t.Fatalf("written through the link: %q %v", data, err)
			}
		})
	}
	// a folder on the way that leads outside
	l := newLaptop(t)
	l.put(t, ".codex/.keep", "")
	if err := os.Symlink(outside, filepath.Join(l.home, ".codex", "away")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join("away", "elsewhere"), filepath.Join(l.home, ".codex", "config.toml")); err != nil {
		t.Fatal(err)
	}
	if _, err := l.run(t, "--client", "codex"); err == nil {
		t.Fatal("followed a folder out")
	}
	if data, err := os.ReadFile(target); err != nil || string(data) != "{}\n" { //nolint:gosec // the test's own file
		t.Fatalf("written through the link: %q %v", data, err)
	}
}

func TestALinkInsideTheFolderIsFollowedAndStays(t *testing.T) {
	for _, absolute := range []bool{false, true} {
		l := newLaptop(t)
		kept := l.put(t, "dotfiles/claude.json", "{}\n")
		to := filepath.Join("dotfiles", "claude.json")
		if absolute {
			to = kept
		}
		link := filepath.Join(l.home, ".claude.json")
		if err := os.Symlink(to, link); err != nil {
			t.Fatal(err)
		}
		l.ok(t, "--client", "claude")
		if got, err := os.Readlink(link); err != nil || got != to {
			t.Fatalf("the link was replaced: %q %v", got, err)
		}
		if !isOurs(server(t, l.get(t, "dotfiles/claude.json"))) {
			t.Fatal("the linked file was not written")
		}
	}
}

// A dotfiles setup that links the skills folder elsewhere still gets the server; the report says how to put the skill there.
func TestASkillsFolderThatLeadsOutIsSkippedNotFollowed(t *testing.T) {
	l := newLaptop(t)
	outside := t.TempDir()
	l.put(t, ".claude/.keep", "")
	if err := os.Symlink(outside, filepath.Join(l.home, ".claude", "skills")); err != nil {
		t.Fatal(err)
	}
	out := l.ok(t, "--client", "claude")
	if !isOurs(server(t, l.get(t, ".claude.json"))) || !strings.Contains(out, "Claude Code skill: skipped (~/.claude/skills/frostline/SKILL.md)\n  ") || !strings.Contains(out, "frostline mcp skill --install --dir ") {
		t.Fatalf("%s", out)
	}
	if left, err := os.ReadDir(outside); err != nil || len(left) != 0 {
		t.Fatalf("written outside: %v %v", left, err)
	}
}

// The terminal report is one line per file; the entry's lines show only with --diff (the founder: "long ass copies").
func TestTheReportIsOneLinePerFile(t *testing.T) {
	l := newLaptop(t)
	l.put(t, ".codex/.keep", "")
	l.put(t, ".claude/.keep", "")
	l.put(t, ".cursor/mcp.json", `{"mcpServers": {"frostline": {"command": "old"}}}`)
	want := "Claude Code: added frostline (~/.claude.json)\n" +
		"Claude Code skill: added (~/.claude/skills/frostline/SKILL.md)\n" +
		"Codex: added frostline (~/.codex/config.toml)\n" +
		"Codex skill: added (~/.codex/skills/frostline/SKILL.md)\n" +
		"Cursor: updated frostline (~/.cursor/mcp.json)\n" +
		"Claude Code and Codex have Frostline's tools and skill; Cursor has the tools only.\n" +
		"  Hint:  restart the agents; they then have Frostline's tools\n"
	if out := l.ok(t); out != want {
		t.Fatalf("got:\n%s\nwant:\n%s", out, want)
	}
	want = "Claude Code: unchanged (~/.claude.json)\n" +
		"Claude Code skill: unchanged (~/.claude/skills/frostline/SKILL.md)\n" +
		"Codex: unchanged (~/.codex/config.toml)\n" +
		"Codex skill: unchanged (~/.codex/skills/frostline/SKILL.md)\n" +
		"Cursor: unchanged (~/.cursor/mcp.json)\n" +
		"Claude Code and Codex have Frostline's tools and skill; Cursor has the tools only.\n" +
		"  Hint:  nothing to change: the agents here already have this entry\n"
	if out := l.ok(t); out != want {
		t.Fatalf("got:\n%s\nwant:\n%s", out, want)
	}
}

// Every agent that reads skills gets the skill, wherever its config folder is, and the answer says who has it.
func TestEveryAgentThatReadsSkillsGetsTheSkill(t *testing.T) {
	l := newLaptop(t)
	l.env["CODEX_HOME"] = filepath.Join(l.home, "elsewhere")
	if out := l.ok(t, "--client", "claude", "--client", "codex"); !strings.Contains(out, "\nClaude Code and Codex have Frostline's tools and skill.\n") {
		t.Fatalf("%s", out)
	}
	for _, skill := range []string{".claude/skills/frostline/SKILL.md", "elsewhere/skills/frostline/SKILL.md"} {
		if l.get(t, skill) != schema.AgentSkillText() {
			t.Errorf("%s is not the skill", skill)
		}
	}
	other := newLaptop(t) // one that cannot be written does not stop the tools, and is not claimed
	outside := t.TempDir()
	if err := os.MkdirAll(filepath.Join(other.home, ".codex"), 0o755); err != nil { //nolint:gosec // as an agent makes it
		t.Fatal(err)
	}
	if err := os.Symlink(outside, filepath.Join(other.home, ".codex", "skills")); err != nil {
		t.Fatal(err)
	}
	if out := other.ok(t, "--client", "codex"); !strings.Contains(out, "\nCodex has the tools only.\n") || !strings.Contains(out, "Codex skill: skipped ") {
		t.Fatalf("%s", out)
	}
}

// A folder outside HOME keeps its full path, also one whose name only begins like HOME.
func TestTheReportKeepsAPathOutsideHome(t *testing.T) {
	l := newLaptop(t)
	outside := l.home + "-codex"
	t.Cleanup(func() { _ = os.RemoveAll(outside) })
	l.env["CODEX_HOME"] = outside
	if out := l.ok(t, "--client", "codex"); !strings.Contains(out, "Codex: added frostline ("+filepath.Join(outside, "config.toml")+")\n") {
		t.Fatalf("%s", out)
	}
}

func TestADryRunWritesNothingAndShowsTheDiffOnlyWithDiff(t *testing.T) {
	l := newLaptop(t)
	l.put(t, ".codex/config.toml", "model = \"x\"\n")
	l.put(t, ".cursor/.keep", "")
	l.put(t, ".claude/.keep", "")
	want := "Dry run: nothing is written.\n" +
		"Claude Code: frostline would be added (~/.claude.json)\n" +
		"Claude Code skill: would be added (~/.claude/skills/frostline/SKILL.md)\n" +
		"Codex: frostline would be added (~/.codex/config.toml)\n" +
		"Codex skill: would be added (~/.codex/skills/frostline/SKILL.md)\n" +
		"Cursor: frostline would be added (~/.cursor/mcp.json)\n" +
		"  Next:  frostline --context box1 mcp install --device sam\n" +
		"  Hint:  it writes these changes\n"
	if out := l.ok(t, "--dry-run"); out != want {
		t.Fatalf("got:\n%s\nwant:\n%s", out, want)
	}
	out := l.ok(t, "--dry-run", "--diff")
	for _, want := range []string{"Dry run: nothing is written.", "would be added", "+[mcp_servers.frostline]", "@@ mcp_servers.frostline @@", "@@ mcpServers.frostline @@", "it writes these changes"} {
		if !strings.Contains(out, want) {
			t.Errorf("output lacks %q:\n%s", want, out)
		}
	}
	if l.get(t, ".codex/config.toml") != "model = \"x\"\n" {
		t.Fatal("written")
	}
	l.missing(t, ".claude.json", ".claude/skills", ".codex/skills", ".cursor/mcp.json")
}

func TestADryRunWithNoAgentConfigShowsEveryAgent(t *testing.T) {
	l := newLaptop(t)
	out := l.ok(t, "--dry-run") // seal audit 12-04: it was a usage error, so a dry run could not show what install would do
	for _, want := range []string{"Dry run: nothing is written.", "Claude Code: ", "Codex: ", "Cursor: "} {
		if !strings.Contains(out, want) {
			t.Errorf("output lacks %q:\n%s", want, out)
		}
	}
	l.missing(t, ".claude.json", ".codex", ".cursor")
}

func TestWithNoClientNamedEveryAgentFoundHereIsSet(t *testing.T) {
	l := newLaptop(t)
	_, err := l.run(t)
	if err == nil || !strings.Contains(err.Error(), "found no Claude Code, Codex or Cursor config") {
		t.Fatalf("%v", err)
	}
	l.missing(t, ".claude.json", ".codex", ".cursor")
	l.put(t, ".codex/.keep", "")
	l.put(t, ".cursor/.keep", "")
	l.ok(t)
	if !strings.Contains(l.get(t, ".codex/config.toml"), "[mcp_servers.frostline]") || !isOurs(server(t, l.get(t, ".cursor/mcp.json"))) {
		t.Fatal("not written")
	}
	l.missing(t, ".claude.json", ".claude")
}

func TestUsage(t *testing.T) {
	l := newLaptop(t)
	for _, args := range [][]string{{"--client", "vim"}, {"--client"}, {"--force"}, {"claude"}} {
		var refusal *frontdocs.Refusal
		if _, err := l.run(t, args...); !errors.As(err, &refusal) || refusal.Next.Said("").Next != "frostline mcp install --help" {
			t.Errorf("%v: %v", args, err)
		}
	}
	l.device = "a b"
	if _, err := l.run(t, "--client", "claude"); err == nil {
		t.Error("a bad device name")
	}
	l.missing(t, ".claude.json")
	l.device = ""
	l.ok(t, "--client", "claude")
	if got := server(t, l.get(t, ".claude.json")); !slices.Equal(got.Args, []string{"--context", "box1", "mcp"}) {
		t.Fatalf("%v", got.Args)
	}
}

func TestAFileChangedUnderTheCommandIsNotOverwritten(t *testing.T) {
	folder := t.TempDir()
	to := file{folder: folder, name: "mcp.json"}
	if err := os.WriteFile(to.path(), []byte("first"), 0o600); err != nil {
		t.Fatal(err)
	}
	old, err := to.read()
	if err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(to.path(), []byte("another program's"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err = stageAndCommit(to, old, []byte("ours")); !errors.Is(err, errChanged) {
		t.Fatalf("%v", err)
	}
	left, err := os.ReadDir(folder)
	if data, readErr := os.ReadFile(to.path()); readErr != nil || string(data) != "another program's" || err != nil || len(left) != 1 {
		t.Fatalf("%q %v %v", data, left, err)
	}
}

func stageAndCommit(to file, old content, data []byte) error {
	s, err := to.stage(old, data)
	if err != nil {
		return err
	}
	defer s.discard()
	return s.commit()
}

// A folder the person names once here is written into the entry's own arguments, resolved, so the agent's tools read from
// it too and no tool call can name another. A folder that is no fit one (home, a parent of it, one on the deny-list, one that
// is not there) writes nothing.
func TestAFolderIsTheEntrysOwnArgument(t *testing.T) {
	l := newLaptop(t)
	derived := filepath.Join(l.home, "Library", "Developer", "Xcode", "DerivedData")
	if err := os.MkdirAll(filepath.Join(l.home, ".ssh", "builds"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(derived, 0o700); err != nil {
		t.Fatal(err)
	}
	for _, root := range []string{l.home, filepath.Dir(l.home), filepath.Join(l.home, ".ssh", "builds"), filepath.Join(l.home, "gone")} {
		var refusal *frontdocs.Refusal
		if _, err := l.run(t, "--client", "claude", "--folder", root); !errors.As(err, &refusal) || !strings.Contains(refusal.Message, "--folder") {
			t.Errorf("%s: %v", root, err)
		}
	}
	l.missing(t, ".claude.json")
	l.ok(t, "--client", "claude", "--folder="+derived)
	want := append(slices.Clone(wantArgs), "--folder", derived)
	if got := server(t, l.get(t, ".claude.json")); !slices.Equal(got.Args, want) {
		t.Fatalf("args %v, want %v", got.Args, want)
	}
}

// The folders are the entry's own words (`mcp install --folder` writes them), each kept in order, in either spelling; nothing
// else in the session can add one, and one that is none now (DerivedData wiped) stops no server.
func TestTheMCPEntryNamesItsFolders(t *testing.T) {
	o, problem := ParseServe([]string{"--folder", "/b/one", "--keep", "--folder=/b/two"})
	if problem != "" || !slices.Equal(o.Folders, []string{"/b/one", "/b/two"}) || !o.Keep {
		t.Fatalf("%+v %q", o, problem)
	}
	for _, words := range [][]string{{"--folders", "/b"}, {"--build-root", "/b"}} {
		if _, problem := ParseServe(words); problem == "" {
			t.Fatalf("%v passed", words)
		}
	}
	if folders := (&Serve{Folders: []string{"relative/build", "/gone"}}).Open(func(string) string { return t.TempDir() }); folders == nil {
		t.Fatal("no folders")
	}
}

// A folder named through a link is written as the folder it leads to, so changing the link later moves no folder.
func TestAFolderIsWrittenResolved(t *testing.T) {
	l := newLaptop(t)
	derived := filepath.Join(l.home, "Library", "DerivedData")
	if err := os.MkdirAll(derived, 0o700); err != nil {
		t.Fatal(err)
	}
	link := filepath.Join(t.TempDir(), "dd")
	if err := os.Symlink(derived, link); err != nil {
		t.Fatal(err)
	}
	l.ok(t, "--client", "claude", "--folder", link)
	want := append(slices.Clone(wantArgs), "--folder", derived)
	if got := server(t, l.get(t, ".claude.json")); !slices.Equal(got.Args, want) {
		t.Fatalf("args %v, want %v", got.Args, want)
	}
}

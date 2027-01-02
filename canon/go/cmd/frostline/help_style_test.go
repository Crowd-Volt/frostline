package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"

	"frostline/cli/argparse"
	"frostline/cli/compare"
	"frostline/cli/frontdocs"
	"frostline/cli/local"
	"frostline/cli/rn"
	"frostline/schema"
)

// TestHelpPagesKeepTheStyle: the front's own pages and every verb page from the catalog, at 80 columns, have no row that
// overruns its column, no argparse boilerplate, and colour only when asked. The top help through a context fits a screen.
func TestHelpPagesKeepTheStyle(t *testing.T) {
	pages := map[string]string{
		"mcp": frontdocs.MCPPage.Render(80, false), "compare": compare.HelpPage.Render(80, false),
		"rn": rn.UsagePage.Render(80, false), "login": frontdocs.LoginPage.Render(80, false), "context": frontdocs.ContextPage.Render(80, false),
	}
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	for name, verb := range catalog.Verbs {
		if verb.Grammar() != nil && !strings.HasPrefix(name, "_") && !strings.HasSuffix(name, "--headless") && !strings.HasPrefix(name, "mcp") {
			pages[name] = argparse.Help(verb.Grammar(), 80, false, false)
		}
	}
	boilerplate := regexp.MustCompile(`(?m)^(usage|options|positional arguments):|show this help message`)
	for name, page := range pages {
		if boilerplate.MatchString(page) {
			t.Errorf("%s: argparse boilerplate:\n%s", name, page)
		}
		if !strings.Contains(page, "\nUsage\n  frostline ") && !strings.HasPrefix(page, "Usage\n") {
			t.Errorf("%s: no Usage section:\n%s", name, page)
		}
		section := ""
		for _, line := range strings.Split(page, "\n") {
			if line != "" && line[0] != ' ' {
				section = line
				continue
			}
			if section != "Examples" && section != "Usage" && section != "See also" && len([]rune(line)) > 78 {
				t.Errorf("%s: %s: %d columns: %q", name, section, len([]rune(line)), line)
			}
		}
		if strings.Contains(page, "\033[") {
			t.Errorf("%s: colour without a terminal", name)
		}
	}
	for name, verb := range catalog.Verbs { // the narrowest terminal: text goes under its label, nothing runs off
		g := verb.Grammar()
		if _, ok := pages[name]; !ok || g == nil {
			continue
		}
		section := ""
		for _, line := range strings.Split(argparse.Help(g, 40, false, false), "\n") {
			if line != "" && line[0] != ' ' {
				section = line
				continue
			}
			remark := section == "Examples" && strings.HasPrefix(line, "  # ") // a command is never wrapped: it stays copyable
			if (remark || section != "Examples" && section != "Usage" && section != "See also") && len([]rune(line)) > 40 && strings.Contains(strings.TrimSpace(line), " ") {
				t.Errorf("%s at 40 columns: %s: %q", name, section, line)
			}
		}
	}
	if !strings.Contains(frontdocs.MCPPage.Render(80, true), "\033[1mUsage\033[0m") {
		t.Error("no bold headings on a terminal")
	}
	// Through a context the page adds this machine's own group (8 rows) and two lines saying where commands run: 50 at most.
	catalog, err = schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	top := frontdocs.Laptop(&catalog, "one", "https://box.example:8447", "box.example", false, argparse.Options{Columns: 80})
	if lines := strings.Count(top, "\n"); lines > 50 || !strings.HasPrefix(top, "frostline  ") || strings.Contains(top, "help time") {
		t.Errorf("top help through a context, %d lines:\n%s", lines, top)
	}
}

// TestTheFrontRendersTheBoxHelp: `--help`, `help`, `help --all`, `help VERB` and `VERB --help` of a verb the CLI behind the front
// runs are answered by the front in the one style; a guide topic and the JSON form of a catalog page (and of help mcp) go to
// that CLI, while the front's own pages (login, context, compare, rn) have no JSON form and stay pages.
func TestTheFrontRendersTheBoxHelp(t *testing.T) {
	cases := []struct {
		line, want string
		legacy     bool
		piped      bool
	}{
		{"--help", "Start here\n  up ", false, false},
		{"--help", "Start here\n  up ", false, true},
		{"help --all", "\n  relaunch ", false, true},
		{"help up", "Usage\n  frostline up [flags] [TARGET]", false, true},
		{"--help-all", "\n  relaunch ", false, false},
		{"help --help-all", "\n  relaunch ", false, false},
		{"help login", "Usage\n  frostline login", false, false},
		{"help context", "Usage\n  frostline context", false, false},
		{"help version", "Usage\n  frostline version", false, false},
		{"help", "Device: d1 (another: --device NAME)", false, false},
		{"help --help", "frostline  run iOS simulator apps on Linux", false, false},
		{"help --all", "\n  relaunch ", false, false},
		{"help up", "Usage\n  frostline up [flags] [TARGET]", false, false},
		{"help device list", "Usage\n  frostline device list", false, false},
		{"setup --help", "Usage\n  frostline setup [flags]", false, false},
		{"help rn up", "React Native Metro for a device", false, false},
		{"help login foo", "Log in to a box", false, false},
		{"help rn --json", "React Native Metro for a device", false, false},
		{"help compare --json", "Compare two builds of your app", false, false},
		{"help login --json", "Log in to a box", false, false},
		{"help context --json", "The boxes this machine uses", false, false},
		{"compare --help --json", "Compare two builds of your app", false, false},
		{"help record", "", true, false},
		{"help mcp --json", "The MCP server for agents", false, false},
		{"--help --json", "", true, false},
		{"help up --json", "", true, false},
		{"", "", true, false},
	}
	for _, c := range cases {
		t.Run(c.line, func(t *testing.T) {
			var stdout, stderr bytes.Buffer
			legacy := false
			env := map[string]string{"FROSTLINE_OUTPUT": "human", "FROSTLINE_DEVICE": "d1", "COLUMNS": "80"}
			if c.piped { // stdout is no terminal: calls answer JSON, help stays text unless --json is on the line
				delete(env, "FROSTLINE_OUTPUT")
			}
			app := frontend{stdout: &stdout, stderr: &stderr, getenv: func(key string) string { return env[key] },
				lookupEnv: func(key string) (string, bool) { value, ok := env[key]; return value, ok }, uid: func() int { return 1000 },
				exec:   func(string, []string, []string) int { t.Error("exec route"); return 125 },
				legacy: func(string, []string) int { legacy = true; return 0 },
				client: local.Client{Socket: filepath.Join(t.TempDir(), "absent.sock")}}
			status := app.run(t.Context(), strings.Fields(c.line))
			if legacy != c.legacy || status != 0 || !strings.Contains(stdout.String(), c.want) {
				t.Fatalf("legacy %v status %d: %s%s", legacy, status, stdout.String(), stderr.String())
			}
		})
	}
}

// TestLookPerceptionWireIsGoneAndExpectPixelStays: the dead `look --perception-wire` is refused as an unknown flag (exit 2,
// the usual usage error naming it), while `expect --pixel` stays: it parses, repeats, and its help page shows it with text.
func TestLookPerceptionWireIsGoneAndExpectPixelStays(t *testing.T) {
	var stdout, stderr bytes.Buffer
	env := map[string]string{"FROSTLINE_OUTPUT": "json"}
	app := frontend{stdout: &stdout, stderr: &stderr, getenv: func(key string) string { return env[key] },
		lookupEnv: func(key string) (string, bool) { value, ok := env[key]; return value, ok }, uid: func() int { return 1000 },
		exec:   func(string, []string, []string) int { t.Error("exec route"); return 125 },
		legacy: func(string, []string) int { t.Error("legacy route"); return 125 },
		client: local.Client{Socket: filepath.Join(t.TempDir(), "absent.sock")}}
	var reply struct{ Error, Message string }
	status := app.run(t.Context(), []string{"look", "--perception-wire"})
	if status != 2 || json.Unmarshal(stdout.Bytes(), &reply) != nil || reply.Error != "usage" ||
		!strings.Contains(reply.Message, "unrecognized arguments: --perception-wire") {
		t.Fatalf("look --perception-wire: status %d: %s%s", status, stdout.String(), stderr.String())
	}
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	parsed, err := argparse.Parse(&catalog, []string{"expect", "--pixel", "200,300=ff3b30", "--pixel", "0,400,402,200=ff3b30~40@2"},
		argparse.Options{JSON: true})
	var pixels []string
	if err != nil || json.Unmarshal(parsed.Args["pixel"], &pixels) != nil || len(pixels) != 2 {
		t.Fatalf("expect --pixel: %v %s", err, parsed.Args["pixel"])
	}
	grammar := catalog.Parser("expect")
	if grammar == nil {
		t.Fatal("no expect in the catalog")
	}
	if page := argparse.Help(grammar, 80, false, false); !strings.Contains(page, "--pixel COND       a colour check") {
		t.Fatalf("expect's page lost --pixel:\n%s", page)
	}
}

// TestHelpThatCannotBeWrittenFails: a help page that cannot be written is a failure (exit 1 and a message), not a silent 0.
func TestHelpThatCannotBeWrittenFails(t *testing.T) {
	for _, line := range []string{"help", "help up", "mcp --help", "setup --help"} {
		var stderr bytes.Buffer
		env := map[string]string{"FROSTLINE_OUTPUT": "human", "COLUMNS": "80"}
		app := frontend{stdout: failingWriter{}, stderr: &stderr, getenv: func(key string) string { return env[key] },
			lookupEnv: func(key string) (string, bool) { value, ok := env[key]; return value, ok }, uid: func() int { return 1000 },
			exec:   func(string, []string, []string) int { t.Error("exec route"); return 125 },
			legacy: func(string, []string) int { t.Error("legacy route"); return 125 },
			client: local.Client{Socket: filepath.Join(t.TempDir(), "absent.sock")}}
		if status := app.run(t.Context(), strings.Fields(line)); status == 0 || stderr.Len() == 0 {
			t.Errorf("%s: status %d, stderr %q", line, status, stderr.String())
		}
	}
}

type failingWriter struct{}

func (failingWriter) Write([]byte) (int, error) { return 0, errors.New("no space left on device") }

// TestEveryVerbPageIsComplete: every flag and argument a page shows has its text, no value is named by a dest
// (EXPECT_TIMEOUT), and the box's top page fits a screen with short lines.
func TestEveryVerbPageIsComplete(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	for name, verb := range catalog.Verbs {
		if verb.Grammar() == nil || strings.HasPrefix(name, "_") || strings.HasPrefix(name, "mcp") { // mcp: frontdocs.MCPPage
			continue
		}
		page := argparse.Help(verb.Grammar(), 200, false, false)
		for _, a := range verb.Grammar().Arguments {
			if a.Action == "help" || isSubparsers(a.Action) || (a.Help != nil && *a.Help == "==SUPPRESS==") {
				continue
			}
			short := schema.HelpIndex().Flags[name+" "+a.Name]
			if len(a.Flags) > 0 {
				short = schema.HelpIndex().Flags[name+" "+a.Flags[len(a.Flags)-1]]
			}
			if (a.Help == nil || strings.TrimSpace(*a.Help) == "") && short == "" {
				t.Errorf("%s: %v (%s) has no help text", name, a.Flags, a.Name)
			}
		}
		if dest := regexp.MustCompile(`(?m)^  -\S+ [A-Z]+_[A-Z_]+\b`).FindString(page); dest != "" {
			t.Errorf("%s: a value named by its dest: %q", name, dest)
		}
	}
	all := argparse.All(nil, []argparse.Row{{Label: "limits", Text: "session limits"}}, nil, 80, false)
	for _, verb := range []string{"state", "record", "relaunch", "device", "wait", "down", "status", "mcp", "setup", "limits"} {
		if !regexp.MustCompile(`(?m)^  `+verb+`\s+\S`).MatchString(all) || strings.Contains(all, "prewarm") {
			t.Errorf("help --all lacks %s:\n%s", verb, all)
		}
	}
	top := argparse.Top(nil, 80, false, []string{"limits"}, []string{"Device: d (another: --device NAME). JSON when piped or with --json."}, false)
	// Progressive disclosure: the top page is a few examples and the newcomer's commands; help --all has the rest.
	if lines := strings.Count(top, "\n"); lines > 26 || !strings.Contains(top, "Examples\n") || !strings.Contains(top, "help --all") {
		t.Errorf("box top help is %d lines:\n%s", lines, top)
	}
	if start := schema.HelpIndex().Start.Verbs; len(start) < 5 || len(start) > 7 {
		t.Errorf("help_index.json start lists %d commands, want 5 to 7: %v", len(start), start)
	}
	for _, group := range append(schema.HelpIndex().Groups, schema.HelpIndex().Start) {
		for _, verb := range group.Verbs {
			if words := len(strings.Fields(schema.HelpIndex().Summaries[verb])); words == 0 || words > 6 {
				t.Errorf("top help %s: %d words", verb, words)
			}
		}
	}
}

// TestHelpAllListsEveryPublicCommand: help --all lists the commands help_index.json names, so every verb the root parser
// shows or a context carries (and setup, update, mcp, which have parsers of their own) needs its short line there.
func TestHelpAllListsEveryPublicCommand(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	all := argparse.All(nil, nil, nil, 200, false)
	names := append([]string{"setup", "update", "mcp"}, frontdocs.ContextVerbs(&catalog)...)
	for _, a := range catalog.Root.Arguments {
		for _, choice := range a.ChoiceHelp {
			if choice.Help == nil || *choice.Help != "==SUPPRESS==" {
				names = append(names, choice.Name)
			}
		}
	}
	for name := range operations(t) { // a command whose page the front writes has no grammar in the catalog
		if frontdocs.Front(name) != nil {
			names = append(names, name)
		}
	}
	if len(names) < 30 {
		t.Fatalf("only %d public commands: %v", len(names), names)
	}
	for _, name := range names {
		if !regexp.MustCompile(`(?m)^  ` + regexp.QuoteMeta(name) + `\s+\S`).MatchString(all) {
			t.Errorf("help --all does not list %s: give it a line in help_index.json summaries", name)
		}
	}
}

// operations are the paths of verbs.json, the one list of every command.
func operations(t *testing.T) map[string]json.RawMessage {
	t.Helper()
	data, err := os.ReadFile("../../../stack/tools/verbs.json")
	if err != nil {
		t.Fatal(err)
	}
	var all struct{ Operations map[string]json.RawMessage }
	if err = json.Unmarshal(data, &all); err != nil || len(all.Operations) < 30 {
		t.Fatalf("verbs.json: %d operations, %v", len(all.Operations), err)
	}
	return all.Operations
}

func isSubparsers(action string) bool { return action == "subparsers" || action == "parsers" }

// TestFlagsAfterDashesAreTheCommands: what follows -- is never the front's --json or --help-all.
func TestFlagsAfterDashesAreTheCommands(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	opts := argparse.Options{Columns: 80}
	if frontdocs.JSONAsked([]string{"run", "--", "--json"}) || frontdocs.Help(&catalog, []string{"update", "--", "--help-all"}, "", false, opts, nil) != "" ||
		frontdocs.Help(&catalog, []string{"update", "--help-all"}, "", false, opts, nil) == "" {
		t.Error("a flag after -- was taken by the front")
	}
}

// TestBoxUpdateAndTeamHelpAreText: on a box `update --help` is the catalog's page (not the updater's argparse page), and help
// stays text when piped unless --json is on the line.
func TestBoxUpdateAndTeamHelpAreText(t *testing.T) {
	updater := filepath.Join(t.TempDir(), "frostline_update.py")
	if err := os.WriteFile(updater, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	for _, c := range []struct{ line, want string }{
		{"update --help", "Usage\n  frostline update [flags]"},
		{"help team", "frostline"},
		{"help team --json", `"ok"`},
	} {
		var stdout, stderr bytes.Buffer
		app := frontend{stdout: &stdout, stderr: &stderr, getenv: func(string) string { return "" }, updater: updater,
			lookupEnv: func(string) (string, bool) { return "", false }, uid: func() int { return 1000 },
			exec:   func(string, []string, []string) int { t.Error("exec route"); return 125 },
			legacy: func(string, []string) int { t.Error("legacy route"); return 125 },
			client: local.Client{Socket: filepath.Join(t.TempDir(), "absent.sock")}}
		status := app.run(t.Context(), strings.Fields(c.line))
		if status != 0 || !strings.Contains(stdout.String(), c.want) || (!strings.HasSuffix(c.line, "--json") && strings.HasPrefix(stdout.String(), "{")) {
			t.Errorf("%s: status %d: %s%s", c.line, status, stdout.String(), stderr.String())
		}
	}
}

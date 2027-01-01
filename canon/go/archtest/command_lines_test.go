package archtest

import (
	"encoding/json"
	"go/ast"
	"go/parser"
	"go/token"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"
)

// frontFiles are the Go files that start the front (or the Python CLI) with words of their own. Every list of strings in one that
// is a command line must name a command of the catalog. A renamed verb left in one answers `removed` or `no verb` at run time and
// nothing else sees it: `rn push` ran `frostline push`, which is no verb, and its tests stubbed the front.
var frontFiles = []string{
	"adapters/pyruntime/runner.go", "adapters/pyruntime/steps.go", "adapters/pyruntime/warm.go", "api/mcp/tools.go",
	"cli/agentdevice/group.go", "cli/compare/run.go", "cli/each/each.go", "cli/selfcall/selfcall.go", "cli/suite/run.go", "cli/machine/machine.go", "cli/remote/update.go", "cli/remote/ssh.go", "cli/rn/cli.go", "cli/rn/command.go", "cli/rn/expo.go", "cli/rn/forward.go", "cli/rn/forward_refusal.go",
	"cli/rn/push.go", "cli/rn/session.go", "cli/serve/forwardbroker.go", "cli/serve/forwardpipe.go", "cli/serve/mcpbroker.go", "cli/serve/mcppipe.go",
	"cmd/frostline/compare.go", "cmd/frostline/forward_context.go", "cmd/frostline/mcp.go", "cmd/frostline/rn.go", "session/keeper.go",
	"codemode/takes/analyze.go", "cli/coderun/invoke.go", "cli/coderun/project.go", "codemode/run/broker_group_linux.go", "cli/lforward/processes.go", "cli/reviewflow/phone_linux.go",
}

// hostPrograms are the other files that start a process, each with what it starts: never a Frostline command line.
var hostPrograms = map[string]string{
	"adapters/hostfacts/ocr_linux.go":        "the OCR engine",
	"adapters/hostfacts/recording_linux.go":  "the kit's media probe",
	"adapters/hostfacts/stophost.go":         "systemctl --user thaw of the paused background build's unit",
	"adapters/pyruntime/tools.go":            "a kit tool by its path",
	"adapters/sqlite/boot_darwin.go":         "sysctl",
	"cli/agentdevice/run.go":                 "the caller's own agent-device client, as typed after --",
	"cli/lforward/owner_darwin.go":           "lsof",
	"cli/local/call.go":                      "systemctl",
	"cli/local/ended.go":                     "systemctl",
	"cli/view/units_linux.go":                "systemctl and systemd-run: the account's own user manager, for the view's unit",
	"cli/rn/proxy_peer.go":                   "systemctl",
	"cli/reviewflow/front_linux.go":          "systemd-run and systemctl --user: the unit of a review's own job, which is this front again (`_review FOLDER`)",
	"adapters/hostfacts/fork_linux.go":       "systemctl (show FreezerState)",
	"adapters/conditions/host_linux.go":      "systemd-run: the unit of a device's conditions keeper",
	"adapters/conditions/keeper_linux.go":    "systemctl --user (is-active; set-property of a device unit's CPUQuota)",
	"adapters/hostfacts/pause_linux.go":      "systemctl (freeze, thaw: device pause and device resume; show ActiveState of a unit that refuses either)",
	"cli/rn/expo_metro.go":                   "the Expo project's own Metro (node)",
	"cli/rn/push_build.go":                   "the project's exporter (npx), its Hermes compiler (perhaps under qemu-x86_64) and node",
	"cli/suite/coverage.go":                  "llvm-profdata and llvm-cov of the caller's PATH, on the results and the products",
	"cli/rn/push_native.go":                  "git ls-files of the caller's own project",
	"cli/team/owner_units.go":                "systemctl",
	"codemode/run/worker_linux.go":           "systemd-run, prlimit, setpriv and env -i, then the kit's verified Code Mode worker",
	"codemode/typecheck/compiler_linux.go":   "systemd-run, then the front's private jail, which becomes the kit's TypeScript compiler",
	"adapters/hostfacts/launchunit_linux.go": "systemctl --user show, stop and reset-failed of a launch unit",
}

// frontOnly are command words the front serves that are no row of the catalog's operations, each with why.
var frontOnly = map[string]string{
	"rn":              "the front's own module (RULING-rn-extension-1123); its actions are code_mode's caller tool",
	"version":         "the front's own",
	"_forward-daemon": "the front's own detached child",
	"_dispatch":       "the front's own pass-through",
	"_review":         "the front's own: the process of a review's job",
}

// notCommands are lists in those files that read like a command line and are none: file and the first two words.
var notCommands = map[string]string{
	"cli/rn/session.go state seconds": "keys of an answer",
}

// clientFlags are flags a command takes that the catalog's grammar does not hold, each with the file that reads it.
var clientFlags = map[string]string{
	"run --mcp-images": "cli/coderun/coderun_linux.go", // the Go parser of `run`'s words: an MCP execute asks for the images
}

type operation struct {
	Inherits string `json:"inherits"`
	Impl     string `json:"impl"`
	Args     []struct {
		Action  string   `json:"action"`
		Flags   []string `json:"flags"`
		Choices []any    `json:"choices"`
	} `json:"args"`
}

type commandCatalog struct {
	Operations map[string]operation
	Removed    map[string]json.RawMessage
	RootExtra  []string
}

func readCommands(t *testing.T) commandCatalog {
	t.Helper()
	var verbs struct {
		Operations map[string]operation `json:"operations"`
		Extra      []string             `json:"root_extra_verbs"`
	}
	var removed struct {
		Verbs map[string]json.RawMessage `json:"verbs"`
	}
	for name, into := range map[string]any{"verbs.json": &verbs, "removed_verbs.json": &removed} {
		raw, err := os.ReadFile(filepath.Join("..", "..", "stack", "tools", name)) //nolint:gosec // the repository's own catalog
		if err != nil {
			t.Skipf("an installed kit carries no catalog beside the Go source: %v", err)
		}
		if err := json.Unmarshal(raw, into); err != nil {
			t.Fatal(err)
		}
	}
	return commandCatalog{Operations: verbs.Operations, Removed: removed.Verbs, RootExtra: verbs.Extra}
}

// unknown is why these words (a "" is a value known only at run time) are no command of the catalog, or "".
func (c *commandCatalog) unknown(words []string) string {
	for len(words) > 0 {
		switch words[0] {
		case "", "--json", "--run-owner-only", "--solo":
			words = words[1:]
		case "--context", "--device", "--session":
			words = words[min(2, len(words)):]
		default:
			goto command
		}
	}
	return ""
command:
	first := words[0]
	if strings.HasPrefix(first, "-") {
		return ""
	}
	second := ""
	if len(words) > 1 && !strings.HasPrefix(words[1], "-") {
		second = words[1]
	}
	path := first
	if _, ok := c.Operations[first+" "+second]; ok && second != "" {
		path = first + " " + second
	}
	if _, gone := c.Removed[path]; gone {
		if _, live := c.Operations[path]; !live {
			return "`" + path + "` is removed"
		}
	}
	if frontOnly[first] != "" {
		return ""
	}
	parent := false
	for name := range c.Operations {
		parent = parent || strings.HasPrefix(name, first+" ")
	}
	op, known := c.Operations[path]
	if !known && !parent && !slices.Contains(c.RootExtra, first) {
		return "`" + first + "` is no command"
	}
	if path == first && parent && second != "" && !takes(op, second) {
		return "`" + first + " " + second + "` is no command"
	}
	if !known || op.Impl == "front" {
		return ""
	}
	flags := []string{"--context", "--device", "--session", "--json", "--run-owner-only", "--solo"}
	for own := range clientFlags {
		if flag, ok := strings.CutPrefix(own, path+" "); ok {
			flags = append(flags, flag)
		}
	}
	for _, from := range []operation{op, c.Operations[op.Inherits]} {
		for _, arg := range from.Args {
			flags = append(flags, arg.Flags...)
		}
	}
	for _, word := range words[1:] {
		if flag, _, _ := strings.Cut(word, "="); strings.HasPrefix(flag, "--") && flag != "--" && !slices.Contains(flags, flag) {
			return "`" + path + "` has no " + flag
		}
	}
	return ""
}

// takes says the operation reads word as a positional of its own (not as the name of an operation under it).
func takes(op operation, word string) bool {
	for _, arg := range op.Args {
		if len(arg.Flags) == 0 && arg.Action != "subparsers" && (len(arg.Choices) == 0 || slices.Contains(arg.Choices, any(word))) {
			return true
		}
	}
	return false
}

// commandLists are the string lists of a file that are, or may be, command lines. certain: handed to a call that runs the front, or
// kept in a variable or result named for a command line; the others count only when they start with a command's word.
func commandLists(file *ast.File) (lists map[ast.Node][]string, certain map[ast.Node]bool) {
	lists, certain = map[ast.Node][]string{}, map[ast.Node]bool{}
	words := func(elements []ast.Expr) []string {
		out := make([]string, len(elements))
		for i, element := range elements {
			if literal, ok := element.(*ast.BasicLit); ok && literal.Kind == token.STRING {
				out[i], _ = strconv.Unquote(literal.Value)
			}
		}
		return out
	}
	literal := func(expr ast.Expr) (*ast.CompositeLit, bool) {
		list, ok := expr.(*ast.CompositeLit)
		if !ok {
			return nil, false
		}
		kind, isList := list.Type.(*ast.ArrayType)
		return list, isList && kind.Len == nil && exprName(kind.Elt) == "string"
	}
	sure := func(expr ast.Expr) {
		if list, ok := literal(expr); ok {
			certain[list] = true
		}
	}
	named := func(expr ast.Expr) bool {
		name := strings.ToLower(exprName(expr))
		return strings.HasSuffix(name, "argv") || strings.HasSuffix(name, "args") || name == "front"
	}
	ast.Inspect(file, func(node ast.Node) bool {
		switch n := node.(type) {
		case *ast.CompositeLit:
			if list, ok := literal(n); ok {
				lists[list] = words(list.Elts)
			}
		case *ast.AssignStmt:
			for i := range min(len(n.Lhs), len(n.Rhs)) {
				if named(n.Lhs[i]) {
					sure(n.Rhs[i])
				}
			}
		case *ast.FuncDecl:
			if strings.HasPrefix(strings.ToLower(n.Name.Name), "argv") {
				ast.Inspect(n, func(inner ast.Node) bool {
					if ret, ok := inner.(*ast.ReturnStmt); ok && len(ret.Results) > 0 {
						sure(ret.Results[0])
					}
					return true
				})
			}
		case *ast.CallExpr:
			name := exprName(n.Fun)
			method := name[strings.LastIndex(name, ".")+1:]
			switch {
			case method == "JSON" || method == "run" || method == "Capture":
				for _, arg := range n.Args {
					sure(arg)
				}
			case method == "cli" || method == "Command" && strings.HasSuffix(strings.ToLower(name), "cli.command"):
				if len(n.Args) > 1 && n.Ellipsis == token.NoPos {
					lists[n], certain[n] = words(n.Args[1:]), true
				}
			case name == "append" && len(n.Args) > 1 && named(n.Args[0]) && n.Ellipsis == token.NoPos:
				if added := words(n.Args[1:]); added[0] != "" && !strings.HasPrefix(added[0], "-") {
					lists[n] = added
				}
			}
		}
		return true
	})
	return lists, certain
}

// startsAProcess says the file calls exec.Command or exec.CommandContext.
func startsAProcess(file *ast.File) bool {
	found := false
	ast.Inspect(file, func(node ast.Node) bool {
		if call, ok := node.(*ast.CallExpr); ok {
			name := exprName(call.Fun)
			found = found || name == "exec.Command" || name == "exec.CommandContext"
		}
		return true
	})
	return found
}

// Every command line the Go code sends the front or the Python CLI names a command of the catalog, with flags that command has.
func TestEveryCommandLineGoBuildsIsInTheCatalog(t *testing.T) {
	catalog := readCommands(t)
	files := token.NewFileSet()
	used, seen := map[string]bool{}, 0
	err := filepath.WalkDir("..", func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.IsDir() {
			if n := d.Name(); n == "vendor" || n == "testdata" || n == "test" || n == "tools" {
				return filepath.SkipDir
			}
			return nil
		}
		if !strings.HasSuffix(path, ".go") || strings.HasSuffix(path, "_test.go") {
			return nil
		}
		file, parseErr := parser.ParseFile(files, path, nil, 0)
		if parseErr != nil {
			return parseErr
		}
		name := filepath.ToSlash(strings.TrimPrefix(path, "../"))
		front := slices.Contains(frontFiles, name)
		if startsAProcess(file) {
			used[name] = true
			if !front && hostPrograms[name] == "" {
				t.Errorf("%s starts a process: add it to frontFiles (it runs a Frostline command) or to hostPrograms with what it runs", name)
			}
		}
		if !front {
			return nil
		}
		used[name] = true
		lists, certain := commandLists(file)
		for node, words := range lists {
			start := 0
			for start < len(words) && (words[start] == "" || words[start] == "--context" || words[start] == "--device") {
				start++
			}
			if start == len(words) {
				continue
			}
			first := words[start]
			_, isRemoved := catalog.Removed[first]
			isRoot := isRemoved
			for command := range catalog.Operations {
				isRoot = isRoot || command == first || strings.HasPrefix(command, first+" ")
			}
			if !certain[node] && !isRoot {
				continue
			}
			seen++
			if why := catalog.unknown(words); why != "" {
				key := name + " " + strings.Join(words[:min(2, len(words))], " ")
				used[key] = true
				if notCommands[key] == "" {
					t.Errorf("%s: %s: %q", files.Position(node.Pos()), why, words)
				}
			}
		}
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	for own, reader := range clientFlags {
		_, flag, _ := strings.Cut(own, " ")
		where, quoted := filepath.Join("..", "..", "stack", "tools", reader), "'"+flag+"'" // a Python reader, or a Go one of this module
		if strings.HasSuffix(reader, ".go") {
			where, quoted = filepath.Join("..", reader), `"`+flag+`"`
		}
		text, readErr := os.ReadFile(where) //nolint:gosec // the repository's own source
		if readErr != nil || !strings.Contains(string(text), quoted) {
			t.Errorf("clientFlags: %s does not read %s", reader, flag)
		}
	}
	for _, name := range frontFiles {
		if !used[name] {
			t.Errorf("frontFiles names %s, which is not there", name)
		}
	}
	for name := range hostPrograms {
		if !used[name] {
			t.Errorf("hostPrograms names %s, which starts no process", name)
		}
	}
	for key := range notCommands {
		if !used[key] {
			t.Errorf("notCommands excuses %q, which nothing needs", key)
		}
	}
	if seen < 25 {
		t.Errorf("the scan read only %d command lines", seen)
	}
	for _, gone := range [][]string{{"push", ""}, {"state", "frob"}, {"rotate", "portrait"}, {"tap", "--hold"}} {
		if catalog.unknown(gone) == "" {
			t.Errorf("the check takes %q", gone)
		}
	}
}

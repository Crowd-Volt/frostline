package archtest

import (
	"go/ast"
	"go/parser"
	"go/token"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"testing"
)

// hintFlag is a flag as a string names it: --word, not inside another word, and not a prefix such as "--expect-".
var hintFlag = regexp.MustCompile(`(?:^|[^\w-])(--[a-z](?:[a-z0-9-]*[a-z0-9])?)`)

// coreOwnFlags are flags the core's code names that no caller types, each with why.
var coreOwnFlags = map[string]string{
	"--said-dir": "the core's own argument to the test step (lifecycle/test.go, spawn.go): where the step writes what it said",
	"--user":     "journalctl's flag, not frostline's: a private error's hint names journalctl --user -u frostline-core (service/failure.go)",
	"--connect":  "frostline mcp --connect: the front reads it before the catalog's mcp grammar (cmd/frostline/mcp.go), so no op lists it",
}

// Every flag a string of the core's code names (a refusal, a next step, a list of the flags a handler accepts) is a flag of the
// catalog, and so is every flag of the Python CLI's next step by error kind (NEXT_BY_KIND). A string may name the caller's own
// verb's flag without the verb ("..., or --allow-occluded"), or be built in pieces, so every string counts, and a flag counts when
// any operation takes it. #1952 removed tap's --allow-occluded and wait's --include-typed, but tap's status-bar refusal, wait's
// typed-echo refusal and the Python "occluded" step still told users to pass them, and four accept lists kept flags no grammar has.
func TestEveryFlagTheCoreNamesIsInTheCatalog(t *testing.T) {
	t.Parallel()
	catalog := readCommands(t)
	known := []string{"--context", "--device", "--session", "--json", "--run-owner-only", "--solo", "--help"}
	for _, op := range catalog.Operations {
		for _, arg := range op.Args {
			known = append(known, arg.Flags...)
		}
	}
	check := func(where, text string) {
		for _, m := range hintFlag.FindAllStringSubmatch(text, -1) {
			if !slices.Contains(known, m[1]) && coreOwnFlags[m[1]] == "" {
				t.Errorf("%s: %q names %s, which no verb of the catalog takes", where, text, m[1])
			}
		}
	}
	files := token.NewFileSet()
	err := filepath.WalkDir(filepath.Join("..", "service"), func(path string, d fs.DirEntry, err error) error {
		if err != nil || d.IsDir() || !strings.HasSuffix(path, ".go") || strings.HasSuffix(path, "_test.go") {
			return err
		}
		file, err := parser.ParseFile(files, path, nil, parser.SkipObjectResolution)
		if err != nil {
			return err //nolint:wrapcheck // the test's own walk
		}
		ast.Inspect(file, func(node ast.Node) bool {
			if lit, ok := node.(*ast.BasicLit); ok && lit.Kind == token.STRING {
				if text, err := strconv.Unquote(lit.Value); err == nil {
					check(files.Position(lit.Pos()).String(), text)
				}
			}
			return true
		})
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	core, err := os.ReadFile(filepath.Join("..", "..", "stack", "tools", "frostline_core.py"))
	if err != nil {
		t.Skipf("an installed kit carries no Python CLI source beside the Go source: %v", err)
	}
	_, table, found := strings.Cut(string(core), "\nNEXT_BY_KIND = {\n")
	table, _, closed := strings.Cut(table, "\n}\n")
	if !found || !closed {
		t.Fatal("frostline_core.py has no NEXT_BY_KIND table")
	}
	check("frostline_core.py NEXT_BY_KIND", table)
}

package archtest

import (
	"go/ast"
	"go/parser"
	"go/token"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

// testSeams are package variables a test swaps to stand in for the machine. Production code reads them and never sets
// them: a seam assigned outside a test is a check switched off. The names are unexported, so only the package
// itself can reach them.
var testSeams = map[string][]string{ //nolint:gochecknoglobals // the rule's table
	"codemode/pinfile": {"hashed", "lstat", "sealedProgram", "settledFor"},
}

func TestOnlyTestsSetTheSeams(t *testing.T) {
	t.Parallel()
	for dir, names := range testSeams {
		entries, err := os.ReadDir(filepath.Join("..", dir))
		if err != nil {
			t.Fatal(err)
		}
		files := token.NewFileSet()
		checked := 0
		for _, entry := range entries {
			name := entry.Name()
			if entry.IsDir() || !strings.HasSuffix(name, ".go") || strings.HasSuffix(name, "_test.go") {
				continue
			}
			path := filepath.Join("..", dir, name)
			file, err := parser.ParseFile(files, path, nil, parser.SkipObjectResolution)
			if err != nil {
				t.Fatal(err)
			}
			checked++
			for _, found := range seamsSetIn(files, file, names) {
				t.Errorf("%s sets a test's seam; only a _test.go file may", found)
			}
		}
		if checked == 0 {
			t.Errorf("%s: no Go files; the seam rule checks nothing there", dir)
		}
	}
}

// seamsSetIn lists where file assigns one of names, takes its address, or steps it: every way to change a variable
// without naming it in a declaration.
func seamsSetIn(files *token.FileSet, file *ast.File, names []string) []string {
	var found []string
	seam := func(expr ast.Expr) bool {
		for {
			paren, ok := expr.(*ast.ParenExpr)
			if !ok {
				break
			}
			expr = paren.X
		}
		ident, ok := expr.(*ast.Ident)
		return ok && slices.Contains(names, ident.Name)
	}
	note := func(node ast.Node, name string) {
		found = append(found, files.Position(node.Pos()).String()+" ("+name+")")
	}
	ast.Inspect(file, func(n ast.Node) bool {
		switch n := n.(type) {
		case *ast.AssignStmt:
			for _, lhs := range n.Lhs {
				if seam(lhs) {
					note(lhs, "assigned")
				}
			}
		case *ast.IncDecStmt:
			if seam(n.X) {
				note(n, "stepped")
			}
		case *ast.UnaryExpr:
			if n.Op == token.AND && seam(n.X) {
				note(n, "address taken")
			}
		case *ast.RangeStmt:
			for _, key := range []ast.Expr{n.Key, n.Value} {
				if key != nil && seam(key) {
					note(key, "ranged into")
				}
			}
		}
		return true
	})
	return found
}

func TestTheSeamRuleSeesWhatItIsFor(t *testing.T) {
	t.Parallel()
	cases := []struct {
		name, source string
		want         int
	}{
		{"the declaration", `package p; var hashed = func(string) {}; func f() { hashed("x") }`, 0},
		{"a read", `package p; var settledFor = 1; func f() int { return settledFor * 2 }`, 0},
		{"an assignment", `package p; var hashed = func(string) {}; func f() { hashed = nil }`, 1},
		{"an assignment in parentheses", `package p; var lstat = 1; func f() { (lstat) = 2 }`, 1},
		{"one of two assigned", `package p; var settledFor, x = 1, 2; func f() { x, settledFor = 3, 4 }`, 1},
		{"a compound assignment", `package p; var settledFor = 1; func f() { settledFor += 1 }`, 1},
		{"a step", `package p; var settledFor = 1; func f() { settledFor-- }`, 1},
		{"a shadow", `package p; var sealedProgram = 1; func f() { sealedProgram := 2; _ = sealedProgram }`, 1},
		{"its address", `package p; var settledFor = 1; func f() *int { return &settledFor }`, 1},
		{"a range into it", `package p; var lstat = 1; func f(c []int) { for _, lstat = range c {} }`, 1},
		{"another name", `package p; var other = 1; func f() { other = 2 }`, 0},
	}
	names := testSeams["codemode/pinfile"]
	for _, c := range cases {
		files := token.NewFileSet()
		file, err := parser.ParseFile(files, "x.go", c.source, 0)
		if err != nil {
			t.Fatalf("%s: %v", c.name, err)
		}
		if got := seamsSetIn(files, file, names); len(got) != c.want {
			t.Errorf("%s: %d findings %v, want %d", c.name, len(got), got, c.want)
		}
	}
}

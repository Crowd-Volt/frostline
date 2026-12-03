package archtest

import (
	"go/ast"
	"go/parser"
	"go/token"
	"io/fs"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"testing"

	"frostline/schema"
)

// Words compared with a verb that are no catalog path, each with why it stays.
var notCatalogVerbs = map[string]string{
	"ui-tree": "report: rows recorded before the rename",
	"find":    "report: rows recorded before the rename",
	// the device broker's own operations, not commands
	"device-ping": "broker op", "device-tree": "broker op", "device-present-wait": "broker op",
}

// A renamed verb leaves comparisons behind that no compiler sees: the branch is dead and its behaviour is gone (REVIEW-1952
// F3: `rotate`, `screenshot`, `ui-tree`, `audio`). Every string compared with a verb name must be a catalog path or its first word.
func TestEveryComparedVerbNameIsInTheCatalog(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	known := map[string]bool{}
	for path := range catalog.Verbs {
		first, _, _ := strings.Cut(path, " ")
		known[path], known[first] = true, true
	}
	verbish := regexp.MustCompile(`(?i)(verb|verb\.name|\bcmd)$`)
	files := token.NewFileSet()
	check := func(at token.Pos, expr ast.Expr) {
		literal, ok := expr.(*ast.BasicLit)
		if !ok || literal.Kind != token.STRING {
			return
		}
		word, quoteErr := strconv.Unquote(literal.Value)
		if quoteErr != nil || word == "" || known[word] || notCatalogVerbs[word] != "" {
			return
		}
		t.Errorf("%s: %q is compared with a verb name and is no verb in the catalog", files.Position(at), word)
	}
	for _, root := range []string{"../service", "../cli/serve", "../cmd/frostline", "../cmd/frostline-core"} {
		err = filepath.WalkDir(root, func(path string, d fs.DirEntry, err error) error {
			if err != nil || d.IsDir() || !strings.HasSuffix(path, ".go") || strings.HasSuffix(path, "_test.go") {
				return err
			}
			file, parseErr := parser.ParseFile(files, path, nil, 0)
			if parseErr != nil {
				return parseErr
			}
			ast.Inspect(file, func(node ast.Node) bool {
				switch n := node.(type) {
				case *ast.BinaryExpr:
					if n.Op == token.EQL || n.Op == token.NEQ {
						if verbish.MatchString(exprName(n.X)) {
							check(n.Pos(), n.Y)
						}
						if verbish.MatchString(exprName(n.Y)) {
							check(n.Pos(), n.X)
						}
					}
				case *ast.SwitchStmt:
					if n.Tag == nil || !verbish.MatchString(exprName(n.Tag)) {
						return true
					}
					for _, clause := range n.Body.List {
						if c, ok := clause.(*ast.CaseClause); ok {
							for _, value := range c.List {
								check(value.Pos(), value)
							}
						}
					}
				}
				return true
			})
			return nil
		})
		if err != nil {
			t.Fatal(err)
		}
	}
}

// exprName is the dotted name of what is compared: `verb.Name`, `row.Verb` of `row.Verb()`, `w.Verb` of `string(w.Verb)`.
func exprName(expr ast.Expr) string {
	switch e := expr.(type) {
	case *ast.Ident:
		return e.Name
	case *ast.SelectorExpr:
		return exprName(e.X) + "." + e.Sel.Name
	case *ast.CallExpr:
		if conversion, ok := e.Fun.(*ast.Ident); ok && conversion.Name == "string" && len(e.Args) == 1 {
			return exprName(e.Args[0])
		}
		return exprName(e.Fun)
	}
	return ""
}

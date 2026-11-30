package archtest

import (
	"go/ast"
	"go/parser"
	"go/token"
	"io/fs"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
)

// The Python runtime has one door (ENGINE-DESIGN, ports.Runtime): adapters/pyruntime is the only package of adapters, ports,
// domain and service that names a Python tool or the interpreter in a string, and the only one that starts the CLI. What a
// service or another adapter needs of the runtime it asks through ports; it never builds a command line for it.
func TestOnlyThePyruntimeAdapterNamesPython(t *testing.T) {
	t.Parallel()
	root := os.DirFS("..")
	files := token.NewFileSet()
	err := fs.WalkDir(root, ".", func(path string, entry fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if entry.IsDir() {
			if path != "." && (strings.HasPrefix(entry.Name(), ".") || entry.Name() == "vendor" || entry.Name() == "testdata") {
				return fs.SkipDir
			}
			return nil
		}
		dir := filepath.ToSlash(filepath.Dir(path))
		inScope := within(dir, "adapters") || within(dir, "ports") || within(dir, "domain") || within(dir, "service")
		if !strings.HasSuffix(path, ".go") || strings.HasSuffix(path, "_test.go") || !inScope || within(dir, "adapters/pyruntime") {
			return nil
		}
		source, err := fs.ReadFile(root, path)
		if err != nil {
			return err
		}
		file, err := parser.ParseFile(files, path, source, parser.SkipObjectResolution)
		if err != nil {
			return err
		}
		ast.Inspect(file, func(n ast.Node) bool {
			lit, ok := n.(*ast.BasicLit)
			if !ok || lit.Kind != token.STRING {
				return true
			}
			text, err := strconv.Unquote(lit.Value)
			if err == nil && (strings.Contains(text, "python") && strings.Contains(text, "/") || strings.HasSuffix(text, ".py") && strings.Contains(text, "frostline_")) &&
				!strings.HasPrefix(text, "/proc/") {
				t.Errorf("%s: %q names the Python runtime; route it through adapters/pyruntime", files.Position(lit.Pos()), text)
			}
			return true
		})
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
}

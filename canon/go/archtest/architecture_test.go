// Package archtest verifies import and API rules, including in platform-specific files.
package archtest

import (
	"go/ast"
	"go/parser"
	"go/token"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
)

func TestArchitecture(t *testing.T) {
	root := os.DirFS("..")
	list := exec.CommandContext(t.Context(), "go", "list", "std")
	output, err := list.Output()
	if err != nil {
		t.Fatalf("list standard library: %v", err)
	}
	stdlib := make(map[string]bool)
	for _, name := range strings.Fields(string(output)) {
		stdlib[name] = true
	}

	files := token.NewFileSet()
	tally := newGuestPathTally()
	err = fs.WalkDir(root, ".", func(path string, entry fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if entry.IsDir() {
			if path != "." && (strings.HasPrefix(entry.Name(), ".") ||
				entry.Name() == "testdata" || entry.Name() == "vendor" || entry.Name() == "tools") {
				return fs.SkipDir
			}
			return nil
		}
		if !strings.HasSuffix(path, ".go") {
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
		dir := filepath.ToSlash(filepath.Dir(path))
		for _, spec := range file.Imports {
			importPath, err := strconv.Unquote(spec.Path.Value)
			if err != nil {
				return err
			}
			// The frame verb is tested over the real clock protocol on an in-memory control folder (media_frame_test.go): the one place a
			// service test may use an adapter.
			if dir == "service/verbs/observe" && path == "service/verbs/observe/media_frame_test.go" && importPath == "frostline/adapters/pyruntime" {
				continue
			}
			// The member's token store is tested on a real SQLite file (modes, write-ahead files, a second process): the other place a test
			// outside cmd may use an adapter.
			if dir == "cli/serve" && strings.HasSuffix(path, "_test.go") && importPath == "frostline/adapters/sqlite" {
				continue
			}
			if !allowedImport(dir, importPath, stdlib[importPath]) {
				t.Errorf("%s: %s cannot import %s", files.Position(spec.Pos()), dir, importPath)
			}
		}
		checkDeclarations(t, files, dir, path, file)
		checkGuestReads(t, files, path, file)
		checkGuestMints(t, files, path, file)
		checkDeviceFileReads(t, files, path, file)
		checkGuestPaths(t, files, path, file, tally)
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	tally.verify(t, files)
}

func within(path, prefix string) bool {
	return path == prefix || strings.HasPrefix(path, prefix+"/")
}

func allowedImport(dir, path string, stdlib bool) bool {
	switch {
	case within(path, "frostline/cmd"):
		return false
	case within(dir, "domain"):
		// The domain's subpackages (model, machine, settle, ...) may import each other and nothing else.
		return within(path, "frostline/domain") ||
			(stdlib && !within(path, "os") && !within(path, "net") && !within(path, "syscall"))
	case within(dir, "ports"):
		return stdlib || within(path, "frostline/domain") || path == "frostline/adapters/guest/validated" ||
			(within(dir, "ports/fake") && path == "frostline/ports")
	case dir == "adapters/guest/validated":
		return stdlib || within(path, "frostline/domain")
	case within(dir, "adapters"):
		return !within(path, "frostline/service") && !within(path, "frostline/api") &&
			(!handlesGuestInput(dir) || !filesystemImport(path))
	case within(path, "frostline/adapters"):
		return within(dir, "cmd")
	default:
		return true
	}
}

// Guest-facing adapters may consume only snapshots issued by adapters/guest.
// Other adapters still need host filesystem access, for example SQLite.
func handlesGuestInput(dir string) bool {
	return within(dir, "adapters/frames") ||
		within(dir, "adapters/ctrl") || within(dir, "adapters/hid")
}

func filesystemImport(path string) bool {
	return within(path, "os") || within(path, "syscall") || within(path, "io/fs") ||
		within(path, "path/filepath") || within(path, "golang.org/x/sys")
}

func TestPortsImportOnlyTheGuestEvidenceLeaf(t *testing.T) {
	if allowedImport("ports", "frostline/adapters/guest", false) ||
		!allowedImport("ports", "frostline/adapters/guest/validated", false) {
		t.Fatal("ports must import only the guest validated leaf")
	}
}

func TestGuestInputAdaptersHaveNoDirectFilesystemAccess(t *testing.T) {
	for _, dir := range []string{"adapters/frames", "adapters/ctrl", "adapters/hid"} {
		for _, path := range []string{"os", "syscall", "io/fs", "path/filepath", "golang.org/x/sys/unix"} {
			if allowedImport(dir, path, true) {
				t.Errorf("%s can access guest files through %s", dir, path)
			}
		}
		if !allowedImport(dir, "frostline/adapters/guest", false) {
			t.Errorf("%s cannot use the guest snapshot reader", dir)
		}
	}
}

func checkDeclarations(t *testing.T, files *token.FileSet, dir, path string, file *ast.File) {
	t.Helper()
	isTest := strings.HasSuffix(path, "_test.go")
	if within(dir, "cmd") && !isTest {
		ast.Inspect(file, func(node ast.Node) bool {
			if decl, ok := node.(*ast.FuncDecl); ok &&
				file.Name.Name == "main" && decl.Name.Name == "main" && decl.Recv == nil {
				return false
			}
			if ident, ok := node.(*ast.Ident); ok && ident.Name == "panic" {
				t.Errorf("%s: panic is reserved for main and tests", files.Position(ident.Pos()))
			}
			return true
		})
	}
	for _, declaration := range file.Decls {
		switch decl := declaration.(type) {
		case *ast.FuncDecl:
			if decl.Recv == nil && decl.Name.Name == "init" {
				t.Errorf("%s: use explicit initialization instead of init", files.Position(decl.Pos()))
			}
			if !isTest && decl.Name.IsExported() && !within(dir, "api/wire") {
				checkAPIType(t, files, decl.Type)
			}
		case *ast.GenDecl:
			if isTest || within(dir, "api/wire") {
				continue
			}
			for _, spec := range decl.Specs {
				switch spec := spec.(type) {
				case *ast.TypeSpec:
					if spec.Name.IsExported() {
						checkAPIType(t, files, spec.Type)
					}
				case *ast.ValueSpec:
					for _, name := range spec.Names {
						if name.IsExported() && spec.Type != nil {
							checkAPIType(t, files, spec.Type)
							break
						}
					}
				}
			}
		}
	}
}

func checkAPIType(t *testing.T, files *token.FileSet, expression ast.Expr) {
	t.Helper()
	ast.Inspect(expression, func(node ast.Node) bool {
		switch node := node.(type) {
		case *ast.Ident:
			if node.Name == "any" {
				t.Errorf("%s: exported APIs require concrete types outside api/wire", files.Position(node.Pos()))
			}
		case *ast.InterfaceType:
			if len(node.Methods.List) == 0 {
				t.Errorf("%s: exported APIs require concrete types outside api/wire", files.Position(node.Pos()))
			}
		}
		return true
	})
}

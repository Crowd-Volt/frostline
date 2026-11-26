//go:build linux

package main

import (
	"fmt"
	"go/ast"
	"go/parser"
	"go/token"
	"io/fs"
	"os"
	"strings"
	"testing"
)

func TestDeviceBrokerStaysDark(t *testing.T) {
	t.Parallel()
	const owner = "go/cmd/frostline-core/device_broker_linux.go"
	canon := os.DirFS("../../..")
	for _, dir := range []string{"go", "stack/kit/systemd"} {
		err := fs.WalkDir(canon, dir, func(path string, entry fs.DirEntry, err error) error {
			if err != nil {
				return err
			}
			if entry.IsDir() {
				if entry.Name() == "vendor" {
					return fs.SkipDir
				}
				return nil
			}
			if path != owner && (dir != "go" || strings.HasSuffix(path, ".go") && !strings.HasSuffix(path, "_test.go")) {
				return checkDarkBrokerWiring(canon, path)
			}
			return nil
		})
		if err != nil {
			t.Error(err)
		}
	}
	if err := checkDarkBrokerWiring(canon, "stack/kit/install.sh"); err != nil {
		t.Error(err)
	}

	contents, err := fs.ReadFile(canon, owner)
	if err != nil {
		t.Fatal(err)
	}
	positions := token.NewFileSet()
	file, err := parser.ParseFile(positions, owner, contents, 0)
	if err != nil {
		t.Fatal(err)
	}
	allowed := make(map[*ast.Ident]bool)
	constructors := 0
	for _, decl := range file.Decls {
		switch d := decl.(type) {
		case *ast.GenDecl:
			for _, spec := range d.Specs {
				if typ, ok := spec.(*ast.TypeSpec); ok {
					allowed[typ.Name] = true
				}
			}
		case *ast.FuncDecl:
			if d.Recv != nil {
				for _, recv := range d.Recv.List {
					if typ, ok := recv.Type.(*ast.Ident); ok {
						allowed[typ] = true
					}
				}
			}
			if d.Recv == nil && d.Name.Name == "ServeDeviceBroker" {
				allowed[d.Name] = true
				for node := range ast.Preorder(d.Body) {
					if lit, ok := node.(*ast.CompositeLit); ok {
						if typ, ok := lit.Type.(*ast.Ident); ok && typ.Name == "deviceBroker" {
							allowed[typ] = true
							constructors++
						}
					}
				}
			}
		}
	}
	if constructors != 1 {
		t.Fatalf("production must have one broker construction behind the UID guard, found %d", constructors)
	}
	for node := range ast.Preorder(file) {
		if id, ok := node.(*ast.Ident); ok && (id.Name == "deviceBroker" || id.Name == "ServeDeviceBroker") && !allowed[id] {
			t.Errorf("%s: unexpected broker construction or entry point reference", positions.Position(id.Pos()))
		}
	}
}

func checkDarkBrokerWiring(canon fs.FS, path string) error {
	contents, err := fs.ReadFile(canon, path)
	if err != nil {
		return err
	}
	for _, marker := range []string{
		"ServeDeviceBroker", "DeviceBrokerResolver", "deviceBroker", "device-broker", "device_broker",
		"device-ping", "device-tree", "device-present-wait",
	} {
		if strings.Contains(string(contents), marker) || strings.Contains(path, marker) {
			return fmt.Errorf("%s references the dark broker through %q", path, marker)
		}
	}
	return nil
}

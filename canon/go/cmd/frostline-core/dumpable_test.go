package main

import (
	"go/ast"
	"go/parser"
	"go/token"
	"testing"
)

func TestCoreMainWiresDumpabilityBeforeServe(t *testing.T) {
	t.Parallel()
	src, err := parser.ParseFile(token.NewFileSet(), "main.go", nil, 0)
	if src == nil || err != nil {
		t.Fatalf("parse core startup: %v", err)
	}
	guard, serve := token.NoPos, token.NoPos
	for _, decl := range src.Decls {
		fn, ok := decl.(*ast.FuncDecl)
		if !ok || fn.Name.Name != "main" {
			continue
		}
		for _, stmt := range fn.Body.List {
			node := ast.Node(stmt)
			if branch, ok := stmt.(*ast.IfStmt); ok {
				// Only an unconditional init runs before its condition.
				node = branch.Init
			}
			if node == nil {
				continue
			}
			ast.Inspect(node, func(node ast.Node) bool {
				call, ok := node.(*ast.CallExpr)
				if !ok {
					return true
				}
				if sel, isSel := call.Fun.(*ast.SelectorExpr); isSel && sel.Sel.Name == "ProtectProcess" {
					guard = call.Pos()
				}
				name, ok := call.Fun.(*ast.Ident)
				if ok && name.Name == "serve" {
					serve = call.Pos()
				}
				return true
			})
		}
	}
	if !guard.IsValid() || !serve.IsValid() || guard >= serve {
		t.Fatal("core main must disable dumpability before calling serve")
	}
}

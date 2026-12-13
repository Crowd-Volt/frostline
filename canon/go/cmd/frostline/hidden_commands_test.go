package main

import (
	"go/ast"
	"go/parser"
	"go/token"
	"path/filepath"
	"slices"
	"testing"
)

// earlyDispatchers are the calls frontend.run makes before it reads the caller's origin (ahead of `dispatchOnly`). Whoever runs
// the front reaches them: a forced-command key whose gate admits `frostline ARGS`, an MCP, serve, Code Mode or gated child. Each
// says who may call it and what it takes from the caller; the tests named hold it to that.
var earlyDispatchers = map[string]string{
	"session.Command":   "the session keeper and the daily expiry: only end what is already past its grace; their teardown children keep the caller's markers",
	"app.forwardDaemon": "the laptop end of a forward: refuses a restricted origin (TestForwardDaemonNeedsADirectShell)",
	"app.unitCommand":   "the member's unit commands: see the cli/serve rows",
	"brokercmd.Run":     "the Code Mode broker's helpers: see the codemode/brokercmd rows",
	"each.Front":        "fan-out over devices: each child is the front again, with the caller's markers",
}

// hiddenCommands are the names those dispatchers compare argv[0] with, by file, as their source spells them.
var hiddenCommands = map[string]string{
	"cmd/frostline/main.go forwardDaemonCommand":             "app.forwardDaemon's row",
	"session/commands.go KeeperCommand":                      "ends one session whose connection is gone, past its grace",
	"session/commands.go ExpireCommand":                      "the daily pass: ends what has expired",
	`cli/serve/unitcmd_linux.go "_team-enroll"`:              "sends the caller's own origin: the core refuses mint and revoke to a restricted one (TestTeamEnrollSendsTheCallersOrigin)",
	`cli/serve/unitcmd_linux.go "_mcp-broker"`:               "needs the socket systemd passes its own unit (LISTEN_PID)",
	`cli/serve/unitcmd_linux.go "_forward-broker"`:           "needs the socket systemd passes its own unit (LISTEN_PID)",
	`cli/serve/unitcmd_linux.go "_serve-identity"`:           "prints the serve key's public pin only",
	"codemode/brokercmd/brokercmd.go codemode.SearchCommand": "prints the kit's catalog for the device names given: no call to the core",
	"codemode/brokercmd/brokercmd.go TypecheckCommand":       "type-checks a script with the pinned compiler: no call to the core",
	"codemode/brokercmd/brokercmd.go JailCommand":            "runs only the check's own compiler and folders (TestJailRunsNoProgramItIsNamed)",
	"cli/each/front.go Command":                              "each.Front's row",
}

// A command the front answers before the caller's origin is known has a declared rule: a new one fails here until it has one.
func TestEveryCommandBeforeTheOriginHasARule(t *testing.T) {
	fset := token.NewFileSet()
	main, err := parser.ParseFile(fset, "main.go", nil, 0)
	if err != nil {
		t.Fatal(err)
	}
	early := earlyStatements(t, main)
	var calls []string
	for _, stmt := range early {
		if call := dispatchCall(stmt); call != "" {
			calls = append(calls, call)
		}
	}
	seen := map[string]bool{}
	for _, call := range calls {
		seen[call] = true
		if earlyDispatchers[call] == "" {
			t.Errorf("frontend.run calls %s before it reads the caller's origin, and it has no rule in earlyDispatchers", call)
		}
	}
	for call := range earlyDispatchers {
		if !seen[call] {
			t.Errorf("earlyDispatchers names %s, which frontend.run no longer calls first: remove its row", call)
		}
	}
	names := argvNames("cmd/frostline/main.go", early)
	for _, file := range []string{"session/commands.go", "cli/serve/unitcmd_linux.go", "codemode/brokercmd/brokercmd.go", "cli/each/front.go"} {
		parsed, err := parser.ParseFile(fset, filepath.Join("..", "..", file), nil, 0)
		if err != nil {
			t.Fatal(err)
		}
		names = append(names, argvNames(file, parsed.Decls)...)
	}
	for _, name := range names {
		if hiddenCommands[name] == "" {
			t.Errorf("%s is answered before the caller's origin is known and has no rule in hiddenCommands", name)
		}
	}
	for name := range hiddenCommands {
		if !slices.Contains(names, name) {
			t.Errorf("hiddenCommands names %s, which no early dispatcher compares any more: remove its row", name)
		}
	}
}

// earlyStatements are frontend.run's statements before `dispatchOnly :=`.
func earlyStatements(t *testing.T, file *ast.File) []ast.Stmt {
	t.Helper()
	for _, decl := range file.Decls {
		fn, ok := decl.(*ast.FuncDecl)
		if !ok || fn.Name.Name != "run" || fn.Recv == nil || fn.Body == nil {
			continue
		}
		for i, stmt := range fn.Body.List {
			if assign, ok := stmt.(*ast.AssignStmt); ok && len(assign.Lhs) == 1 {
				if id, ok := assign.Lhs[0].(*ast.Ident); ok && id.Name == "dispatchOnly" {
					return fn.Body.List[:i]
				}
			}
		}
	}
	t.Fatal("main.go: no frontend.run with a dispatchOnly line")
	return nil
}

// dispatchCall is the call an early statement hands argv to: `if code, handled := X(...); handled` or `if ... { return X(...) }`.
func dispatchCall(stmt ast.Stmt) string {
	ifStmt, ok := stmt.(*ast.IfStmt)
	if !ok {
		return ""
	}
	if assign, ok := ifStmt.Init.(*ast.AssignStmt); ok && len(assign.Rhs) == 1 {
		if call, ok := assign.Rhs[0].(*ast.CallExpr); ok {
			return exprText(call.Fun)
		}
	}
	for _, inner := range ifStmt.Body.List {
		if ret, ok := inner.(*ast.ReturnStmt); ok && len(ret.Results) == 1 {
			if call, ok := ret.Results[0].(*ast.CallExpr); ok {
				return exprText(call.Fun)
			}
		}
	}
	return "?"
}

// argvNames are what NODES compare argv[0] with, as "FILE NAME".
func argvNames[N ast.Node](file string, nodes []N) []string {
	var names []string
	for _, node := range nodes {
		ast.Inspect(node, func(n ast.Node) bool {
			binary, ok := n.(*ast.BinaryExpr)
			if !ok || binary.Op != token.EQL {
				return true
			}
			if index, ok := binary.X.(*ast.IndexExpr); ok && exprText(index.X) == "argv" {
				if lit, ok := index.Index.(*ast.BasicLit); ok && lit.Value == "0" {
					names = append(names, file+" "+exprText(binary.Y))
				}
			}
			return true
		})
	}
	return names
}

func exprText(e ast.Expr) string {
	switch v := e.(type) {
	case *ast.Ident:
		return v.Name
	case *ast.SelectorExpr:
		return exprText(v.X) + "." + v.Sel.Name
	case *ast.BasicLit:
		return v.Value
	}
	return "?"
}

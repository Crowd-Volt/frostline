package main

import (
	"go/ast"
	"go/parser"
	"go/token"
	"path/filepath"
	"slices"
	"testing"
)

// earlyRoutes are the calls frontend.run makes before it reads the caller's origin (`origin := callOrigin(...)`) that answer
// a command. Whoever runs the front reaches them: a forced-command key whose gate admits `frostline ARGS`, an MCP, serve, Code
// Mode or gated child. Each says who may call it and what it takes from the caller; the tests named hold it to that.
var earlyRoutes = map[string]string{
	"session.Command": "the session keeper and the daily expiry: the store is the one the caller's environment names (FROSTLINE_STATE, " +
		"FROSTLINE_SESSION_SCOPE), and they only end sessions already past their grace; their teardown children keep the caller's markers",
	"app.forwardDaemon":     "the laptop end of a forward: refuses a restricted origin (TestForwardDaemonNeedsADirectShell)",
	"app.unitCommand":       "the member's unit commands: see the cli/serve rows",
	"brokercmd.Run":         "the Code Mode broker's helpers: see the codemode/brokercmd rows",
	"each.Front":            "fan-out over devices: each child is the front again, with the caller's markers",
	"frontdocs.HelpRefusal": "`help` with an option it does not take: the catalog's usage error (refused.Print), nothing else",
	"refused.Print":         "frontdocs.HelpRefusal's row",
	"frontdocs.HelpTeam":    "`help team`: prints the fixed team guide",
	"app.routeContextInfo": "`version` and `help` through a context the caller names (--context, FROSTLINE_CONTEXT, the current one): help " +
		"prints this front's pages; version calls the box with the caller's own origin (callOrigin), so the box's rules apply; root " +
		"and a serve child naming no context open no store (resolveRemote). No origin rule of its own",
	"argparse.AnswerVersion": "`version`: its usage error or --help page from the catalog, and whether --licence was asked",
	"render.Version":         "`version`: prints this kit's release from its metadata files (local.InstalledKit); no call to the core",
	"app.routeContexts": "`login` and `context`: refuses root and every restricted origin but `context ls`, which prints the saved " +
		"contexts' names, URLs, public pins and default devices (contextsRestricted, contextVerb)",
	"app.routeUpdate": "`update`: refuses every restricted origin first, a box's own update too (update.go); then a box's own " +
		"`update` with no context steps aside to the kit's updater past the origin, and the laptop route refuses root",
	"team.StrangerHelp": "help for an account the team box does not list: argparse.Answer prints the catalog's --help page",
	"argparse.Answer":   "team.StrangerHelp's row",
	"frontdocs.Help":    "help pages from the catalog and the kit's shipped extension list (shippedRows), printed by app.printResult",
	"app.printResult":   "frontdocs.Help's row",
	"app.legacy": "a bare `frostline`, -h, --help or --help-all that frontdocs.Help left: runs the kit launcher (`up`, then " +
		"`enter`) and the Python front with the raw words and the caller's environment, so its markers go with it. No origin rule " +
		"in the Go front: a pre-existing gap, not tracked yet (the launcher's `up` runs for any caller)",
	"refusal.Command": "removed and renamed names and the older client's call: prints the refusal (renamed.Write, writeCommandError)",
	"renamed.Write":   "refusal.Command's row",
}

// earlyHelpers are the other calls there: they read the words, the environment or the kit, or print a refusal or a failure,
// and answer nothing by themselves.
var earlyHelpers = map[string]string{
	"callerio.SettleWorkingDirectory": "moves to / when the start directory cannot be searched",
	"len":                             "builtin",
	"argparse.TakeSolo":               "takes --solo from the words",
	"takeContext":                     "takes --context from the words",
	"callerio.TakeDevice":             "takes --device from the words",
	"callerTokens":                    "the words without the front's output flags",
	"frontdocs.JSONAsked":             "whether --json is on the line",
	"callerio.SoloServedByFront":      "names the front-served route --solo is refused for",
	"app.getenv":                      "reads the caller's environment",
	"strconv.Atoi":                    "COLUMNS",
	"strings.Cut":                     "the --dev-overlay refusal",
	"slices.Equal":                    "`help team`",
	"argparse.Terminal":               "terminal options",
	"namedDevice":                     "a name check",
	"deviceProblem":                   "a name check",
	"sessionDevice":                   "the device of the caller's FROSTLINE_SESSION record",
	"exposesAppURL":                   "the `up` URL refusal",
	"app.contextsAllowed":             "the uid check",
	"configuredKit":                   "the kit path from the executable",
	"schema.Commands":                 "the embedded catalog",
	"shippedRows":                     "the kit's extension list, for help",
	"local.InstalledKit":              "a conversion",
	"app.self":                        "the front's own path",
	"fmt.Fprintln":                    "prints a refusal",
	"writeCommandError":               "prints a refusal",
	"writeFailure":                    "prints a failure",
	"app.answered":                    "prints frontdocs.HelpTeam's result",
}

// earlyArgvTakers are the calls the early span may hand argv (or an element or tail of it) to.
var earlyArgvTakers = []string{
	"session.Command", "app.forwardDaemon", "app.unitCommand", "brokercmd.Run", "each.Front", "argparse.AnswerVersion", "app.legacy",
	"argparse.TakeSolo", "takeContext", "callerio.TakeDevice", "callerTokens", "frontdocs.JSONAsked",
}

// dispatchers are the functions the early routes hand argv to, by file, and the handlers each may hand argv or a part of it to.
var dispatchers = map[string]struct {
	fn     string
	takers []string
}{
	"cmd/frostline/mcpbroker_linux.go": {"unitCommand", []string{"serve.RunUnitCommand"}},
	"session/commands.go":              {"Command", []string{"runKeeper"}},
	"cli/serve/unitcmd_linux.go":       {"RunUnitCommand", []string{"RunEnroll"}},
	"codemode/brokercmd/brokercmd.go":  {"Run", []string{"answerSearch", "jailArguments", "typecheck.Jail"}},
	"cli/each/front.go":                {"Front", []string{"takeDevices"}},
}

// caseCalls are the calls a switch case condition may make in the early span and the dispatchers.
var caseCalls = []string{"len", "app.contextsAllowed", "app.getenv"}

// hiddenCommands are the names the early span and the dispatchers compare the words with, as "FILE NAME" for argv[0] and
// "FILE WORD NAME" for another word (argv[1], tokens[0], command, key), as their source spells them.
var hiddenCommands = map[string]string{
	"cmd/frostline/main.go forwardDaemonCommand":             "app.forwardDaemon's row",
	`cmd/frostline/main.go "_dispatch"`:                      "`_dispatch -- ARGS` skips the laptop routes and runs ARGS past the origin like any call; a bare `_dispatch` is refused",
	`cmd/frostline/main.go argv[1] "--"`:                     "`_dispatch`'s separator",
	`cmd/frostline/main.go command "mcp"`:                    "only keeps FROSTLINE_SESSION from choosing mcp's device: mcp is answered past the origin",
	`cmd/frostline/main.go command "version"`:                "render.Version's row",
	`cmd/frostline/main.go command "--version"`:              "render.Version's row",
	`cmd/frostline/main.go command ""`:                       "app.legacy's row",
	`cmd/frostline/main.go command "-h"`:                     "app.legacy's row",
	`cmd/frostline/main.go command "--help"`:                 "app.legacy's row",
	`cmd/frostline/main.go command "--help-all"`:             "app.legacy's row",
	`cmd/frostline/main.go command "up"`:                     "refuses an app URL with secrets in it; up itself runs past the origin",
	`cmd/frostline/main.go key "--dev-overlay"`:              "refused for every caller",
	"session/commands.go KeeperCommand":                      "ends one session whose connection is gone, past its grace",
	"session/commands.go ExpireCommand":                      "the daily pass: ends what has expired",
	`cli/serve/unitcmd_linux.go "_team-enroll"`:              "sends the caller's own origin: the core refuses mint and revoke to a restricted one (TestTeamEnrollSendsTheCallersOrigin)",
	`cli/serve/unitcmd_linux.go "_mcp-broker"`:               "needs the socket systemd passes its own unit (LISTEN_PID)",
	`cli/serve/unitcmd_linux.go "_forward-broker"`:           "needs the socket systemd passes its own unit (LISTEN_PID)",
	`cli/serve/unitcmd_linux.go "_serve-identity"`:           "creates the serve dirs and the TLS identity when they are missing (refused for root), then prints the public pin",
	"codemode/brokercmd/brokercmd.go codemode.SearchCommand": "prints the kit's catalog for the device names given: no call to the core",
	"codemode/brokercmd/brokercmd.go TypecheckCommand":       "type-checks a script with the pinned compiler: no call to the core",
	"codemode/brokercmd/brokercmd.go JailCommand":            "runs only the check's own compiler and folders (TestJailRunsNoProgramItIsNamed)",
	"cli/each/front.go Command":                              "each.Front's row",
	`cli/each/front.go tokens[0] "run"`:                      "each.Front's row: `run` on two or more devices",
}

// A command the front answers before the caller's origin is known has a declared rule: a new one fails here until it has one.
func TestEveryCommandBeforeTheOriginHasARule(t *testing.T) {
	g := &guard{t: t, fset: token.NewFileSet()}
	main := g.parse("cmd/frostline/main.go")
	early := earlyStatements(t, main)
	for _, stmt := range early {
		g.shape(stmt)
	}
	var calls []string
	for _, stmt := range early {
		calls = append(calls, g.calls(stmt)...)
	}
	for _, call := range calls {
		if earlyRoutes[call] == "" && earlyHelpers[call] == "" {
			t.Errorf("frontend.run calls %s before it reads the caller's origin, and it has no rule in earlyRoutes (or earlyHelpers)", call)
		}
	}
	for _, table := range []map[string]string{earlyRoutes, earlyHelpers} {
		for call := range table {
			if !slices.Contains(calls, call) {
				t.Errorf("%s has a row, but frontend.run no longer calls it before the origin: remove its row", call)
			}
		}
	}
	var names []string
	for _, stmt := range early {
		names = append(names, g.uses("cmd/frostline/main.go", stmt, []string{"argv", "raw"}, earlyArgvTakers)...)
	}
	for file, d := range dispatchers {
		fn := findFunc(g.parse(file), d.fn)
		if fn == nil {
			t.Errorf("%s: no func %s, the dispatcher it names", file, d.fn)
			continue
		}
		names = append(names, g.uses(file, fn.Body, []string{"argv"}, d.takers)...)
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
	for _, taker := range slices.Concat(earlyArgvTakers, caseCalls) {
		if !slices.Contains(g.seen, taker) {
			t.Errorf("%s is listed as taking argv or a case condition's call, and none does now: remove it", taker)
		}
	}
	for _, d := range dispatchers {
		for _, taker := range d.takers {
			if !slices.Contains(g.seen, taker) {
				t.Errorf("%s is listed as taking argv in %s, and nothing hands it argv now: remove it", taker, d.fn)
			}
		}
	}
}

type guard struct {
	t    *testing.T
	fset *token.FileSet
	seen []string // argv takers and case calls met
}

func (g *guard) parse(file string) *ast.File {
	g.t.Helper()
	path := filepath.Join("..", "..", file)
	if file == "cmd/frostline/main.go" {
		path = "main.go"
	}
	parsed, err := parser.ParseFile(g.fset, path, nil, 0)
	if err != nil {
		g.t.Fatal(err)
	}
	return parsed
}

func (g *guard) at(n ast.Node) string { return g.fset.Position(n.Pos()).String() }

// shape refuses a statement the early span may not hold: only assignments, declarations, if, return and a switch with no tag
// (whose cases' conditions and bodies the rest of the test reads). A switch on a word, a plain call, a loop, go, defer, select or
// a label can answer a command no table names.
func (g *guard) shape(stmt ast.Stmt) {
	switch s := stmt.(type) {
	case *ast.AssignStmt, *ast.ReturnStmt:
	case *ast.DeclStmt:
		if decl, ok := s.Decl.(*ast.GenDecl); !ok || decl.Tok != token.VAR && decl.Tok != token.CONST {
			g.t.Errorf("%s: frontend.run declares something other than a var or const before it reads the caller's origin", g.at(s))
		}
	case *ast.IfStmt:
		if s.Init != nil {
			if _, ok := s.Init.(*ast.AssignStmt); !ok {
				g.t.Errorf("%s: an if before the caller's origin starts with a %T, not an assignment", g.at(s), s.Init)
			}
		}
		g.shape(s.Body)
		if s.Else != nil {
			g.shape(s.Else)
		}
	case *ast.BlockStmt:
		for _, inner := range s.List {
			g.shape(inner)
		}
	case *ast.SwitchStmt:
		if s.Init != nil || s.Tag != nil {
			g.t.Errorf("%s: frontend.run switches on a value before it reads the caller's origin: give each case an if (and a rule)", g.at(s))
		}
		for _, clause := range s.Body.List {
			if c, ok := clause.(*ast.CaseClause); ok {
				for _, inner := range c.Body {
					g.shape(inner)
				}
			}
		}
	default:
		g.t.Errorf("%s: frontend.run has a %T before it reads the caller's origin: only assignments, declarations, if, return "+
			"and a switch with no tag are read there", g.at(s), s)
	}
}

// calls are the functions NODE calls, as their source spells them; a switch case condition may call only caseCalls.
func (g *guard) calls(node ast.Node) []string {
	var calls []string
	ast.Inspect(node, func(n ast.Node) bool {
		if call, ok := n.(*ast.CallExpr); ok {
			calls = append(calls, exprText(call.Fun))
		}
		if clause, ok := n.(*ast.CaseClause); ok {
			g.caseConditions(clause)
		}
		return true
	})
	return calls
}

func (g *guard) caseConditions(clause *ast.CaseClause) {
	for _, cond := range clause.List {
		ast.Inspect(cond, func(n ast.Node) bool {
			if call, ok := n.(*ast.CallExpr); ok {
				name := exprText(call.Fun)
				if !slices.Contains(caseCalls, name) {
					g.t.Errorf("%s: a switch case condition calls %s, which caseCalls does not list", g.at(call), name)
				}
				g.seen = append(g.seen, name)
			}
			return true
		})
	}
}

// uses reads every use of the IDENTS (argv and its aliases) under NODE and returns the names compared with a word, as
// hiddenCommands keys. A use is refused unless it is `argv[N] == NAME` or `!=`, `len(argv)` compared with a number, argv, an
// element or a tail handed whole to one of TAKERS, `argv = argv[N:]`, an alias (`raw := argv`) or argv rebound to a taker's result.
func (g *guard) uses(file string, node ast.Node, idents, takers []string) []string {
	var names []string
	var stack []ast.Node
	ast.Inspect(node, func(n ast.Node) bool {
		if n == nil {
			stack = stack[:len(stack)-1]
			return false
		}
		if clause, ok := n.(*ast.CaseClause); ok && file != "cmd/frostline/main.go" {
			g.caseConditions(clause) // the early span's are read with its calls
		}
		if binary, ok := n.(*ast.BinaryExpr); ok && (binary.Op == token.EQL || binary.Op == token.NEQ) {
			for _, pair := range [][2]ast.Expr{{binary.X, binary.Y}, {binary.Y, binary.X}} {
				if word := wordText(pair[0]); word == "argv[0]" {
					names = append(names, file+" "+exprText(pair[1]))
				} else if word != "" {
					names = append(names, file+" "+word+" "+exprText(pair[1]))
				}
			}
		}
		if id, ok := n.(*ast.Ident); ok && slices.Contains(idents, id.Name) {
			if why := g.argvUse(id, stack, idents, takers); why != "" {
				g.t.Errorf("%s: %s %s: argv may only be compared, measured or handed to a declared handler before the origin", g.at(id), id.Name, why)
			}
		}
		stack = append(stack, n)
		return true
	})
	return names
}

// argvUse says what is wrong with this use of argv, or "" for an allowed one.
func (g *guard) argvUse(id *ast.Ident, stack []ast.Node, idents, takers []string) string {
	parent := func(i int) ast.Node {
		if len(stack) < i {
			return nil
		}
		return stack[len(stack)-i]
	}
	handed := func(call ast.Node, arg ast.Expr) string {
		c, ok := call.(*ast.CallExpr)
		if !ok || !slices.Contains(c.Args, arg) {
			return "is used in a way no rule reads"
		}
		name := exprText(c.Fun)
		if !slices.Contains(takers, name) {
			return "is handed to " + name + ", which takes no argv by any rule"
		}
		g.seen = append(g.seen, name)
		return ""
	}
	switch p := parent(1).(type) {
	case *ast.IndexExpr:
		if lit, ok := p.Index.(*ast.BasicLit); !ok || lit.Kind != token.INT {
			return "is indexed by a value that is not a number"
		}
		if b, ok := parent(2).(*ast.BinaryExpr); ok && b.X == p && (b.Op == token.EQL || b.Op == token.NEQ) && exprText(b.Y) != "?" {
			return ""
		}
		return handed(parent(2), p)
	case *ast.SliceExpr:
		if lit, ok := p.Low.(*ast.BasicLit); !ok || lit.Kind != token.INT || p.High != nil || p.Slice3 {
			return "is sliced other than argv[N:]"
		}
		if a, ok := parent(2).(*ast.AssignStmt); ok && len(a.Lhs) == 1 && exprText(a.Lhs[0]) == id.Name {
			return ""
		}
		return handed(parent(2), p)
	case *ast.CallExpr:
		if exprText(p.Fun) == "len" {
			if b, ok := parent(2).(*ast.BinaryExpr); ok && b.X == p && b.Op != token.LAND && b.Op != token.LOR {
				if lit, ok := b.Y.(*ast.BasicLit); ok && lit.Kind == token.INT {
					return ""
				}
			}
			return "is measured other than len(argv) compared with a number"
		}
		return handed(p, id)
	case *ast.AssignStmt:
		if slices.Contains(p.Rhs, ast.Expr(id)) {
			for _, lhs := range p.Lhs {
				if !slices.Contains(idents, exprText(lhs)) {
					return "is copied to " + exprText(lhs) + ", which this test does not follow"
				}
			}
			return ""
		}
		if len(p.Rhs) == 1 {
			if call, ok := p.Rhs[0].(*ast.CallExpr); ok && slices.Contains(takers, exprText(call.Fun)) {
				return ""
			}
			if slice, ok := p.Rhs[0].(*ast.SliceExpr); ok && exprText(slice.X) == id.Name {
				return ""
			}
			if slices.Contains(idents, exprText(p.Rhs[0])) {
				return "" // the alias itself
			}
		}
		return "is assigned something other than a declared handler's result"
	}
	return "is used in a way no rule reads"
}

// wordText names a word compared with a name: argv[N] or tokens[N] for a number N, or the command word itself.
func wordText(e ast.Expr) string {
	if id, ok := e.(*ast.Ident); ok && (id.Name == "command" || id.Name == "key") {
		return id.Name
	}
	index, ok := e.(*ast.IndexExpr)
	if !ok {
		return ""
	}
	lit, ok := index.Index.(*ast.BasicLit)
	if name := exprText(index.X); !ok || lit.Kind != token.INT || name != "argv" && name != "tokens" {
		return ""
	}
	return exprText(index.X) + "[" + lit.Value + "]"
}

// earlyStatements are frontend.run's statements before `origin := callOrigin(...)`.
func earlyStatements(t *testing.T, file *ast.File) []ast.Stmt {
	t.Helper()
	if fn := findFunc(file, "run"); fn != nil && fn.Recv != nil {
		for i, stmt := range fn.Body.List {
			if assign, ok := stmt.(*ast.AssignStmt); ok && len(assign.Lhs) == 1 && len(assign.Rhs) == 1 && exprText(assign.Lhs[0]) == "origin" {
				if call, ok := assign.Rhs[0].(*ast.CallExpr); ok && exprText(call.Fun) == "callOrigin" {
					return fn.Body.List[:i]
				}
			}
		}
	}
	t.Fatal("main.go: no frontend.run with an `origin := callOrigin(...)` line")
	return nil
}

func findFunc(file *ast.File, name string) *ast.FuncDecl {
	for _, decl := range file.Decls {
		if fn, ok := decl.(*ast.FuncDecl); ok && fn.Name.Name == name && fn.Body != nil {
			return fn
		}
	}
	return nil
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

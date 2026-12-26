package main

import (
	"go/ast"
	"go/parser"
	"go/token"
	"path/filepath"
	"slices"
	"strings"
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
	"coderun.Hidden":        "the Code Mode helpers: see the cli/coderun and codemode/brokercmd rows",
	"each.Front":            "fan-out over devices: each child is the front again, with the caller's markers",
	"app.reviewJob":         "a review's job and a script's review calls: see the cli/reviewflow rows",
	"frontdocs.HelpRefusal": "`help` with an option it does not take, or with a word that means rn: the catalog's usage error (refused.Print), nothing else",
	"refused.Print":         "frontdocs.HelpRefusal's row",
	"frontdocs.HelpTeam":    "`help team`: prints the fixed team guide",
	"app.routeContextInfo": "`version` and `help` through a context the caller names (--context, FROSTLINE_CONTEXT, the current one): help " +
		"prints this front's pages; version calls the box with the caller's own origin (callOrigin), so the box's rules apply; root " +
		"and a serve child naming no context open no store (resolveRemote). No origin rule of its own",
	"argparse.AnswerVersion": "`version`: its usage error or --help page from the catalog, and whether --licence was asked",
	"render.Version":         "`version`: prints this kit's release from its metadata files (local.InstalledKit); no call to the core",
	"app.routeContexts": "`login`, `context`, `connect` and the box's `_connect`: refuses root and every restricted origin but `context ls`, " +
		"which prints the saved contexts' names, URLs, public pins and default devices (contextsRestricted, contextVerb)",
	"app.routeUpdate": "`update`: refuses every restricted origin first, a box's own update too (update.go); then a box's own " +
		"`update` with no context steps aside to the kit's updater past the origin, and the laptop route refuses root",
	"team.StrangerHelp": "help for an account the team box does not list: argparse.Answer prints the catalog's --help page",
	"argparse.Answer":   "team.StrangerHelp's row",
	"frontdocs.Help":    "help pages from the catalog and the kit's shipped extension list (shippedRows), printed by app.printResult",
	"app.printResult":   "frontdocs.Help's row",
	"app.legacy": "a bare `frostline`, -h, --help or --help-all that frontdocs.Help left: runs the kit launcher (`up`, then " +
		"`enter`) and the Python front with the raw words and the caller's environment, so its markers go with it. No origin rule " +
		"in the Go front: a pre-existing gap, not tracked yet (the launcher's `up` runs for any caller)",
	"refusal.Command": "removed and renamed names and the older client's call: prints the refusal (renamed.Write, app.refuse)",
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
	"opts.AskedJSON":                  "whether JSON is asked for by name (--json, FROSTLINE_OUTPUT=json), for version",
	"callerio.SoloServedByFront":      "names the front-served route --solo is refused for",
	`app.getenv("FROSTLINE_DEVICE")`:  "the default device",
	`app.getenv("COLUMNS")`:           "the terminal width",
	`app.getenv("FROSTLINE_SESSION")`: "the caller's session record",
	`app.getenv("FROSTLINE_CONTEXT")`: "the contexts refusal for root and the service user",
	`app.getenv("NO_COLOR")`:          "colour",
	"strconv.Atoi":                    "COLUMNS",
	"strings.Cut":                     "the --dev-overlay refusal",
	"slices.Equal":                    "`help team`",
	"argparse.Terminal":               "terminal options",
	"namedDevice":                     "a name check",
	"deviceProblem":                   "a name check",
	"sessionDevice":                   "the device of the caller's FROSTLINE_SESSION record",
	"exposesAppURL":                   "the `up` URL refusal",
	"app.contextsAllowed":             "the uid check",
	"app.namingContext":               "the streams, with the context's name in the commands of what goes out",
	"configuredKit":                   "the kit path from the executable",
	"schema.Commands":                 "the embedded catalog",
	"shippedRows":                     "the kit's extension list, for help",
	"local.InstalledKit":              "a conversion",
	"string":                          "a conversion",
	"nextstep.Frostline":              "words of a refusal",
	"nextstep.Help":                   "words of a refusal",
	"nextstep.Words":                  "words of a refusal",
	"app.self":                        "the front's own path",
	"fmt.Fprintln":                    "prints a refusal",
	"app.refuse":                      "prints a refusal",
	"writeFailure":                    "prints a failure",
	"app.answered":                    "prints frontdocs.HelpTeam's result",
}

// earlyWords are argv and the words the early span takes from it. os.Args is argv too, in every function this test reads.
var earlyWords = []string{"argv", "raw", "tokens", "command", "key", "os.Args"}

// earlyArgvTakers are the calls the early span may hand argv (or an element or tail of it) or a word taken from it to.
var earlyArgvTakers = []string{
	"session.Command", "app.forwardDaemon", "app.unitCommand", "coderun.Hidden", "each.Front", "app.reviewJob", "argparse.AnswerVersion", "app.legacy",
	"argparse.TakeSolo", "takeContext", "callerio.TakeDevice", "callerTokens", "frontdocs.JSONAsked", "opts.AskedJSON", "callerio.SoloServedByFront",
	"app.refuse", "deviceProblem", "frontdocs.HelpRefusal", "slices.Equal", "app.routeContextInfo", "app.routeContexts",
	"app.routeUpdate", "team.StrangerHelp", "frontdocs.Help", "refusal.Command", "renamed.Write", "exposesAppURL", "strings.Cut", "nextstep.Help",
}

// dispatchers are the functions the early routes hand argv to, by file, and the handlers each may hand argv or a part of it to.
// main is read too: it hands os.Args to frontend.run. A dispatcher's variant in another file of its package (another GOOS) is
// listed as well.
var dispatchers = map[string]struct {
	fn     string
	takers []string
}{
	"cmd/frostline/main.go":            {"main", []string{"app.run"}},
	"cmd/frostline/mcpbroker_linux.go": {"unitCommand", []string{"serve.RunUnitCommand"}},
	"cmd/frostline/mcpbroker_other.go": {"unitCommand", nil},
	"session/commands.go":              {"Command", []string{"runKeeper"}},
	"cli/serve/unitcmd_linux.go":       {"RunUnitCommand", []string{"RunEnroll"}},
	"cli/coderun/hidden_linux.go":      {"Hidden", []string{"brokercmd.Run"}},
	"cli/coderun/hidden_other.go":      {"Hidden", []string{"brokercmd.Run"}},
	"codemode/brokercmd/brokercmd.go":  {"Run", []string{"jailArguments", "typecheck.Jail"}},
	"cli/each/front.go":                {"Front", []string{"takeDevices"}},
	"cmd/frostline/review_linux.go":    {"reviewJob", []string{"reviewflow.Hidden"}},
	"cmd/frostline/review_other.go":    {"reviewJob", nil},
	"cli/reviewflow/front_linux.go":    {"Hidden", []string{"Play"}},
}

// dispatcherCalls are the calls the dispatchers' bodies make, as "FILE CALL": a call no row names fails, as in the early span.
var dispatcherCalls = map[string]string{
	"cmd/frostline/main.go terminal":                               "whether stdout and stderr are terminals",
	"cmd/frostline/main.go local.DefaultClient":                    "the core socket's path",
	"cmd/frostline/main.go os.Exit":                                "exits with frontend.run's status",
	"cmd/frostline/main.go app.run":                                "frontend.run, with os.Args[1:]",
	"cmd/frostline/main.go context.Background":                     "frontend.run's context",
	"cmd/frostline/main.go remote.EndSteps":                        "writes the last line that a stream held back, after frontend.run",
	"cmd/frostline/mcpbroker_linux.go app.serveHome":               "the member's serve dirs, for `_serve-identity`",
	"cmd/frostline/mcpbroker_linux.go configuredKit":               "the kit path from the executable",
	"cmd/frostline/mcpbroker_linux.go callOrigin":                  "the caller's origin, for `_team-enroll`",
	"cmd/frostline/mcpbroker_linux.go app.euid":                    "the caller's uid, for `_serve-identity`",
	"cmd/frostline/mcpbroker_linux.go serve.RunUnitCommand":        "the unit commands' dispatcher",
	"session/commands.go runKeeper":                                "KeeperCommand's row",
	"session/commands.go runExpire":                                "ExpireCommand's row",
	"cli/serve/unitcmd_linux.go RunEnroll":                         "`_team-enroll`'s row",
	"cli/serve/unitcmd_linux.go RunMCPBroker":                      "`_mcp-broker`'s row",
	"cli/serve/unitcmd_linux.go RunForwardBroker":                  "`_forward-broker`'s row",
	"cli/serve/unitcmd_linux.go RunIdentity":                       "`_serve-identity`'s row",
	"cli/coderun/hidden_linux.go brokercmd.Run":                    "the jail's dispatcher",
	"cli/coderun/hidden_other.go brokercmd.Run":                    "the jail's dispatcher",
	"cli/coderun/hidden_linux.go os.Executable":                    "SandboxCheckCommand's row: the front's own path, for the run's fl.each",
	"cli/coderun/hidden_linux.go SandboxCheck":                     "SandboxCheckCommand's row",
	"cli/coderun/hidden_linux.go runjson.Encode":                   "SandboxCheckCommand's row: prints the row",
	"cli/coderun/hidden_linux.go string":                           "SandboxCheckCommand's row: the encoded row as text",
	"codemode/brokercmd/brokercmd.go jailArguments":                "JailCommand's row: refuses folders the check does not own",
	`codemode/brokercmd/brokercmd.go os.Getenv("XDG_RUNTIME_DIR")`: "JailCommand's row: where the check's folders are",
	"codemode/brokercmd/brokercmd.go typecheck.Jail":               "JailCommand's row",
	"cli/each/front.go os.Getppid":                                 "each.Front's row: Command watches the front that started it",
	"cli/each/front.go events.ExitChan":                            "each.Front's row: Command watches the front that started it",
	"cli/each/front.go whileParent":                                "each.Front's row: Command watches the front that started it",
	"cli/each/front.go stop":                                       "each.Front's row: ends a watch",
	"cli/each/front.go cancel":                                     "each.Front's row: ends a watch",
	"cli/each/front.go request":                                    "each.Front's row: Command reads its request from stdin",
	"cli/each/front.go answer":                                     "each.Front's row: prints the JSON answer",
	"cli/each/front.go takeDevices":                                "takes the --device flags from the words",
	"cli/each/front.go words":                                      "the words without the output flags",
	"cli/each/front.go argparse.JSONOutput":                        "whether the answer is JSON",
	`cli/each/front.go getenv("FROSTLINE_OUTPUT")`:                 "the caller's output choice",
	"cli/each/front.go refuse":                                     "each.Front's row: prints a refusal",
	"cli/each/front.go distinct":                                   "each.Front's row: a device named twice is refused",
	"cli/each/front.go os.Executable":                              "each.Front's row: the front the children run",
	"cli/each/front.go signal.NotifyContext":                       "each.Front's row: the children end with the front",
	"cli/each/front.go Fan":                                        "each.Front's row: runs the children",
	"cli/each/front.go Exec":                                       "each.Front's row: each child is the front with the caller's environment",
	"cli/each/front.go os.Environ":                                 "each.Front's row: each child is the front with the caller's environment",
	"cli/each/front.go exitCode":                                   "each.Front's row",
	"cmd/frostline/review_linux.go reviewflow.Hidden":              "app.reviewJob's row",
	"cmd/frostline/review_linux.go app.reviewHost":                 "app.reviewJob's row: the streams, the front's own path and the caller's environment",
	"cli/reviewflow/front_linux.go Call":                           "app.reviewJob's row: reads one request from stdin; each command it runs is the front again, with the caller's markers",
	"cli/reviewflow/front_linux.go Play":                           "app.reviewJob's row: plays only a folder in the caller's own state (TestPlayTakesNoOtherFolder); each command is the front with the caller's markers",
}

// textCalls only measure, print or shape text: a dispatcher may call them with no row.
var textCalls = []string{"len", "fmt.Fprintln", "fmt.Fprintf", "fmt.Sprintf", "strings.TrimRight", "strings.TrimSpace", "strings.ReplaceAll", "err.Error"}

// initCalls are the calls a package-level var of package main may make: they run before main, which reads no words yet.
var initCalls = map[string]string{
	"regexp.MustCompile": "a fixed pattern (refusals.go, remote.go)",
	"errors.New":         "a fixed error (routes.go)",
}

// refusingRoutes are early routes that refuse a restricted origin first: before the `if` that calls restrictedOrigin they may
// call only these, so no answer comes before the refusal.
var refusingRoutes = map[string]struct {
	file   string
	before []string
}{
	"routeContexts": {"cmd/frostline/remote.go", []string{"len", "helpRequested", "app.refuse", "app.contextsAllowed", "fail", "connectVerb", "nextstep.Help"}},
	"routeUpdate":   {"cmd/frostline/update.go", []string{"len", "app.refuse"}},
}

// caseCalls are the calls a switch case condition may make in the early span and the dispatchers.
var caseCalls = []string{"len", "app.contextsAllowed", "app.getenv"}

// hiddenCommands are the names the early span and the dispatchers compare the words with, as "FILE NAME" for argv[0] and
// "FILE WORD NAME" for another word (argv[1], tokens[0], command, key), as their source spells them.
var hiddenCommands = map[string]string{
	"cmd/frostline/main.go forwardDaemonCommand":      "app.forwardDaemon's row",
	`cmd/frostline/main.go "_dispatch"`:               "`_dispatch -- ARGS` skips the laptop routes and runs ARGS past the origin like any call; a bare `_dispatch` is refused",
	`cmd/frostline/main.go argv[1] "--"`:              "`_dispatch`'s separator",
	`cmd/frostline/main.go command "mcp"`:             "only keeps FROSTLINE_SESSION from choosing mcp's device: mcp is answered past the origin",
	`cmd/frostline/main.go command "version"`:         "render.Version's row",
	`cmd/frostline/main.go command "--version"`:       "render.Version's row",
	`cmd/frostline/main.go command ""`:                "app.legacy's row",
	`cmd/frostline/main.go command "-h"`:              "app.legacy's row",
	`cmd/frostline/main.go command "--help"`:          "app.legacy's row",
	`cmd/frostline/main.go command "--help-all"`:      "app.legacy's row",
	`cmd/frostline/main.go command "up"`:              "refuses an app URL with secrets in it; up itself runs past the origin",
	`cmd/frostline/main.go key "--dev-overlay"`:       "refused for every caller",
	"session/commands.go KeeperCommand":               "ends one session whose connection is gone, past its grace",
	"session/commands.go ExpireCommand":               "the daily pass: ends what has expired",
	`cli/serve/unitcmd_linux.go "_team-enroll"`:       "sends the caller's own origin: the core refuses mint and revoke to a restricted one (TestTeamEnrollSendsTheCallersOrigin)",
	`cli/serve/unitcmd_linux.go "_mcp-broker"`:        "needs the socket systemd passes its own unit (LISTEN_PID)",
	`cli/serve/unitcmd_linux.go "_forward-broker"`:    "needs the socket systemd passes its own unit (LISTEN_PID)",
	`cli/serve/unitcmd_linux.go "_serve-identity"`:    "creates the serve dirs and the TLS identity when they are missing (refused for root), then prints the public pin",
	"cli/coderun/hidden_linux.go SandboxCheckCommand": "starts the contained worker once as the caller with one fixed script that makes no device call, keeps no journal row and reads nothing of argv (doctor's row)",
	"codemode/brokercmd/brokercmd.go JailCommand":     "runs only the check's own compiler and folders (TestJailRunsNoProgramItIsNamed)",
	"cli/each/front.go Command":                       "each.Front's row",
	"cli/reviewflow/front_linux.go Command":           "app.reviewJob's row",
	`cli/each/front.go tokens[0] "run"`:               "each.Front's row: `run` on two or more devices",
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
	for route := range earlyRoutes {
		if n := len(slices.DeleteFunc(slices.Clone(calls), func(c string) bool { return c != route })); n > 1 {
			t.Errorf("frontend.run calls %s from %d places before the origin: its row describes one way in", route, n)
		}
	}
	var names []string
	for _, stmt := range early {
		names = append(names, g.uses("cmd/frostline/main.go", stmt, earlyWords, earlyArgvTakers)...)
	}
	var bodyCalls []string
	for file, d := range dispatchers {
		fn := findFunc(g.parse(file), d.fn)
		if fn == nil {
			t.Errorf("%s: no func %s, the dispatcher it names", file, d.fn)
			continue
		}
		g.variants(file, fn)
		names = append(names, g.uses(file, fn.Body, append(listParams(fn), "os.Args"), d.takers)...)
		for _, call := range slices.DeleteFunc(callsIn(fn.Body), func(c string) bool { return slices.Contains(textCalls, c) }) {
			bodyCalls = append(bodyCalls, file+" "+call)
			if dispatcherCalls[file+" "+call] == "" {
				t.Errorf("%s: %s calls %s, and dispatcherCalls has no row for it", file, d.fn, call)
			}
		}
	}
	for call := range dispatcherCalls {
		if !slices.Contains(bodyCalls, call) {
			t.Errorf("dispatcherCalls names %s, which no dispatcher calls now: remove its row", call)
		}
	}
	g.refusalsFirst()
	g.nothingBeforeMain()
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

// calls are the functions NODE calls, as callsIn names them; a switch case condition may call only caseCalls.
func (g *guard) calls(node ast.Node) []string {
	ast.Inspect(node, func(n ast.Node) bool {
		if clause, ok := n.(*ast.CaseClause); ok {
			g.caseConditions(clause)
		}
		return true
	})
	return callsIn(node)
}

// callsIn are the functions NODE calls, as their source spells them, with the name a getenv call reads: app.getenv("NAME").
func callsIn(node ast.Node) []string {
	var calls []string
	ast.Inspect(node, func(n ast.Node) bool {
		if call, ok := n.(*ast.CallExpr); ok {
			name := exprText(call.Fun)
			if lit, ok := onlyArg(call).(*ast.BasicLit); ok && slices.Contains([]string{"app.getenv", "os.Getenv", "getenv"}, name) {
				name += "(" + lit.Value + ")"
			}
			calls = append(calls, name)
		}
		return true
	})
	return calls
}

func onlyArg(call *ast.CallExpr) ast.Expr {
	if len(call.Args) != 1 {
		return nil
	}
	return call.Args[0]
}

// variants refuses a func of FN's name and receiver in another file of FILE's package (a build-tag variant) that dispatchers
// does not list: it answers the same words on another system.
func (g *guard) variants(file string, fn *ast.FuncDecl) {
	paths, err := filepath.Glob(filepath.Join(filepath.Dir(filepath.Join("..", "..", file)), "*.go"))
	if err != nil {
		g.t.Fatal(err)
	}
	for _, path := range paths {
		other := filepath.ToSlash(filepath.Join(filepath.Dir(file), filepath.Base(path)))
		if strings.HasSuffix(path, "_test.go") || other == file {
			continue
		}
		if variant := findFunc(g.parse(other), fn.Name.Name); variant != nil && recvText(variant) == recvText(fn) {
			if d, ok := dispatchers[other]; !ok || d.fn != fn.Name.Name {
				g.t.Errorf("%s: %s is a variant of the dispatcher in %s: list it in dispatchers", other, fn.Name.Name, file)
			}
		}
	}
}

func recvText(fn *ast.FuncDecl) string {
	if fn.Recv == nil || len(fn.Recv.List) == 0 {
		return ""
	}
	if star, ok := fn.Recv.List[0].Type.(*ast.StarExpr); ok {
		return "*" + exprText(star.X)
	}
	return exprText(fn.Recv.List[0].Type)
}

// listParams are FN's []string parameters: the words it is handed.
func listParams(fn *ast.FuncDecl) []string {
	var names []string
	for _, field := range fn.Type.Params.List {
		if array, ok := field.Type.(*ast.ArrayType); ok && array.Len == nil && exprText(array.Elt) == "string" {
			for _, name := range field.Names {
				names = append(names, name.Name)
			}
		}
	}
	return names
}

// refusalsFirst holds each of refusingRoutes to its list: before its restrictedOrigin `if` it calls only what the row names.
func (g *guard) refusalsFirst() {
	for name, r := range refusingRoutes {
		fn := findFunc(g.parse(r.file), name)
		if fn == nil {
			g.t.Errorf("%s: no func %s, the route refusingRoutes names", r.file, name)
			continue
		}
		refused := false
		for _, stmt := range fn.Body.List {
			if s, ok := stmt.(*ast.IfStmt); ok && slices.Contains(callsIn(s.Cond), "restrictedOrigin") {
				refused = true
				break
			}
			for _, call := range callsIn(stmt) {
				if !slices.Contains(r.before, call) {
					g.t.Errorf("%s: %s calls %s before it refuses a restricted origin, and refusingRoutes does not list it", g.at(stmt), name, call)
				}
			}
		}
		if !refused {
			g.t.Errorf("%s: %s has no `if` that calls restrictedOrigin among its statements", r.file, name)
		}
	}
}

// nothingBeforeMain refuses what runs before main in package main: an init func, or a package-level var whose value calls
// something initCalls does not list or reads os.Args. Neither is read by the rest of this test.
func (g *guard) nothingBeforeMain() {
	paths, err := filepath.Glob("*.go")
	if err != nil {
		g.t.Fatal(err)
	}
	seen := map[string]bool{}
	for _, path := range paths {
		if strings.HasSuffix(path, "_test.go") {
			continue
		}
		for _, decl := range g.parse("cmd/frostline/" + path).Decls {
			if fn, ok := decl.(*ast.FuncDecl); ok && fn.Recv == nil && fn.Name.Name == "init" {
				g.t.Errorf("%s: package main has an init func, which runs before frontend.run and its rules", g.at(fn))
			}
			gen, ok := decl.(*ast.GenDecl)
			if !ok || gen.Tok != token.VAR {
				continue
			}
			ast.Inspect(gen, func(n ast.Node) bool {
				switch v := n.(type) {
				case *ast.FuncLit:
					return false // runs only when called; a call of it is read below
				case *ast.CallExpr:
					if name := exprText(v.Fun); initCalls[name] == "" {
						g.t.Errorf("%s: a package-level var calls %s before main runs, and initCalls does not list it", g.at(v), name)
					} else {
						seen[name] = true
					}
				case *ast.SelectorExpr:
					if exprText(v) == "os.Args" {
						g.t.Errorf("%s: a package-level var reads os.Args before main runs", g.at(v))
					}
				}
				return true
			})
		}
	}
	for name := range initCalls {
		if !seen[name] {
			g.t.Errorf("initCalls lists %s, which no package-level var calls now: remove it", name)
		}
	}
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

// uses reads every use of the IDENTS (argv, its aliases and the words taken from it; os.Args too) under NODE and returns the
// names compared with a word, as hiddenCommands keys. A use is refused unless it is `argv[N] == NAME` or `!=` (`command ==
// NAME` for a word), `len(argv)` compared with a number, argv, an element, a tail or a word (or a literal + the word) handed
// whole to one of TAKERS, `argv = argv[N:]`, an alias (`raw := argv`), a word set to a literal or an element, or argv rebound
// to a taker's result. A word (command, key) is a string: it is never indexed or sliced.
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
				if word := wordText(pair[0], idents); word == "argv[0]" {
					names = append(names, file+" "+exprText(pair[1]))
				} else if word != "" {
					names = append(names, file+" "+word+" "+exprText(pair[1]))
				}
			}
		}
		var word ast.Expr
		if id, ok := n.(*ast.Ident); ok && slices.Contains(idents, id.Name) {
			word = id
		} else if sel, ok := n.(*ast.SelectorExpr); ok && slices.Contains(idents, exprText(sel)) {
			word = sel // os.Args: its parts are not read again
		}
		if word != nil {
			if why := g.argvUse(word, stack, idents, takers); why != "" {
				g.t.Errorf("%s: %s %s: argv may only be compared, measured or handed to a declared handler before the origin", g.at(word),
					exprText(word), why)
			}
			if _, ok := word.(*ast.SelectorExpr); ok {
				return false
			}
		}
		stack = append(stack, n)
		return true
	})
	return names
}

// stringWords are the words that hold one word of argv, not a list.
var stringWords = []string{"command", "key"}

// argvUse says what is wrong with this use of argv, or "" for an allowed one.
func (g *guard) argvUse(id ast.Expr, stack []ast.Node, idents, takers []string) string {
	name := exprText(id)
	word := slices.Contains(stringWords, name)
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
		taker := exprText(c.Fun)
		if !slices.Contains(takers, taker) {
			return "is handed to " + taker + ", which takes no argv by any rule"
		}
		g.seen = append(g.seen, taker)
		return ""
	}
	tracked := func(exprs []ast.Expr) bool {
		return !slices.ContainsFunc(exprs, func(e ast.Expr) bool { return !slices.Contains(idents, exprText(e)) })
	}
	switch p := parent(1).(type) {
	case *ast.IndexExpr:
		if word || p.X != id {
			return "is cut into bytes or used as an index, which no rule reads"
		}
		if lit, ok := p.Index.(*ast.BasicLit); !ok || lit.Kind != token.INT {
			return "is indexed by a value that is not a number"
		}
		if b, ok := parent(2).(*ast.BinaryExpr); ok && b.X == p && (b.Op == token.EQL || b.Op == token.NEQ) && exprText(b.Y) != "?" {
			return ""
		}
		if a, ok := parent(2).(*ast.AssignStmt); ok && slices.Equal(a.Rhs, []ast.Expr{p}) && tracked(a.Lhs) {
			return "" // a word set from an element: `command` from `tokens[0]`
		}
		return handed(parent(2), p)
	case *ast.SliceExpr:
		if word {
			return "is cut into a part, which no rule reads"
		}
		if lit, ok := p.Low.(*ast.BasicLit); !ok || lit.Kind != token.INT || p.High != nil || p.Slice3 {
			return "is sliced other than argv[N:]"
		}
		if a, ok := parent(2).(*ast.AssignStmt); ok && len(a.Lhs) == 1 && exprText(a.Lhs[0]) == name {
			return ""
		}
		return handed(parent(2), p)
	case *ast.BinaryExpr:
		if word && p.X == id && (p.Op == token.EQL || p.Op == token.NEQ) && exprText(p.Y) != "?" {
			return ""
		}
		if lit, ok := p.X.(*ast.BasicLit); word && ok && lit.Kind == token.STRING && p.Op == token.ADD && p.Y == id {
			return handed(parent(2), p) // "frostline help "+command
		}
		return "is compared or joined in a way no rule reads"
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
		if slices.Contains(p.Rhs, id) {
			for _, lhs := range p.Lhs {
				if !slices.Contains(idents, exprText(lhs)) {
					return "is copied to " + exprText(lhs) + ", which this test does not follow"
				}
			}
			return ""
		}
		if len(p.Rhs) == 1 {
			switch rhs := p.Rhs[0].(type) {
			case *ast.CallExpr:
				if slices.Contains(takers, exprText(rhs.Fun)) {
					return ""
				}
			case *ast.SliceExpr:
				if exprText(rhs.X) == name {
					return ""
				}
			case *ast.IndexExpr:
				if word && slices.Contains(idents, exprText(rhs.X)) {
					return "" // a word set from an element: `command` from `tokens[0]`: the element is read where it is taken
				}
			case *ast.BasicLit:
				if word && rhs.Kind == token.STRING {
					return "" // command := ""
				}
			}
			if slices.Contains(idents, exprText(p.Rhs[0])) {
				return "" // the alias itself
			}
		}
		return "is assigned something other than a declared handler's result"
	}
	return "is used in a way no rule reads"
}

// wordText names a word compared with a name: X[N] for a number N and X argv, tokens or another of IDENTS, or a string word
// itself (command, key).
func wordText(e ast.Expr, idents []string) string {
	if id, ok := e.(*ast.Ident); ok && slices.Contains(stringWords, id.Name) {
		return id.Name
	}
	index, ok := e.(*ast.IndexExpr)
	if !ok {
		return ""
	}
	lit, ok := index.Index.(*ast.BasicLit)
	if name := exprText(index.X); !ok || lit.Kind != token.INT || !slices.Contains(append([]string{"argv", "tokens"}, idents...), name) {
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

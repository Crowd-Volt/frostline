package archtest

import (
	"go/ast"
	"go/parser"
	"go/token"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"
	"unicode/utf8"
)

// productionMains are the commands whose dependencies count as a production caller.
var productionMains = []string{"./cmd/...", "./parity/cmd/..."}

// testSupport are the packages only tests may need: no production command imports them.
var testSupport = map[string]bool{
	"frostline/archtest":                         true,
	"frostline/adapters/workspace/workspacetest": true, // the private workspace fixtures
	"frostline/domain":                           true, // the layer's doc and its cross-package tests
	"frostline/domain/domaintest":                true,
	"frostline/adapters/guest/guesttest":         true,
	"frostline/domain/redact/redacttest":         true,
	"frostline/review/reviewtest":                true,
	"frostline/test/budget":                      true,
	"frostline/test/budget/callone":              true,
	"frostline/service/servicetest":              true,
}

// Nothing is built ahead of its caller: a package lands in the change that first uses it from a production command.
func TestEveryPackageHasAProductionCaller(t *testing.T) {
	goList := func(goos string, args ...string) []string {
		command := exec.CommandContext(t.Context(), "go", append([]string{"list", "-mod=vendor"}, args...)...) //nolint:gosec // constant arguments
		command.Dir = ".."
		command.Env = append(os.Environ(), "GOOS="+goos, "GOARCH=arm64", "CGO_ENABLED=0")
		command.Stderr = os.Stderr
		out, err := command.Output()
		if err != nil {
			t.Fatalf("go list (%s): %v", goos, err)
		}
		return strings.Fields(string(out))
	}
	reached, all := map[string]bool{}, map[string]bool{}
	for _, goos := range []string{"linux", "darwin"} {
		for _, name := range goList(goos, append([]string{"-e", "-deps"}, productionMains...)...) {
			reached[name] = true
		}
		for _, name := range goList(goos, "-e", "./...") {
			all[name] = true
		}
	}
	for name := range all {
		switch {
		case !reached[name] && !testSupport[name]:
			t.Errorf("%s has no production caller: delete it, or land it with the change that calls it", name)
		case reached[name] && testSupport[name]:
			t.Errorf("%s is listed as test support but a production command imports it", name)
		}
	}
	for name := range testSupport {
		if !all[name] {
			t.Errorf("testSupport lists %s, which does not exist: remove the entry", name)
		}
	}
}

// cmdFiles is every non-test Go file under cmd/ and its size in bytes. cmd/ holds mains that wire adapters into services;
// what is here beyond that is debt that may only shrink. A new file is refused. A file that grows is refused: put the
// code in service/ or an adapter. A file that shrinks or goes away must be recorded here, so it cannot grow back.
// Bytes, not lines: a count of lines is met by joining lines (main.go:410 grew from 155 to 1,556 characters while the file
// "shrank"), so a column limit (cmdColumns) goes with it.
var cmdFiles = map[string]int{
	"cmd/frostline-budget-fakecore/main.go":     4713,
	"cmd/frostline-core/archive_budget.go":      9786, // +101: what a take writes outside its folder (archiveUsage.beside); +24: a refusal gets the recordings one by one; +93: the app registry's usage cache (hostfacts.UsageCache) wired into the admission
	"cmd/frostline-core/blob_assemble.go":       15742,
	"cmd/frostline-core/blob_handler.go":        6324,
	"cmd/frostline-core/blob_manifest.go":       15935,
	"cmd/frostline-core/blob_park.go":           8157, // +411: what keeps a parked output private (REVIEW-2101 S4)
	"cmd/frostline-core/blob_store.go":          35723,
	"cmd/frostline-core/device_broker_linux.go": 8245, // +15: a pinned call is refused like any field the broker does not take
	"cmd/frostline-core/enroll_handler.go":      7375,
	"cmd/frostline-core/main.go":                19506, // +32: `test save` reads a run's record as `logs` does (Deps.Save), on the line beside it; +46: a fold under a recording is shown as it is seen (hostfacts.Recorded), one line; +35: doctor reads the display's word about its glass in a run's log (Reads.Logs), on the line of the other reads; +60: a relaunch wakes a launch script that sleeps (deps.Wake), one line; +79: status, `device list` and `wait --for ready` ask whether the display stands (Reads.DisplayHeld), one line; +91: the fakes of `net fake` that wait for a device\'s start (hostfacts.NetWaitingRows), one line; +42: `wait --for ready` asks whether the app has ended (Reads.AppEnded), one line; +43: the account's session book tells an agent's shell by its process (Config.ShellOf), one line; +55: the account's book of private devices (Config.Private), one line and its import; +39: the namespace service answers which ports of the machine an app was refused; +0: a core that ends with an error leaves its last words (lastwords.Leave); +25: a stuck core ends itself (Server.EndWhenStuck), one line; +240: the conditions of a device (conditions.Host), one line, and its keeper's entry (conditions.Main); +430: a foreground take's name and mark for the verb (recordTake.Instance, Foreground), the wait for one in use, and the refusal of a start whose name one holds; +207: a background take writes down its DIR (workspace.NameTake), for a refusal to name it; +15: the launch boost puts back an earlier core's leftovers once this core holds its socket (Start: boost.Start), one field; +149: the free-standby freezer (hostfacts.StandbyFreezer over the one pauser deps.Pause uses), in the two session handlers; +79: up --state's flow runs and screen (Flow.Kept, deps.Observe), one line each; +86: the installed apps' universal-link claims open-url reads (hostfacts.AppLinkRows), one line; +400: a stopped take holds its tar while it is made (recordTake.Send, #3010), the take refusal carries the room's words; +38: device list reads device lock (Reads.Locked), on the line beside it; +113: the memory-kill gate (Config.MemoryKill over hostfacts.MemoryKills), on the pause gate's line; L5b: +43: the retention pass after an ok launch (deps.AfterUp), one line; L5: the kit-switch check moved to adapters/workspace, the stop job's launcher and task drain wired in; +155: the lab route's one-shot `frostline-core stop` (cli/labstop), one line; +121: the core's own stop teardown (orphan view, the run's record copy, the kit mount helper); +75: the core's own stop begin and end (hostfacts.Stopper over the runtime's other stop phases), one line; +76: its Stop on the core's stop; +70: the share launch boost (deps.Boost), one line; +144: the pause gate (Config.Pause) and the device pauser (deps.Pause, deps.PauseGate), one line each; +316: the facts connection to the namespace service (hostfacts.FactsLink: admission and the hidden device threads of the mask check); +198: the supervisors' control channels (ctrlchan: a step returns each, a restarted core adopts them from the fd store); +61: the read of a stop's final save, wired into a restart's relaunch; +97: what a relaunch that restarts the device asks is in use; +63: the saved WebGL settings `up`, status and `app list` read; +64: the fork source (deps.Fork), one line; +22: the families' start work (Natives.Start); +265: the WebGL watch look and down share; +83: the watch over the services of iOS that an app did not get
	"cmd/frostline-core/observe_history.go":     1730,
	"cmd/frostline-core/observe_look.go":        12044, // +226: webgl_note on the labels reply; +67: what answers a sheet of iOS's own above the app, one line; +329: the services of iOS that the app did not get, on the labels reply
	"cmd/frostline-core/observe_look_early.go":  1846,
	"cmd/frostline-core/observe_output.go":      1618,  // +221: the size cap on its own, where a test reaches it (REVIEW-2101 S7)
	"cmd/frostline-core/observe_screenshot.go":  10378, // +131: the lines that answer a held clock's failed picture
	"cmd/frostline-core/observe_uitree.go":      12230,
	"cmd/frostline-core/observe_zoom.go":        2731,
	"cmd/frostline-core/output.go":              1249, // +18: the hidden device threads handed to the workspace
	"cmd/frostline-core/owner_store.go":         1346,
	"cmd/frostline-core/record_artifact.go":     8261,
	"cmd/frostline-core/record_cleanup.go":      6054,  // +106: the sweep takes a take no recorder began (workspace.TakeNeverBegan)
	"cmd/frostline-core/record_directory.go":    13171, // +2495: a take's own name on its folder, the wait for one in use (openWithin), and which refusal a held name gets (takeExists); -1017: what the takes hold is counted in adapters/workspace/take_room.go; +10: a take's walks use no cache; +945: the budget's hold of a stopped take's tar (archiveBudget.reserveTar, #3010)
	"cmd/frostline-core/record_key.go":          1423,
	"cmd/frostline-core/record_session.go":      2349,
	"cmd/frostline-core/session_store.go":       2721, // +99: the same book for `_session mine`; +549: the lab route's Down on a tree's state (hostfacts.Stopper with no kit, no background build); +782: a stop's orphan view and the run's record copy
	"cmd/frostline-core/status_handler.go":      1613,
	"cmd/frostline-core/tap_linux.go":           17652, // -6: one name for the opener of screens, and the clock that --frames steps; -106: hostfacts.ControlSession.SameHost says that two reads found the same host; +134: the life of the app a call was opened on and the name it was called by (tap.Call.App, Name), one line; +212: a call without a session says why there is none (observeverbs.NoSession), four lines; -22: the session makes its own control client (hostfacts.ControlSession.Client)
	"cmd/frostline-core/tap_locator_linux.go":   9000,
	"cmd/frostline-core/tap_other.go":           407,
	"cmd/frostline-core/tap_ready_linux.go":     11511,
	"cmd/frostline-core/tap_records_linux.go":   699,
	"cmd/frostline/agentdevice.go":              2811, // `frostline agent-device`: its usage refusals, the front's call path handed to cli/agentdevice, the context check; +153: a launch's watcher (the same verb run again by cli/agentdevice) ends the client's process group; +423: the front's call path for a front command (frontSend), shared with the device hub; +11: a next step is a nextstep.Step here
	"cmd/frostline/appium.go":                   3148, // +204: the team-box check a test can stand in, the listener-owner check wired; `frostline appium`: its refusals (sudo, team box, a context) and the front's own call handed to cli/appium
	"cmd/frostline/at.go":                       1313, // `device at FILE:LINE` routed to cli/atline
	"cmd/frostline/compare.go":                  4845, // +659: a part of a split test run is a call of this front too, with a limit of its own; +5: a next step is a nextstep.Step here
	"cmd/frostline/context_info.go":             5494, // +11: connect is a verb of this machine
	"cmd/frostline/device.go":                   1332,
	"cmd/frostline/devicehub.go":                1493, // the hidden `frostline _device-hub`: its usage refusals (root, a restricted origin, no config folder) and the front's call path handed to cli/devicehub; -9: the box's facts filled in by devicehub.ForThisBox; +11: a next step is a nextstep.Step here
	"cmd/frostline/extension_darwin.go":         83,
	"cmd/frostline/extension_linux.go":          4607,  // +65: a next step is a nextstep.Step here; +79: the key of a private device (cli/callerio.KeyEnviron) goes along to an extension
	"cmd/frostline/forward_context.go":          10605, // +128: a next step is a nextstep.Step here; +171: the key of a private device (cli/callerio.KeyEnviron) goes along to a forward on the box itself; -1041: `net forward` on the box itself, and both of a forward's processes are cli/lforward's
	"cmd/frostline/keeper.go":                   1134,  // +62: an answer's link is written with & and not \u0026 (SetEscapeHTML)
	"cmd/frostline/main.go":                     23875, // +116: `frostline device at FILE:LINE` routed to cli/atline; +161: the line that a newer release is out (cli/newer), after an `up`; +86: `frostline simctl` is asked for its route; +188: `test xctest --devices` gets the front's own call and the context it was asked in; +16: `view` is told the device its link opens on; +178: `frostline review` and its hidden job handed to cli/reviewflow; +628: the agent session of the shell that a command is typed in (cli/agentshell) and the form of a device's answers (cli/answer), wired;+346: `logs --js` in JSON gets the project's own files and lines (rn.NameLines) before it is written;+242: a call that names its context has the name in the commands of its answers (namingContext), and whether the caller's own folder takes a picture (lookcall.Elsewhere); +261: the key of a private device (cli/callerio.DeviceKey) read beside the launch secrets and put on the call; +139: why the core ended (local.Refusal), three lines; -88: `net forward` on the box is forward_context.go's, no refusal here; +629: a recording's receipt (cli/callerio.Receipt) wired to the call's events and its next step into the three refusals; +120: `frostline appium` routed to cli/appium beside agent-device; -7: version answers JSON only when asked (argparse Options.AskedJSON), a comment shortened; +51: the pinned-token flag on the core call; +125: `frostline agent-device` routed to cli/agentdevice beside compare; +163: `help` refuses an option it does not take, before any help route (canary r24); +756: `look --compare` wired to cli/lookcompare (its looks are this front's own calls); -66: the --secret-arg warning call removed (the value is on no command line); -48: a mistyped verb through a context goes to the parser; +123: the hidden `frostline _device-hub` routed to cli/devicehub beside agent-device; +102: `frostline view` routed to cli/view beside agent-device
	"cmd/frostline/simctl.go":                   1164,  // `frostline simctl`: the words as they were typed and the front's own call handed to cli/simctl
	"cmd/frostline/mcp.go":                      11147, // +76: the lines of an error handed to both runners (rn.Places); +217: how a run opens a project, d.up({project}), handed to both runners (coderun.Projects); +123: the console of a React Native app handed to a script (rn.Consoles), and the shell's session to `mcp call`;+17: the MCP server it starts writes to the stream itself (selfcall.Stream); -1: `mcp install` on the box writes its own agents' `frostline mcp` entry (mcpinstall.OnBox)
	"cmd/frostline/mcp_remote.go":               2784,  // +180: a connected box's ssh master ends with the agent's session
	"cmd/frostline/mcpbroker_linux.go":          568,   // +38: the caller's origin wired into the unit host, so `_team-enroll` tells the core who asks
	"cmd/frostline/mcpbroker_other.go":          143,
	"cmd/frostline/connect.go":                  4107, // +43: which side of the ssh line this is, asked of the stream itself (selfcall.Stream); `frostline connect`: which side of the ssh line this is; the flow is cli/remote/connect.go; +37: a next step is a nextstep.Step here
	"cmd/frostline/receipt.go":                  1425, // the word that a recording arrived, on the route its call took; what it says is cli/callerio.Receipt; +91: a next step is a nextstep.Step here
	"cmd/frostline/refusals.go":                 845,
	"cmd/frostline/remote.go":                   18120, // +169: connect and _connect behind the same refusals as login, and context rm revokes a connected token; +317: logins and context changes need a direct shell; `context ls` stays readable (T-14)
	"cmd/frostline/review.go":                   898,   // `frostline review`: what is no work for this machine is refused, the rest handed on
	"cmd/frostline/review_linux.go":             890,   // the review handed to cli/reviewflow, with the front's own path, streams and environment
	"cmd/frostline/review_other.go":             247,   // a review runs on the box: nothing here
	"cmd/frostline/rn.go":                       4543,  // +449: which callers' scripts may open a project: the ones that may run rn themselves; +32: whether an agent's shell typed it (cli/agentshell), wired; +730: which box and device rn.NameLines asks for a `logs --js` +75: a next step is a nextstep.Step here
	"cmd/frostline/rn_linux.go":                 685,   // +48: the box's front, for which a test can put another
	"cmd/frostline/rn_other.go":                 325,
	"cmd/frostline/routes.go":                   9612, // +497: namingContext: the writers that put the context into the commands (cli/remote.StepWriter); +404: a next step is a nextstep.Step here
	"cmd/frostline/screenshot.go":               2821,
	"cmd/frostline/serve_linux.go":              2913, // +75: a next step is a nextstep.Step here
	"cmd/frostline/serve_other.go":              312,  // +46: a next step is a nextstep.Step here
	"cmd/frostline/tty.go":                      2110,
	"cmd/frostline/view.go":                     2673, // `frostline view`: its refusals (a context, root, an agent's call) and the link it prints, handed to cli/view; +91: a next step is a nextstep.Step here; +65: the device its link opens on, and this machine's tailnet address (view.TailnetAddress), wired
	"cmd/frostline/tty_darwin.go":               104,
	"cmd/frostline/tty_linux.go":                100,
	"cmd/frostline/update.go":                   9593, // +182: a self-update, and a box's own update, need a direct shell (T-14); +70: a next step is a nextstep.Step here
	"cmd/schemagen/main.go":                     3232,
	"cmd/schemagen/types.go":                    4427,
	"cmd/treecensus/main.go":                    4720,
}

func TestCommandsOnlyShrink(t *testing.T) {
	found := map[string]int{}
	walkSources(t, "cmd", func(path string, source []byte) {
		found[path] = len(source)
	})
	checkRatchet(t, "cmdFiles", "bytes", cmdFiles, found,
		"cmd/ is for wiring: put this code in service/ (a verb: service/verbs/<family>/) or in an adapter")
}

// cmdColumns is the width a line in cmd/ may have: a composition root is read line by line, one argument per line.
const cmdColumns = 160

// cmdLongLines counts, per file, the lines wider than cmdColumns that were there when the limit came. It may only shrink,
// and a file that is not listed has none: wrap the line, do not list it. frostline-core/main.go, where the lifecycle family
// was wired on one 1,556-character line, is not listed.
var cmdLongLines = map[string]int{
	"cmd/frostline-core/enroll_handler.go":     1,
	"cmd/frostline-core/observe_screenshot.go": 1,
	"cmd/frostline-core/observe_uitree.go":     1,
	"cmd/frostline-core/record_session.go":     1,
	"cmd/frostline-core/tap_linux.go":          4,
	"cmd/frostline-core/tap_other.go":          1,
	"cmd/frostline/device.go":                  1,
	"cmd/frostline/forward_context.go":         2,
	"cmd/frostline/main.go":                    6,
	"cmd/frostline/mcp.go":                     1,
	"cmd/frostline/remote.go":                  2,
	"cmd/frostline/tty.go":                     2,
	"cmd/frostline/update.go":                  3,
}

func TestCommandLinesStayWithinTheColumnLimit(t *testing.T) {
	found := map[string]int{}
	walkSources(t, "cmd", func(path string, source []byte) {
		for _, line := range strings.Split(string(source), "\n") {
			if utf8.RuneCountInString(line) > cmdColumns {
				found[path]++
			}
		}
	})
	checkRatchet(t, "cmdLongLines", "lines wider than 160 columns", cmdLongLines, found,
		"wrap the line, one argument or field per line")
}

// handlersOutsideVerbs counts, per file outside service/verbs/, the functions that answer a call: every function or literal
// that takes a *service.Request and returns a service.Reply, whatever its other parameters and results are (a handler, a
// closure that wraps one, a verb that is passed its dependencies as arguments). A handler with one more parameter is still a
// handler: counting only the exact service.Handler signature let three verbs live in cmd. It may only shrink.
var handlersOutsideVerbs = map[string]int{
	"cmd/frostline-budget-fakecore/main.go":    2,
	"cmd/frostline-core/blob_handler.go":       1, // the _blob verb
	"cmd/frostline-core/enroll_handler.go":     1, // the _enroll verb
	"cmd/frostline-core/main.go":               5, // the legacy route, the read wrappers and the observation closures
	"cmd/frostline-core/observe_look.go":       1, // the look verb (E1 cmd emptying)
	"cmd/frostline-core/observe_screenshot.go": 2, // the screenshot verb (E1 cmd emptying)
	"cmd/frostline-core/observe_uitree.go":     2, // the ui-tree verb (E1 cmd emptying)
	"cmd/frostline-core/output.go":             1, // the legacy route's output step
	"service/failure.go":                       1, // Failure.Reply: a failure printed on a call's streams, not a verb
	"service/pipeline.go":                      3, // the pipeline's own dispatch, serve and failure answer: not a verb
}

func TestVerbHandlersLiveUnderServiceVerbs(t *testing.T) {
	found := map[string]int{}
	walkSources(t, ".", func(path string, source []byte) {
		if within(path, "service/verbs") {
			return
		}
		if n := countHandlers(t, path, source); n != 0 {
			found[path] = n
		}
	})
	checkRatchet(t, "handlersOutsideVerbs", "handlers", handlersOutsideVerbs, found,
		"a verb's handler belongs in service/verbs/<family>/")
}

// A verb family is its own package: it reaches another family, and the registry, only through the command that composes the
// core. Only a command builds the registry (service.NewNatives), so a verb cannot register itself from an init or a helper.
func TestVerbFamiliesAreIndependentAndOnlyCommandsRegister(t *testing.T) {
	walkSources(t, ".", func(path string, source []byte) {
		file, err := parser.ParseFile(token.NewFileSet(), path, source, parser.SkipObjectResolution)
		if err != nil {
			t.Fatal(err)
		}
		family, _, _ := strings.Cut(strings.TrimPrefix(filepath.ToSlash(path), "service/verbs/"), "/")
		for _, spec := range file.Imports {
			name, unquoteErr := strconv.Unquote(spec.Path.Value)
			other := strings.TrimPrefix(name, "frostline/service/verbs/")
			if unquoteErr == nil && within(filepath.ToSlash(path), "service/verbs") && other != name && other != family {
				t.Errorf("%s imports %s: a family reaches another only through cmd/", path, name)
			}
		}
		if within(filepath.ToSlash(path), "cmd") || filepath.ToSlash(path) == "service/native.go" {
			return
		}
		ast.Inspect(file, func(node ast.Node) bool {
			if call, ok := node.(*ast.CallExpr); ok {
				switch fn := call.Fun.(type) {
				case *ast.SelectorExpr:
					if fn.Sel.Name == "NewNatives" {
						t.Errorf("%s calls NewNatives: only a command builds the registry", path)
					}
				case *ast.Ident:
					if fn.Name == "NewNatives" {
						t.Errorf("%s calls NewNatives: only a command builds the registry", path)
					}
				}
			}
			return true
		})
	})
}

func TestCountHandlersSeesEveryShape(t *testing.T) {
	const source = `package p
import (
	"context"
	core "frostline/service"
)
type bridge struct{}
func (bridge) Run(ctx context.Context, c *core.Request) core.Reply { return core.Reply{} }
func (bridge) Handle(ctx context.Context, c *core.Request) (core.Reply, error) { return core.Reply{}, nil }
func build() core.Handler { return func(_ context.Context, _ *core.Request) (core.Reply, error) { return core.Reply{}, nil } }
func helper(ctx context.Context, c *core.Request, uid uint32) (core.Reply, error) { return core.Reply{}, nil }
func shaped(c *core.Request, dir string) core.Reply { return core.Reply{} }
func readsOnly(ctx context.Context, c *core.Request) error { return nil }
func buildsOnly(ctx context.Context) core.Reply { return core.Reply{} }
`
	if got := countHandlers(t, "x/p.go", []byte(source)); got != 5 {
		t.Fatalf("handlers = %d, want 5: the legacy runner, the method, the literal, the helper with a uid and the verb with a "+
			"directory (not the function that returns no reply, not the one that takes no request)", got)
	}
}

// walkSources visits every non-test Go file below dir (relative to the module root), skipping vendored and tool code.
func walkSources(t *testing.T, dir string, visit func(path string, source []byte)) {
	t.Helper()
	root := os.DirFS("..")
	err := fs.WalkDir(root, dir, func(path string, entry fs.DirEntry, err error) error {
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
		if !strings.HasSuffix(path, ".go") || strings.HasSuffix(path, "_test.go") {
			return nil
		}
		source, err := fs.ReadFile(root, path)
		if err != nil {
			return err
		}
		visit(path, source)
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
}

func checkRatchet(t *testing.T, table, unit string, recorded, found map[string]int, advice string) {
	t.Helper()
	for path, n := range found {
		switch limit, listed := recorded[path]; {
		case !listed:
			t.Errorf("%s: %d %s not in %s: %s", path, n, unit, table, advice)
		case n > limit:
			t.Errorf("%s: %d %s, %s allows %d: %s", path, n, unit, table, limit, advice)
		case n < limit:
			t.Errorf("%s shrank to %d %s: set its %s entry to %d", path, n, unit, table, n)
		}
	}
	for path := range recorded {
		if _, ok := found[path]; !ok {
			t.Errorf("%s no longer counts: remove it from %s", filepath.ToSlash(path), table)
		}
	}
}

func countHandlers(t *testing.T, path string, source []byte) int {
	t.Helper()
	file, err := parser.ParseFile(token.NewFileSet(), path, source, parser.SkipObjectResolution)
	if err != nil {
		t.Fatal(err)
	}
	// The name the file calls package service by: "" inside the package, none when it does not import it.
	local, imported := "", filepath.ToSlash(filepath.Dir(path)) == "service"
	for _, spec := range file.Imports {
		if name, unquoteErr := strconv.Unquote(spec.Path.Value); unquoteErr == nil && name == "frostline/service" {
			local, imported = "service", true
			if spec.Name != nil {
				local = spec.Name.Name
			}
		}
	}
	if !imported {
		return 0
	}
	isType := func(expression ast.Expr, pkg, name string) bool {
		if pkg == "" {
			ident, ok := expression.(*ast.Ident)
			return ok && ident.Name == name
		}
		selector, ok := expression.(*ast.SelectorExpr)
		if !ok || selector.Sel.Name != name {
			return false
		}
		ident, ok := selector.X.(*ast.Ident)
		return ok && ident.Name == pkg
	}
	types := func(fields *ast.FieldList) []ast.Expr {
		var out []ast.Expr
		if fields != nil {
			for _, field := range fields.List {
				for range max(len(field.Names), 1) {
					out = append(out, field.Type)
				}
			}
		}
		return out
	}
	count := 0
	ast.Inspect(file, func(node ast.Node) bool {
		var signature *ast.FuncType
		switch node := node.(type) {
		case *ast.FuncDecl:
			signature = node.Type
		case *ast.FuncLit:
			signature = node.Type
		default:
			return true
		}
		params, results := types(signature.Params), types(signature.Results)
		takesRequest := slices.ContainsFunc(params, func(param ast.Expr) bool {
			star, ok := param.(*ast.StarExpr)
			return ok && isType(star.X, local, "Request")
		})
		if takesRequest && slices.ContainsFunc(results, func(result ast.Expr) bool { return isType(result, local, "Reply") }) {
			count++
		}
		return true
	})
	return count
}

package typecheck

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/codemode"
	"frostline/codemode/pinfile"
)

const jailArgument = "_tsc-jail"

// The test binary is the front here: run with the jail argument it confines itself and becomes the compiler.
func TestMain(m *testing.M) {
	if len(os.Args) > 1 && os.Args[1] == jailArgument {
		fmt.Fprintln(os.Stderr, Jail(os.Args[2:]))
		os.Exit(125)
	}
	if os.Getenv("GOMEMLIMIT") == "384MiB" && os.Getenv("GODEBUG") == "containermaxprocs=0,updatemaxprocs=0" { // the jail's environment
		var limit unix.Rlimit
		if err := unix.Getrlimit(unix.RLIMIT_CPU, &limit); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		_, _ = fmt.Fprintln(os.Stdout, limit.Cur, limit.Max) // what the jail left this program, as the compiler it stands for
		os.Exit(0)
	}
	os.Exit(m.Run())
}

// unhurried is the pinned compiler with Check's Wall (2 s) lifted to a minute. These tests check what the compiler says, not
// how fast a loaded box runs it: on the check pool the largest script ran past 2 s and the check was "unavailable" (12-07).
// A minute still ends a compiler that hangs.
type unhurried struct{ *Pinned }

func (u unhurried) Run(ctx context.Context, folder string, args []string) (output []byte, status int, err error) {
	bounded, cancel := context.WithTimeout(context.WithoutCancel(ctx), time.Minute)
	defer cancel()
	return u.Pinned.Run(bounded, folder, args)
}

// compiler is the pinned TypeScript the gate unpacks (tools/check.py sets FROSTLINE_TEST_TSC).
func compiler(t *testing.T) unhurried {
	t.Helper()
	folder := os.Getenv("FROSTLINE_TEST_TSC")
	if folder == "" {
		t.Skip("FROSTLINE_TEST_TSC is not set: tools/check.py unpacks the compiler and sets it")
	}
	self, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	return unhurried{&Pinned{Folder: folder, Self: self, Jail: jailArgument, Unscoped: true}}
}

func kitSurface(t *testing.T) *Surface {
	t.Helper()
	loaded, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	surface, err := SurfaceOf(loaded)
	if err != nil {
		t.Fatal(err)
	}
	return surface
}

func checkScript(t *testing.T, surface *Surface, tsc Compiler, lang, script string, devices ...string) Report {
	t.Helper()
	request := &Request{Script: script, Lang: lang, Device: "a-1"}
	if devices != nil {
		request.Devices = &devices
	}
	return Check(t.Context(), request, surface, tsc)
}

// Every short form the worker accepts passes without a word.
const everyForm = `d.up("App"); d.up({app: "App", minutes: 3}); d.down(); d.down({}); d.relaunch(); d.status(); d.status({});
d.tap("x"); d.tap(10, 20); d.tap({label: "a"}, {count: 2, expect: {visible: "b"}}); d.tap({x: 1, y: 2});
d.type("x", {into: "Email"}); d.type({text: "x", via: "text"});
d.swipe(1, 2, 3, 4); d.swipe(1, 2, 3, 4, 100); d.swipe({x1: 1, y1: 2, x2: 3, y2: 4, fingers: 2}); d.swipe({x1: 1, y1: 2, x2: 3, y2: 4}, {settle: true});
d.key("back"); d.key({name: "return", count: 2});
d.wait("Home"); d.wait({label: "x", gone: true}); d.wait({still: true}); d.wait({still: true, or_after: 3}); d.wait({ms: 5});
const found = d.wait(() => d.look().labels, {every: 0.5}); d.wait("a", {timeout: 3, contains: true});
d.on("buyer").tap("y"); d.on({name: "buyer"}).look();
d.on("new", {create: true}).up("App"); d.on("new").tap("x"); d.on({name: "other", create: true}).down(); d.on("other").status();
const copy = d.fork({name: "copy", url: "x", ends: "session"}); copy.look(); d.on("copy").tap("x"); d.fork(); d.on("buyer").fork({wait: 0});
const take = d.record({layers: true, analyze: {elements: ["x"], stutter: true}, during: () => { d.tap("y"); }}); const fits = take.analysis.moves; const n = take.presented;
d.record({target: "x", during: () => { d.tap("y"); }});
d.net.probe("http://x", {timeout: 2}); d.state.list(); d.state.clear("a"); d.device.list(); d.device.list({all: true});
d.device.openUrl("a://b", {wait: 3}); d.device.rotate("portrait"); d.test.flow("a.yaml"); d.artifacts.read("x", {range: {offset: 0}});
d.frame.freeze(); d.frame.step({count: 1}); d.logs({source: "js"}); d.expect({visible: "a"});
d.wait({text: "x", gone: true}); d.wait({for: "quiet", hold: 5}); d.wait({for: ["run-done", "r"]}); d.wait("x", {or_after: 2}); d.type("x", {field: "Email"});
d.type({value: "x", field: "Email"}); d.logs({since_last: true});
d.all().look(); d.all(["buyer"]).tap("x"); d.all([d, d.on("buyer")]).frame.step(); d.all({devices: ["buyer"]}).status();
const group = d.all(); group.members[0].tap("y"); group.tap(1, 2); group.up("App"); group.wait({ms: 5}); group.type({value: "x", field: "Email"});
group.wait({text: "x"}); group.wait("x", {or_after: 2}); group.logs({since_last: true}); d.on("later", {create: true}); d.all(["later"]).down();
search("x"); fl.snapshot().find({role: "button"}); fl.assert_clean(); console.log(await d.look());
for (const name of ["a", "b"]) { const r = {}; r.name = name; }
return found;`

func TestEveryShortFormPasses(t *testing.T) {
	tsc := compiler(t)
	report := checkScript(t, kitSurface(t), tsc, "js", everyForm, "buyer")
	if report.Verdict != Passed || len(report.Diagnostics)+len(report.Warnings) != 0 {
		t.Fatalf("%s %s: refused %+v, warned %+v", report.Verdict, report.Reason, report.Diagnostics, report.Warnings)
	}
}

type expected struct {
	name, lang, script, code, meant, says string
	accepted                              string // how the meant method's signature begins
	line                                  int
}

// wrongCalls are scripts the check refuses, and what it says of the first wrong line.
var wrongCalls = []expected{ //nolint:gochecknoglobals // a fixed table, also the warm checker's
	{name: "misspelled option", script: "d.look();\nd.tap(\"Item 3\", {expct: {visible: \"x\"}});", code: "TS2561", meant: "expect", line: 2},
	{name: "unknown method", script: "d.tapp(\"x\")", code: "TS2551", meant: "d.tap", accepted: "d.tap(", line: 1},
	{name: "unknown method with a near name", script: "d.lok()", code: "TS2551", meant: "d.look or d.device.lock", accepted: "d.look(", line: 1},
	{name: "unknown namespace", script: "const s = d.forward.status()", code: "TS2339", line: 1},
	{name: "renamed method", script: "d.tapLabel(\"x\")", code: "TS2339", meant: "d.tap", accepted: "d.tap(", line: 1},
	{name: "a removed namespace names its successor", script: "d.motion.start()", code: "TS2339", meant: "d.record", line: 1},
	{name: "unknown namespace method", script: "d.net.prob(\"x\")", code: "TS2551", meant: "d.net.probe", accepted: "d.net.probe(", line: 1},
	{name: "unknown helper", script: "fl.assert_cleen()", code: "TS2551", meant: "fl.assert_clean", line: 1},
	{name: "option of another method", script: "d.tap(\"x\", {timeout: 3})", code: "TS2353", line: 1},
	{name: "wrong argument shape", script: "d.test.flow({path: \"x.yaml\"})", code: "TS2353", line: 1},
	{name: "wrong literal", script: "d.device.appearance(\"blue\")", code: "TS2345", line: 1},
	{name: "wrong literal option", script: "d.look({only: \"button\"})", code: "TS2820", meant: "\"buttons\"", line: 1},
	{name: "wrong count", script: "d.autopsy(1, 2)", code: "TS2554", line: 1},
	{name: "device handle", script: "const b = d.on(\"buyer\");\nb.tap(\"x\", {nope: 1})", code: "TS2353", line: 2},
	{name: "unknown device", script: "d.on(\"byer\").tap(\"x\")", code: "TS2769", meant: "buyer", says: "not one of your devices (a-1, buyer)", line: 1},
	{name: "unknown device in a group", script: "d.all([d, \"byer\"]).tap(\"x\")", code: "TS2820", meant: "buyer", says: "not one of your devices (a-1, buyer)", line: 1},
	{name: "unknown device in a group's options", script: "d.all({devices: [\"byer\"]})", code: "TS2820", meant: "buyer", says: "not one of your devices", line: 1},
	{name: "unknown group method", script: "d.all().tapp(\"x\")", code: "TS2551", meant: "tap", line: 1},
	{name: "unknown group namespace method", script: "const g = d.all();\ng.frame.stepp()", code: "TS2551", meant: "step", line: 2},
	{name: "a device method no group has", script: "d.all().record({during: () => {}})", code: "TS2339", says: "g.members[i].record", line: 1},
	{name: "wrong group option", script: "const g = d.all([\"buyer\"]);\ng.tap(\"x\", {nope: 1})", code: "TS2353", line: 2},
	{name: "wrong option on a member", script: "d.all().members[0].tap(\"x\", {nope: 1})", code: "TS2353", line: 1},
	{name: "wrong option on a bound member", script: "const m = d.all().members; const g = d.all(); const one = g.members[1]; one.tap(\"x\", {nope: 1})", code: "TS2353", line: 1},
	{name: "a group's predicate wait", script: "d.all().wait(() => true)", code: "TS2345", line: 1},
	{name: "a read missing member", script: "return {device: d.device.status ? \"y\" : \"n\", status: d.status()}", code: "TS2339", line: 1},
	{name: "a missing member called in a try", script: "try { d.device.status() } catch (e) {}", code: "TS2339", line: 1},
	{name: "a missing member read in a try without catch", script: "try { d.device.status } finally { d.look() }", code: "TS2339", line: 1},
	{name: "a missing member read after a try", script: "try { d.look() } catch (e) {}\nd.device.status", code: "TS2339", line: 2},
	{name: "a missing member read in a catch", script: "try { d.look() } catch (e) { d.device.status }", code: "TS2339", line: 1},
	{name: "wrong wait option", script: "d.wait(\"x\", {gonee: true})", code: "TS2769", meant: "gone", line: 1},
	{name: "search", script: "search({namespac: \"net\"})", code: "TS2561", meant: "namespace", line: 1},
	{name: "syntax", script: "d.look();\nd.tap(\"x\";", code: "TS1005", line: 2},
	{name: "types in JavaScript", script: "const n: number = 1", code: "TS8010", line: 1},
	{name: "wrong call in TypeScript", lang: "ts", script: "const n: number = 1;\nd.tap(\"x\", {scrol: n})", code: "TS2561", meant: "scroll", line: 2},
	{name: "a UTF-16 column", script: "d.type(\"🙂🙂\", {intoo: \"x\"})", code: "TS2561", meant: "into", line: 1},
}

func TestWrongCallsRunNothing(t *testing.T) {
	tsc, surface := compiler(t), kitSurface(t)
	for _, tc := range wrongCalls {
		t.Run(tc.name, func(t *testing.T) {
			report := checkScript(t, surface, tsc, cmpOr(tc.lang, "js"), tc.script, "buyer")
			if report.Verdict != Refused || len(report.Diagnostics) == 0 {
				t.Fatalf("%s %s: refused %+v, warned %+v", report.Verdict, report.Reason, report.Diagnostics, report.Warnings)
			}
			got := report.Diagnostics[0]
			if got.Code != tc.code || got.Line != tc.line || got.DidYouMean != tc.meant && tc.meant != "" || !strings.Contains(got.Message, tc.says) ||
				!strings.HasPrefix(got.Accepted, tc.accepted) {
				t.Errorf("got %+v", got)
			}
		})
	}
}

func cmpOr(value, other string) string {
	if value == "" {
		return other
	}
	return value
}

// With one device or none the compiler prints the names instead of DeviceName: the refusal reads the same.
func TestAWrongNameReadsTheSameWithOneDeviceOrNone(t *testing.T) {
	tsc, surface := compiler(t), kitSurface(t)
	for _, script := range []string{
		`d.on("other").look()`, `d.on({name: "other"}).look()`, `d.all(["other"])`, `d.all([d, "other"])`, `d.all({devices: ["other"]})`,
	} {
		for _, run := range []struct {
			device, listed string
			devices        []string
		}{{"pdev", "(pdev)", []string{"pdev"}}, {"", "(none yet)", []string{}}} {
			if run.device == "" && strings.Contains(script, "{") {
				continue // the compiler points at the options, not at the name
			}
			report := Check(t.Context(), &Request{Script: script, Lang: "js", Device: run.device, Devices: &run.devices}, surface, tsc)
			if report.Verdict != Refused || len(report.Diagnostics) != 1 ||
				!strings.HasPrefix(report.Diagnostics[0].Message, `"other" is not one of your devices `+run.listed) {
				t.Errorf("%s as %q: %s %+v %+v", script, run.device, report.Verdict, report.Diagnostics, report.Warnings)
			}
		}
	}
	// a literal that is no name, or one in a place that takes no name, keeps the compiler's words
	for _, script := range []string{`d.on("pdev", "extra")`, `d.all(["Not A Name!"])`, `d.all([d]).look({only: "other"})`} {
		report := checkScript(t, surface, tsc, "js", script, "pdev")
		if report.Verdict != Refused {
			t.Errorf("%s: %s %+v", script, report.Verdict, report.Warnings)
		}
		for _, found := range report.Diagnostics {
			if strings.Contains(found.Message, "is not one of your devices") {
				t.Errorf("%s: %s", script, found.Message)
			}
		}
	}
}

// otherFindings are scripts the check lets run with a warning.
var otherFindings = []expected{ //nolint:gochecknoglobals // a fixed table, also the warm checker's
	{name: "a widened literal", script: "for (const s of [\"js\", \"native\"]) d.logs({source: s})"},
	{name: "a widened argument", script: "let style = \"dark\"; d.device.appearance(style)"},
	{name: "a reply field", script: "return d.look().nothing"},
	{name: "an undeclared name", script: "return missing"},
	{name: "a user's own call", script: "function f(a) { return a } f(1, 2)"},
	{name: "a user's own object", lang: "ts", script: "const o: {a: number} = {a: 1, b: 2}"},
	{name: "a statement in a callback", script: "d.record({target: \"x\", during: () => { const n = {a: 1}; n.b.c = 2; }})"},
	{name: "a member probed in a try", script: "let has = true; try { has = !!d.device.status } catch { has = false }\nreturn has"},
	{name: "a member read deep in a try", script: "try { if (d.look()) { [1].forEach(() => d.nothing) } } catch (e) { return e.message }"},
	{name: "a computed list of devices", script: "const names = d.device.list().devices.map(r => r.device); d.all(names).look()"},
	{name: "a probed helper", script: "const h = fl.help?.(\"run\"); return typeof fl.nothing"},
	{name: "a computed device name", script: "for (const i of [1, 2]) d.on(`b${i}`).look()"},
}

// What a script does with replies and plain values is its own: it runs, and the finding is a warning.
func TestOtherFindingsOnlyWarn(t *testing.T) {
	tsc, surface := compiler(t), kitSurface(t)
	for _, tc := range otherFindings {
		t.Run(tc.name, func(t *testing.T) {
			report := checkScript(t, surface, tsc, cmpOr(tc.lang, "js"), tc.script, "buyer")
			if report.Verdict != Passed {
				t.Fatalf("%s %s: refused %+v", report.Verdict, report.Reason, report.Diagnostics)
			}
		})
	}
}

// The compiler quotes only the script: it can open neither a file the script names nor that folder's package.json.
func TestTheCompilerReadsOnlyItsOwnFiles(t *testing.T) {
	tsc, surface := compiler(t), kitSurface(t)
	secret := t.TempDir()
	for name, content := range map[string]string{
		"package.json":    `{"name": "marker-one", "types": "marker-two.d.ts"}`,
		"marker-two.d.ts": "export declare const markerThree: number;",
	} {
		if err := os.WriteFile(filepath.Join(secret, name), []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	script := fmt.Sprintf("/// <reference path=%q />\nconst a = await import(%q); a.x;\n/** @type {import(\"/etc/hostname\").X} */ let b;",
		filepath.Join(secret, "marker-two.d.ts"), secret)
	report := checkScript(t, surface, tsc, "js", script)
	if report.Verdict == Unavailable {
		t.Fatal(report.Reason)
	}
	for _, found := range slices.Concat(report.Diagnostics, report.Warnings) {
		if strings.Contains(found.Message, "markerThree") || strings.Contains(found.Message, "marker-one") {
			t.Errorf("the compiler quoted a file it was not given: %s", found.Message)
		}
	}
}

// The jail grants two folders and nothing else.
func TestTheJailDeniesOtherFiles(t *testing.T) {
	granted := t.TempDir()
	inside := filepath.Join(granted, "inside")
	if err := os.WriteFile(inside, []byte("inside"), 0o600); err != nil {
		t.Fatal(err)
	}
	self, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	read := func(path string) (string, error) {
		// /usr stands for the compiler's folder: cat and its libraries run from it
		out, runErr := exec.CommandContext(t.Context(), self, jailArgument, "/usr", granted, "/usr/bin/cat", path).CombinedOutput() //nolint:gosec // fixed
		return string(out), runErr
	}
	if out, runErr := read(inside); runErr != nil || !strings.Contains(out, "inside") {
		t.Fatalf("the check folder: %q %v", out, runErr)
	}
	if out, runErr := read("/etc/hostname"); runErr == nil || !strings.Contains(out, "ermission denied") {
		t.Fatalf("a file outside both folders: %q %v", out, runErr)
	}
}

// A check folder that is a link is refused, not followed: the jail grants a folder by what the name is, never by where a link
// at the name points.
func TestTheJailRefusesALinkedFolder(t *testing.T) {
	elsewhere := t.TempDir()
	if err := os.WriteFile(filepath.Join(elsewhere, "secret"), []byte("secret"), 0o600); err != nil {
		t.Fatal(err)
	}
	link := filepath.Join(t.TempDir(), "check")
	if err := os.Symlink(elsewhere, link); err != nil {
		t.Fatal(err)
	}
	self, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	out, runErr := exec.CommandContext(t.Context(), self, jailArgument, "/usr", link, "/usr/bin/cat", filepath.Join(link, "secret")).CombinedOutput() //nolint:gosec // fixed
	if runErr == nil || strings.Contains(string(out), "secret\n") || strings.HasPrefix(string(out), "secret") {
		t.Fatalf("the jail followed a linked check folder: %q %v", out, runErr)
	}
}

// Run, the production path, applies the jail: a stand-in compiler pinned like the real one is refused everything the jail
// refuses. Without p.Self and p.Jail in Run's argv this fails.
func TestRunJailsTheCompiler(t *testing.T) {
	folder := filepath.Join(t.TempDir(), "frostline-tsc")
	probe := filepath.Join(folder, "tsc")
	build := exec.CommandContext(t.Context(), "go", "build", "-o", probe, "./testdata/jailprobe") //nolint:gosec // fixed words
	build.Env = append(os.Environ(), "CGO_ENABLED=0")
	if out, err := build.CombinedOutput(); err != nil {
		t.Fatalf("build the probe: %v: %s", err, out)
	}
	built, err := os.ReadFile(probe) //nolint:gosec // the probe just built
	if err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(folder+".sha256", fmt.Appendf(nil, "%x\n", sha256.Sum256(built)), 0o600); err != nil {
		t.Fatal(err)
	}
	self, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	stages := &Stages{}
	out, status, err := (&Pinned{Folder: folder, Self: self, Jail: jailArgument, Unscoped: true}).Run(WithStages(t.Context(), stages), t.TempDir(), []string{})
	if err != nil || status != 0 {
		t.Fatalf("status %d: %v: %s", status, err, out)
	}
	if ms := stages.MS(); len(ms) != 2 || ms["pin"] <= 0 || ms["compiler"] <= 0 {
		t.Errorf("the run's stages: %v, want pin and compiler", ms)
	}
	want := []string{"file: open /etc/hostname: permission denied", "udp socket: operation not permitted", "unix socket: operation not permitted"}
	if abi, _, errno := unix.Syscall(unix.SYS_LANDLOCK_CREATE_RULESET, 0, 0, unix.LANDLOCK_CREATE_RULESET_VERSION); errno == 0 && abi >= 6 {
		want = append(want, "signal: operation not permitted")
	}
	for _, line := range want {
		if !strings.Contains(string(out), line+"\n") {
			t.Errorf("no %q in:\n%s", line, out)
		}
	}
}

func TestAChangedCompilerDoesNotRun(t *testing.T) {
	folder := filepath.Join(t.TempDir(), "frostline-tsc")
	if err := os.MkdirAll(folder, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(folder, "tsc"), []byte("#!/bin/sh\n"), 0o700); err != nil { //nolint:gosec // a fake compiler
		t.Fatal(err)
	}
	if err := os.WriteFile(folder+".sha256", []byte(strings.Repeat("0", 64)+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	_, _, err := (&Pinned{Folder: folder, Self: "/nonexistent", Jail: jailArgument, Unscoped: true}).Run(t.Context(), t.TempDir(), []string{})
	if err == nil || !strings.Contains(err.Error(), "pin") {
		t.Fatalf("err = %v", err)
	}
}

// d.on gives each event's handler its own payload type, and a misspelt event is refused before the run.
func TestEachEventHandlerGetsItsOwnPayloadType(t *testing.T) {
	tsc, surface := compiler(t), kitSurface(t)
	for script, refused := range map[string]bool{
		`d.when("alert", e => { e.tap(e.alert.actions[0].label); console.log(e.alert.title) })`: false,
		`d.when("log", e => console.log(e.source, e.line), {source: "native", grep: "boom"})`:   false,
		`d.when("crash", e => console.log(e.app_alive, e.code)).off()`:                          false,
		`d.when({event: "screen", handler: e => console.log(e.call), once: true})`:              false,
		`d.when("alret", e => {})`:              true,
		`d.when("alert", e => {}, {grep: "x"})`: true,
		`d.when("buyer")`:                       true,
	} {
		report := checkScript(t, surface, tsc, "js", script, "pdev")
		if (report.Verdict == Refused) != refused {
			t.Errorf("%s: %s %+v", script, report.Verdict, report.Diagnostics)
		}
	}
	// a field another event has is a finding: a screen event has no alert
	if report := checkScript(t, surface, tsc, "js", `d.when("screen", e => console.log(e.alert.title))`, "pdev"); len(report.Warnings)+len(report.Diagnostics) == 0 {
		t.Errorf("e.alert on a screen event: no finding")
	}
}

// The agent-facing examples for events and gestures pass the check as written.
func TestTheEventAndGestureExamplesCheck(t *testing.T) {
	tsc, surface := compiler(t), kitSurface(t)
	examples := os.DirFS(filepath.Join("..", "..", "..", "stack", "tools", "examples", "run"))
	for _, name := range []string{"allow-prompts.js", "report-a-crash.js", "pinch-rotate-swipe.js", "box-reads.js", "launch-options.js", "report-and-remove.js"} {
		script, err := fs.ReadFile(examples, name)
		if err != nil {
			t.Fatal(err)
		}
		if report := checkScript(t, surface, tsc, "js", string(script), "pdev"); report.Verdict == Refused || len(report.Warnings) != 0 {
			t.Errorf("%s: %s %+v %+v", name, report.Verdict, report.Diagnostics, report.Warnings)
		}
	}
}

// The compiler is opened through pinfile, which hashes a compiler root alone can change once per process: this test's own
// compiler is the test user's, so each run hashes it, and a pin reached through a link is refused (os.ReadFile followed it).
func TestTheCompilerIsCheckedThroughItsPinFile(t *testing.T) {
	folder := filepath.Join(t.TempDir(), "frostline-tsc")
	if err := os.MkdirAll(folder, 0o700); err != nil {
		t.Fatal(err)
	}
	body := []byte("#!/bin/sh\n")
	if err := os.WriteFile(filepath.Join(folder, "tsc"), body, 0o700); err != nil { //nolint:gosec // a fake compiler
		t.Fatal(err)
	}
	pin := filepath.Join(t.TempDir(), "elsewhere.sha256")
	if err := os.WriteFile(pin, fmt.Appendf(nil, "%x\n", sha256.Sum256(body)), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(pin, folder+".sha256"); err != nil {
		t.Fatal(err)
	}
	pinned := &Pinned{Folder: folder, Self: "/nonexistent", Jail: jailArgument, Unscoped: true}
	if _, _, err := pinned.Run(t.Context(), t.TempDir(), []string{}); err == nil || !errors.Is(err, errPin) {
		t.Fatalf("a linked pin: err = %v", err)
	}
	if err := os.Remove(folder + ".sha256"); err != nil {
		t.Fatal(err)
	}
	if err := os.Rename(pin, folder+".sha256"); err != nil {
		t.Fatal(err)
	}
	base := pinfile.Hashes()
	for range 2 {
		file, err := pinned.verified()
		if err != nil {
			t.Fatal(err)
		}
		_ = file.Close()
	}
	if got := pinfile.Hashes() - base; got != 2 {
		t.Fatalf("two checks with the user's own compiler hashed it %d times, want 2", got)
	}
}

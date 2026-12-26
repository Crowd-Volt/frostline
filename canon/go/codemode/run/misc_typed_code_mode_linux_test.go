//go:build linux

package run

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"frostline/codemode/runjson"
	"frostline/codemode/runverbs"
)

// test_typed_code_mode.py's typed d.* calls against the Go broker: each catalog method's route, scope and argument checks.

type typedBox struct {
	t      *testing.T
	caller *fakeCaller
	reply  func([]string) jsonValue
	root   string
}

func newTypedBox(t *testing.T) *typedBox {
	t.Helper()
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("XDG_STATE_HOME", root)
	t.Setenv("FROSTLINE_SERVE_SPOOL", filepath.Join(root, "spool"))
	t.Setenv("FROSTLINE_SERVE_HOME", filepath.Join(root, "conf"))
	t.Setenv("FROSTLINE_SESSION", "")
	box := &typedBox{t: t, root: root}
	box.reply = func([]string) jsonValue {
		return runjson.Object{"ok": true, "state": "ready", "devices": []any{runjson.Object{"device": "d2"}, runjson.Object{"device": "d3"}}}
	}
	box.caller = &fakeCaller{reply: func(argv []string) jsonValue { return box.reply(argv) }}
	return box
}

// broker is a run on device as a token of scope, pinned to d2 unless pinned is false.
func (x *typedBox) broker(scopes []any, device string, pinned bool) *Broker {
	x.t.Helper()
	devices := []any{}
	if pinned {
		devices = []any{"d2"}
	}
	token := runjson.Object{"scopes": scopes, "devices": devices, "name": "fixture", "hash": strings.Repeat("f", 64)}
	b, err := NewBroker(&BrokerOptions{Caller: x.caller, RunID: "typed", Device: device, Token: token, State: x.root})
	if err != nil {
		x.t.Fatal(err)
	}
	return b
}

func (x *typedBox) as(scope string) *Broker { return x.broker([]any{scope}, "d2", true) }

func (x *typedBox) unpinned(scope string) *Broker { return x.broker([]any{scope}, "d2", false) }

// call is d.<path>(options) through the broker's device envelope.
func (x *typedBox) call(b *Broker, path string, options runjson.Object) runjson.Object {
	x.t.Helper()
	if options == nil {
		options = runjson.Object{}
	}
	return b.HandleValue(context.Background(), runjson.Object{"op": "device", "args": runjson.Object{"path": path, "options": options}})
}

func (x *typedBox) calls() int { return len(x.caller.made()) }

// area is the pinned fixture token's area under the serve spool.
func (x *typedBox) area() string {
	return filepath.Join(x.root, "spool", "fixture-"+strings.Repeat("f", 12))
}

// words is the last call's words past --json --device d2.
func (x *typedBox) words() []string {
	x.t.Helper()
	last := x.last()
	if len(last) < 3 || !slices.Equal(last[:3], []string{"--json", "--device", "d2"}) {
		x.t.Fatalf("last call %q is not a --json call on d2", last)
	}
	return last[3:]
}

// refused fails unless out is a refusal of kind that made no call (calls is the count before it).
func (x *typedBox) refused(out runjson.Object, kind string, calls int) {
	x.t.Helper()
	if out["ok"] != false || out["error"] != kind {
		x.t.Errorf("want a %s refusal: %s", kind, runjson.Encode(out))
	}
	if x.calls() != calls {
		x.t.Errorf("a %s refusal reached the device: %q", kind, x.caller.made()[calls:])
	}
}

func (x *typedBox) last() []string {
	made := x.caller.made()
	if len(made) == 0 {
		return nil
	}
	return made[len(made)-1]
}

func TestNetStatusReadsTheSelectedDeviceOnly(t *testing.T) {
	x := newTypedBox(t)
	x.reply = func([]string) jsonValue {
		return runjson.Object{"ok": true, "forwards": []any{runjson.Object{"id": "8081"}}, "address": "127.100.0.1"}
	}
	out := x.call(x.as("drive"), "net.status", nil)
	if forwards, _ := out["forwards"].([]any); len(forwards) != 1 || !slices.Equal(x.words(), []string{"net", "status"}) {
		t.Fatalf("net.status: %s via %q", runjson.Encode(out), x.last())
	}
	x.refused(x.call(x.as("install"), "net.status", nil), "scope", 1)
}

// The CLI's flow, net probe, autopsy and snapshot list are for the drive scope; Code Mode matches them, and a token without it is
// refused with what it needs, what it holds and the command that would work.
func TestAMemberDrivesNetProbeAutopsyAndStateListOnTheirOwnDevice(t *testing.T) {
	x := newTypedBox(t)
	x.reply = func([]string) jsonValue { return runjson.Object{"ok": true, "redacted": true} }
	for _, c := range []struct {
		options runjson.Object
		path    string
	}{
		{nil, "autopsy"}, {runjson.Object{"url": "https://example.test"}, "net.probe"}, {nil, "state.list"}, {nil, "net.status"},
	} {
		before := x.calls()
		if out := x.call(x.as("drive"), c.path, c.options); out["ok"] != true || x.calls() != before+1 {
			t.Errorf("%s as drive: %s, %d calls", c.path, runjson.Encode(out), x.calls()-before)
		}
		before = x.calls()
		denied := x.call(x.as("install"), c.path, c.options)
		x.refused(denied, "scope", before)
		if message, hint := runjson.Text(denied["message"]), runjson.Text(denied["hint"]); !strings.Contains(message, "requires drive permission. This token holds install.") ||
			denied["next"] != "frostline token create --help" || !strings.Contains(hint, "--scope install,drive") || strings.Contains(hint, "box admin") {
			t.Errorf("%s as install: %s", c.path, runjson.Encode(denied))
		}
	}
}

// flow without drive and with an absolute path says the scope, not that the path is outside the script folder.
func TestAScopeRefusalComesBeforeABadArgument(t *testing.T) {
	x := newTypedBox(t)
	denied := x.call(x.as("install"), "test.flow", runjson.Object{"file": "/tmp/x.yaml"})
	x.refused(denied, "scope", 0)
	if !strings.Contains(runjson.Text(denied["message"]), "flow requires drive permission") {
		t.Fatalf("%s", runjson.Encode(denied))
	}
}

func TestDownReportsPartialCleanupThroughTheBroker(t *testing.T) {
	x := newTypedBox(t)
	remaining := []any{runjson.Object{"kind": "runtime-processes", "count": 1}, runjson.Object{"kind": "private-mounts"}}
	x.reply = func([]string) jsonValue {
		return runjson.Object{"ok": false, "error": "cleanup-failed", "teardown": "partial", "remaining_resources": runjson.Clone(remaining)}
	}
	b := x.as("drive")
	out := x.call(b, "down", nil)
	want := string(runjson.Encode(remaining))
	if out["teardown"] != "partial" || string(runjson.Encode(out["remaining_resources"])) != want {
		t.Fatalf("down: %s", runjson.Encode(out))
	}
	failed := b.Outcome().FirstFailed
	if failed["teardown"] != "partial" || string(runjson.Encode(failed["remaining_resources"])) != want {
		t.Fatalf("first failure: %s", runjson.Encode(failed))
	}
}

func TestEveryNamespaceMethodHasABoundedRoute(t *testing.T) {
	x := newTypedBox(t)
	area := x.area()
	stageFile(t, filepath.Join(area, "input", "check.yaml"))
	for _, c := range []struct {
		path, scope string
		options     runjson.Object
		want        []string
	}{
		{"frame.freeze", "admin", runjson.Object{"hz": 60}, []string{"frame", "--hz=60", "freeze"}},
		{"frame.step", "admin", runjson.Object{"count": 2}, []string{"frame", "step", "2"}},
		{"frame.resume", "admin", nil, []string{"frame", "resume"}},
		{"frame.status", "admin", nil, []string{"frame", "status"}},
		{"net.probe", "drive", runjson.Object{"url": "https://example.test"}, []string{"net", "probe", "https://example.test"}},
		{"state.save", "admin", runjson.Object{"name": "one", "app": "Demo", "replace": true}, []string{"state", "save", "--app=Demo", "--replace", "one"}},
		{"state.restore", "admin", runjson.Object{"name": "one"}, []string{"state", "restore", "one"}},
		{"state.list", "drive", nil, []string{"state", "list"}},
		{"state.rm", "admin", runjson.Object{"name": "one"}, []string{"state", "rm", "one"}},
		{"state.clear", "install", runjson.Object{"app": "Demo"}, []string{"state", "clear", "Demo"}},
		{"state.push", "install", runjson.Object{"app": "Demo", "source": "input/a"}, []string{"state", "push", "Demo", filepath.Join(area, "input", "a")}},
		{"device.rotate", "drive", runjson.Object{"orientation": "portrait"}, []string{"device", "rotate", "portrait"}},
		{"device.appearance", "drive", runjson.Object{"style": "dark"}, []string{"device", "appearance", "dark"}},
		{"device.openUrl", "drive", runjson.Object{"url": "demo:settings"}, []string{"device", "open-url", "demo:settings"}},
		{"device.list", "drive", nil, []string{"device", "list"}},
		{"device.list", "drive", runjson.Object{"all": true}, []string{"device", "list", "--all"}},
		{"test.xctest", "admin", runjson.Object{"project": "input/Demo", "timeout": 30}, []string{"test", "xctest", "--deadline=30", filepath.Join(area, "input", "Demo")}},
		{"test.flow", "drive", runjson.Object{"file": "input/check.yaml"},
			[]string{"test", "flow", "--output=" + filepath.Join(area, "out", ".code", "_none", "typed-1"), filepath.Join(area, "input", "check.yaml")}},
	} {
		before := x.calls()
		out := x.call(x.as(c.scope), c.path, c.options)
		if out["ok"] != true || x.calls() != before+1 || !slices.Equal(x.words(), c.want) {
			t.Errorf("%s %v: %s via %q, want %q", c.path, c.options, runjson.Encode(out), x.caller.made()[before:], c.want)
		}
		if devices, _ := out["devices"].([]any); c.path == "device.list" && string(runjson.Encode(devices)) != `[{"device":"d2"}]` {
			t.Errorf("a pinned token's device list names another device: %s", runjson.Encode(out))
		}
		wrong := "install"
		if c.scope != "drive" {
			wrong = "drive"
		}
		x.refused(x.call(x.as(wrong), c.path, c.options), "scope", before+1)
	}
	before := x.calls()
	for _, path := range []string{"net.record", "net.replay"} { // deleted: no kit serves a network tape
		for _, scope := range []string{"drive", "admin"} {
			x.refused(x.call(x.as(scope), path, runjson.Object{"name": "fixture"}), "usage", before)
		}
	}
	if out := x.call(x.as("drive"), "artifacts.list", nil); out["ok"] != true || string(runjson.Encode(out["artifacts"])) != "[]" {
		t.Errorf("artifacts.list: %s", runjson.Encode(out))
	}
	if x.calls() != before {
		t.Errorf("artifacts.list called the device: %q", x.caller.made()[before:])
	}
}

// The reads a person runs on their box (codemode-parity A1): a scope that may, one that may not, the options and the CLI words.
func TestBoxReadsAreMethodsWithTheirCLIScope(t *testing.T) {
	x := newTypedBox(t)
	for _, c := range []struct {
		path, may, mayNot string
		options           runjson.Object
		want              []string
	}{
		{"app.list", "install", "", nil, []string{"app", "list"}},
		{"device.types", "drive", "install", nil, []string{"device", "types"}},
		{"version", "drive", "", nil, []string{"version"}},
		{"doctor", "drive", "install", nil, []string{"doctor"}},
		{"doctor", "drive", "install", runjson.Object{"requires": "push,keychain"}, []string{"doctor", "--requires=push,keychain"}},
		{"frame.stats", "drive", "install", runjson.Object{"seconds": 2}, []string{"frame", "stats", "--seconds=2"}},
		{"run.list", "drive", "install", runjson.Object{"limit": 5}, []string{"run", "list", "--limit=5"}},
	} {
		before := x.calls()
		out := x.call(x.unpinned(c.may), c.path, c.options)
		// run list's limit is the broker's own: it reads more and keeps the caller's count
		noLimit := func(word string) bool { return strings.HasPrefix(word, "--limit=") }
		if out["ok"] != true || x.calls() != before+1 || !slices.Equal(slices.DeleteFunc(x.words(), noLimit), slices.DeleteFunc(slices.Clone(c.want), noLimit)) {
			t.Errorf("%s %v: %s via %q, want %q", c.path, c.options, runjson.Encode(out), x.caller.made()[before:], c.want)
		}
		if c.mayNot != "" {
			x.refused(x.call(x.unpinned(c.mayNot), c.path, c.options), "scope", before+1)
		}
	}
	// a run with no token reads its own session's last run, never a named one
	x.reply = func([]string) jsonValue { return runjson.Object{"ok": true, "found_by": "this device's last session"} }
	member, err := NewBroker(&BrokerOptions{Caller: x.caller, RunID: "typed", Device: "d2", State: x.root})
	if err != nil {
		t.Fatal(err)
	}
	if out := x.call(member, "run.show", nil); out["ok"] != true || !slices.Equal(x.words(), []string{"run", "show"}) {
		t.Errorf("run.show: %s via %q", runjson.Encode(out), x.last())
	}
	before := x.calls()
	x.refused(x.call(member, "run.show", runjson.Object{"name": "last"}), "permission", before)
	// a token reads only its own device's runs: none here
	x.reply = func(argv []string) jsonValue { return runjson.Object{"ok": false, "error": "not-found"} }
	if out := x.call(x.as("drive"), "run.show", runjson.Object{"name": "last"}); out["error"] != "not-found" {
		t.Errorf("a token's run.show last: %s", runjson.Encode(out))
	}
	before = x.calls()
	bad := x.call(x.as("drive"), "frame.stats", runjson.Object{"seconds": "5s"})
	x.refused(bad, "usage", before)
	if !strings.Contains(runjson.Text(bad["message"]), "d.frame.stats(options?: { seconds?: number })") {
		t.Errorf("frame.stats seconds 5s: %s", runjson.Encode(bad))
	}
}

// codemode-parity A2: d.up's launch options reach the CLI for a drive token; an admin-only one is refused, as serve refuses it.
func TestADirectMethodTakesItsCatalogOptionsWithTheirScope(t *testing.T) {
	x := newTypedBox(t)
	out := x.call(x.as("drive"), "up", runjson.Object{"app": "demo", "deviceType": "iphone-16", "timezone": "Asia/Kathmandu", "appArgs": []any{"-Flag"}})
	if want := []string{"up", "--app-arg=-Flag", "--device-type=iphone-16", "--timezone=Asia/Kathmandu", "demo"}; out["ok"] != true || !slices.Equal(x.words(), want) {
		t.Fatalf("up: %s via %q", runjson.Encode(out), x.last())
	}
	x.refused(x.call(x.as("drive"), "up", runjson.Object{"app": "demo", "from": "snapshot"}), "scope", 1)
	secret := x.call(x.as("drive"), "up", runjson.Object{"app": "demo", "secrets": "vault.json"})
	x.refused(secret, "usage", 1)
	if !strings.Contains(runjson.Text(secret["message"]), "d.up refused secrets (CLI only: secret values must never pass through agent-written code") {
		t.Errorf("secrets: %s", runjson.Encode(secret))
	}
	bad := x.call(x.as("drive"), "down", runjson.Object{"timeout": "soon"})
	x.refused(bad, "usage", 1)
	if !strings.Contains(runjson.Text(bad["message"]), "d.down(options: { wait?: boolean; timeout?: number })") {
		t.Errorf("down timeout soon: %s", runjson.Encode(bad))
	}
	// a pinned admin token's d.up({from}) never reaches the CLI, whatever its scopes say
	for _, scopes := range [][]any{{"admin"}, {"admin", "drive"}} {
		x.refused(x.call(x.broker(scopes, "d2", true), "up", runjson.Object{"app": "demo", "from": "snap"}), "scope", 1)
	}
}

func TestAnActionNamesTheConditionsItChecks(t *testing.T) {
	x := newTypedBox(t)
	out := x.call(x.as("drive"), "type", runjson.Object{"text": "hi", "expect": runjson.Object{"gone": "Sign in"}})
	x.refused(out, "usage", 0)
	if !strings.Contains(runjson.Text(out["message"]), "type takes expect {visible, timeout}; for gone call d.expect({gone}) after it") {
		t.Fatalf("%s", runjson.Encode(out))
	}
}

// codemode-parity B1: d.app.remove names an added app only; d.report writes into the caller's out/.
func TestAppRemoveAndReportTakeTheirCLIScopeAndTheCallersArea(t *testing.T) {
	x := newTypedBox(t)
	if out := x.call(x.as("install"), "app.remove", runjson.Object{"name": "demo"}); out["ok"] != true || !slices.Equal(x.words(), []string{"app", "remove", "demo"}) {
		t.Fatalf("app.remove: %s via %q", runjson.Encode(out), x.last())
	}
	x.refused(x.call(x.as("drive"), "app.remove", runjson.Object{"name": "demo"}), "scope", 1)
	x.refused(x.call(x.as("observe"), "report", nil), "scope", 1)
	for _, name := range []string{"../other/demo", "input/apps/Demo.app"} { // never a file of the caller's area
		x.refused(x.call(x.as("install"), "app.remove", runjson.Object{"name": name}), "usage", 1)
	}
	// a name is passed as written, never as a file of the caller's area
	if out := x.call(x.as("install"), "app.remove", runjson.Object{"name": "out/demo.app"}); out["ok"] != true || !slices.Equal(x.words(), []string{"app", "remove", "out/demo.app"}) {
		t.Fatalf("app.remove out/demo.app: %s via %q", runjson.Encode(out), x.last())
	}
	for _, flag := range []string{"out", "run", "redact"} {
		// each is CLI only, and the refusal says why (the broker picks out/, custody keeps a run to its session)
		denied := x.call(x.unpinned("drive"), "report", runjson.Object{flag: "x"})
		x.refused(denied, "usage", 2)
		if !strings.Contains(runjson.Text(denied["message"]), "CLI only: ") {
			t.Errorf("report %s: %s", flag, runjson.Encode(denied))
		}
	}
	for _, path := range []string{"report", "doctor", "device.types"} {
		// serve refuses these for any device-pinned token: they reach past its device
		for _, scope := range []string{"drive", "admin"} {
			denied := x.call(x.as(scope), path, nil)
			x.refused(denied, "scope", 2)
			if !strings.Contains(runjson.Text(denied["message"]), "pinned to a device") {
				t.Errorf("%s as pinned %s: %s", path, scope, runjson.Encode(denied))
			}
		}
	}
	x.reply = func(argv []string) jsonValue {
		var out string
		for _, word := range argv {
			if v, ok := strings.CutPrefix(word, "--out="); ok {
				out = v
			}
		}
		if err := os.MkdirAll(out, 0o700); err != nil {
			t.Error(err)
		}
		if err := os.WriteFile(filepath.Join(out, "report.tar.gz"), []byte("bundle"), 0o600); err != nil {
			t.Error(err)
		}
		return runjson.Object{"ok": true, "session": "s1", "size_mb": 0.01, "screenshots": 2, "ips": 0,
			"summary": []any{"  bundle   " + out + "/report.tar.gz"}}
	}
	out := x.call(x.unpinned("drive"), "report", runjson.Object{"maxMb": 10, "shots": 2})
	if out["ok"] != true || strings.Contains(string(runjson.Encode(out)), x.root) { // SEC-2780 F2: no host path in the reply
		t.Fatalf("report: %s", runjson.Encode(out))
	}
	if artifact, _ := out["artifact"].(runjson.Object); artifact == nil || artifact["kind"] != "report" {
		t.Errorf("report artifact: %s", runjson.Encode(out))
	}
	words := x.words()
	if len(words) != 4 || !slices.Equal(words[:3], []string{"report", "--max-mb=10", "--shots=2"}) || !strings.HasPrefix(words[3], "--out="+x.root) {
		t.Errorf("report words %q", words)
	}
}

// SEC-2758 O5: each contains probe answers one bit of a page; a run has 64, and a probe without contains is not counted.
func TestARunMakesAtMost64ProbesWithContains(t *testing.T) {
	x := newTypedBox(t)
	x.reply = func([]string) jsonValue { return runjson.Object{"ok": true, "status": 200, "contains_matched": false} }
	b := x.as("drive")
	for n := range maxContainsProbes {
		if out := x.call(b, "net.probe", runjson.Object{"url": "https://e.test/", "contains": "ready"}); out["ok"] != true {
			t.Fatalf("probe %d: %s", n, runjson.Encode(out))
		}
	}
	if out := x.call(b, "net.probe", runjson.Object{"url": "https://e.test/"}); out["ok"] != true {
		t.Fatalf("a probe without contains: %s", runjson.Encode(out))
	}
	before := x.calls()
	over := x.call(b, "net.probe", runjson.Object{"url": "https://e.test/", "contains": "ready"})
	x.refused(over, "budget", before)
	if !strings.Contains(runjson.Text(over["message"]), "at most 64 net probe calls with contains") || maxContainsProbes != 64 {
		t.Fatalf("over: %s", runjson.Encode(over))
	}
}

// A machine check that found something answers ok with its checks: each failed one names its fix.
func TestDoctorFindingsAreItsAnswer(t *testing.T) {
	x := newTypedBox(t)
	check := runjson.Object{"name": "disk", "status": "fail", "saw": "3 GB free", "fix": "frostline gc --dry-run"}
	x.reply = func([]string) jsonValue {
		return runjson.Object{"ok": false, "error": "device-failed", "message": "the doctor report has findings", "status": "fail",
			"checks": []any{runjson.Clone(check)}, "cmd": "doctor"}
	}
	out := x.call(x.unpinned("drive"), "doctor", nil)
	if out["ok"] != true || out["status"] != "fail" || !bytes.Equal(runjson.Encode(out["checks"]), runjson.Encode([]any{check})) {
		t.Fatalf("doctor findings: %s", runjson.Encode(out))
	}
	x.reply = func([]string) jsonValue {
		return runjson.Object{"ok": false, "error": "unsupported", "mode": "requires", "cmd": "doctor", "message": "push is unsupported here",
			"unsupported": []any{"push"}, "capabilities": []any{runjson.Object{"name": "push", "title": "Push", "status": "unsupported"}}}
	}
	refused := x.call(x.unpinned("drive"), "doctor", runjson.Object{"requires": "push"})
	if refused["ok"] != false || refused["error"] != "unsupported" || refused["message"] != "push is unsupported here" {
		t.Fatalf("doctor requires push: %s", runjson.Encode(refused))
	}
}

func TestExpectKeepsTheRequestedScreenDiagnostics(t *testing.T) {
	x := newTypedBox(t)
	screen := runjson.Object{"labels": []any{"Home"}, "diff": runjson.Object{"added": []any{}, "removed": []any{}, "changed": []any{}}}
	x.reply = func([]string) jsonValue {
		return runjson.Object{"ok": false, "error": "expectation", "first_unmet": "visible 'Done'", "screen": runjson.Clone(screen), "tree": "/private/screen.json"}
	}
	b := x.as("drive")
	out := x.call(b, "expect", runjson.Object{"visible": "Done"})
	if out["first_unmet"] != "visible 'Done'" || !bytes.Equal(runjson.Encode(out["screen"]), runjson.Encode(screen)) || out["tree"] != nil {
		t.Fatalf("expect: %s", runjson.Encode(out))
	}
	// an unmet expectation is the script's to catch: the run goes on
	if failed := b.Outcome().FirstFailed; failed != nil {
		t.Errorf("an unmet expectation ended the run: %s", runjson.Encode(failed))
	}
	b.mu.Lock()
	kept := make([]string, 0, len(b.failures))
	for _, failure := range b.failures {
		kept = append(kept, string(runjson.Encode(failure["screen"])))
	}
	b.mu.Unlock()
	if !slices.Equal(kept, []string{string(runjson.Encode(screen))}) {
		t.Errorf("failures keep screens %q", kept)
	}
}

func TestTapTypeGesturesAndValidation(t *testing.T) {
	x := newTypedBox(t)
	b := x.as("drive")
	if out := x.call(b, "tap", runjson.Object{"target": "Go", "count": 2, "holdMs": 500, "expect": runjson.Object{"visible": "Next", "timeout": 2}}); out["ok"] != true {
		t.Fatalf("tap: %s", runjson.Encode(out))
	}
	made := x.caller.made()
	if len(made) != 2 || !slices.Equal(made[0][3:], []string{"tap", "--hold-ms", "500", "--", "Go"}) ||
		!slices.Equal(made[1][3:], []string{"tap", "--expect-timeout=2s", "--expect-visible=Next", "--hold-ms", "500", "--", "Go"}) {
		t.Fatalf("a double tap with expect: %q", made)
	}
	if out := x.call(b, "type", runjson.Object{"text": "hello", "into": "Name", "clear": true, "submit": true}); out["ok"] != true ||
		!slices.Equal(x.words(), []string{"type", "--into=Name", "--submit=return", "--clear", "--", "hello"}) {
		t.Fatalf("type: %s via %q", runjson.Encode(out), x.last())
	}
	// settle: true waits in the call
	if out := x.call(b, "key", runjson.Object{"name": "return", "settle": true}); out["ok"] != true || !slices.Equal(x.words(), []string{"key", "--settle", "return"}) {
		t.Fatalf("key: %s via %q", runjson.Encode(out), x.last())
	}
	for _, c := range []struct {
		gesture runjson.Object
		want    []string
	}{
		{runjson.Object{"kind": "pinch", "center": runjson.Object{"x": 4, "y": 6}, "scale": 2}, []string{"gesture", "pinch", "4", "6", "2"}},
		{runjson.Object{"kind": "drag", "fromPoint": runjson.Object{"x": 4, "y": 6}, "to": runjson.Object{"x": 40, "y": 60}, "holdMs": 500},
			[]string{"gesture", "drag", "4", "6", "40", "60", "--hold-ms=500"}},
		{runjson.Object{"kind": "multitouch", "planFile": "input/touches.json"}, []string{"gesture", "multitouch", filepath.Join(x.area(), "input", "touches.json")}},
	} {
		if out := x.call(b, "gesture", c.gesture); out["ok"] != true || !slices.Equal(x.words(), c.want) {
			t.Errorf("gesture %v: %s via %q", c.gesture, runjson.Encode(out), x.last())
		}
	}
	before := x.calls()
	for _, c := range []struct {
		options runjson.Object
		path    string
	}{
		{runjson.Object{"target": runjson.Object{"x": 1, "y": 2, "label": "x"}}, "tap"},
		{runjson.Object{"target": "Go", "holdMs": "500"}, "tap"},
		{runjson.Object{"text": "x", "expect": runjson.Object{"timeout": "5s"}}, "type"},
		{runjson.Object{"count": 1.5}, "frame.step"},
		{runjson.Object{"orientation": "Landscape"}, "device.rotate"},
		{runjson.Object{"app": "Demo", "source": "../escape"}, "state.push"},
	} {
		scope := "drive"
		if c.path == "state.push" {
			scope = "install"
		}
		out := x.call(x.as(scope), c.path, c.options)
		x.refused(out, "usage", before)
		if want, _ := runverbs.CallDeclaration(c.path); out["accepted"] != want {
			t.Errorf("%s %v: accepted %v, want %q", c.path, c.options, out["accepted"], want)
		}
	}
	x.refused(x.call(x.broker([]any{"drive"}, "d9", true), "frame.step", nil), "scope", before)
}

func TestAGesturePlanIsAnObjectAndPlanFileNamesAStagedFile(t *testing.T) {
	x := newTypedBox(t)
	b := x.as("drive")
	fingers := []any{[]any{runjson.Object{"t": 0, "x": 4, "y": 6}, []any{300, 40, 60}}}
	for _, c := range []struct {
		options runjson.Object
		word    string
	}{
		{runjson.Object{"planFile": "input/touches.json"}, "input/touches.json"},
		{runjson.Object{"plan": runjson.Object{"fingers": fingers}}, "--plan-json={"},
		{runjson.Object{"plan": fingers}, "--plan-json=[[{"},
	} {
		c.options["kind"] = "multitouch"
		if out := x.call(b, "gesture", c.options); out["ok"] != true || !strings.Contains(strings.Join(x.last(), " "), c.word) {
			t.Errorf("gesture %v: %s via %q", c.options, runjson.Encode(out), x.last())
		}
	}
	before := x.calls()
	stringified, err := json.Marshal(runjson.Object{"fingers": fingers})
	if err != nil {
		t.Fatal(err)
	}
	for _, text := range []string{"input/touches.json", string(stringified)} {
		out := x.call(b, "gesture", runjson.Object{"kind": "multitouch", "plan": text})
		x.refused(out, "usage", before)
		said := runjson.Text(out["message"]) // what the script is shown
		if len(said) > 400 {
			said = said[:400]
		}
		if !strings.Contains(said, "planFile") || !strings.Contains(said, "not JSON.stringify") {
			t.Errorf("plan %s: %s", text, said)
		}
	}
	for _, options := range []runjson.Object{
		{}, {"plan": fingers, "planFile": "input/touches.json"}, {"planFile": fingers}, {"planFile": "../escape.json"},
	} {
		options["kind"] = "multitouch"
		x.refused(x.call(b, "gesture", options), "usage", before)
	}
}

func TestCatalogMethodsCannotSelectACLIOnlyRoute(t *testing.T) {
	x := newTypedBox(t)
	for _, path := range []string{"verb", "doubleTap", "net._broker", "setup", "snapshot"} {
		x.refused(x.call(x.as("admin"), path, nil), "usage", 0)
	}
}

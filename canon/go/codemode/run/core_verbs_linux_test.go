//go:build linux

package run

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/codemode/runjson"
	"frostline/codemode/runpolicy"
	"frostline/codemode/runverbs"
)

// test_run_generic_verbs: contract tests for the manifest-driven device surface (Broker._generic_call), and test_input_expect's
// typed expect on d.key.

// arVerbs is one suite's caller: its state, spool and serve folders, and whether the fixture token is pinned to d2 (unpinned
// lifts it for what serve refuses a pinned token).
type arVerbs struct {
	t      *testing.T
	root   string
	pinned bool
}

func arNewVerbs(t *testing.T) *arVerbs {
	t.Helper()
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("XDG_STATE_HOME", root)
	t.Setenv("FROSTLINE_SERVE_SPOOL", filepath.Join(root, "spool"))
	t.Setenv("FROSTLINE_SERVE_HOME", filepath.Join(root, "conf"))
	t.Setenv("FROSTLINE_SESSION", "")
	return &arVerbs{t: t, root: root, pinned: true}
}

func (v *arVerbs) token(scope string) runjson.Object {
	devices := []any{}
	if v.pinned {
		devices = []any{"d2"}
	}
	return runjson.Object{"scopes": []any{scope}, "devices": devices, "name": "verbs", "hash": strings.Repeat("d", 64)}
}

func (v *arVerbs) unpinned(body func()) {
	v.pinned = false
	defer func() { v.pinned = true }()
	body()
}

// execute runs one generic verb as a token of scope: its result (a refusal is {ok: false, error: KIND}), the CLI calls it made,
// and the broker.
func (v *arVerbs) execute(name string, options runjson.Object, scope string, reply runjson.Object) (runjson.Object, *fakeCaller, *Broker) {
	v.t.Helper()
	token := v.token(scope)
	respond := func(argv []string) jsonValue {
		out := ""
		for _, word := range argv {
			if strings.HasPrefix(word, "--out=") {
				out = strings.TrimPrefix(word, "--out=")
				break
			}
		}
		switch {
		case name == "snapshot" || name == "report":
			file := "report.tar.gz"
			if name == "snapshot" {
				file = "snapshot.tar"
			}
			if err := os.MkdirAll(out, 0o700); err != nil {
				v.t.Error(err)
			}
			if err := os.WriteFile(filepath.Join(out, file), []byte("fixture"), 0o600); err != nil {
				v.t.Error(err)
			}
		case name == "record" && options != nil && options["pos"] != nil:
			area, err := runpolicy.Area(token)
			if err != nil {
				v.t.Error(err)
			}
			mine, err := runverbs.Workspace(runverbs.Area{Root: area})
			if err != nil {
				v.t.Error(err)
			}
			pos, _ := options["pos"].([]any)
			target := filepath.Join(mine, strings.TrimPrefix(runjson.Text(pos[0]), "out/"))
			if err = os.MkdirAll(filepath.Dir(target), 0o700); err != nil {
				v.t.Error(err)
			}
			if err = os.WriteFile(target, []byte("fixture"), 0o600); err != nil {
				v.t.Error(err)
			}
		}
		if reply != nil {
			return runjson.Clone(reply)
		}
		if argv[0] != "--json" && slices.Contains(argv, "show") { // the run policy's own read: a named token's --run lookup
			return runjson.Object{"ok": true, "path": "/runs/agent-1"}
		}
		// found_by: a run show of the device's own last run (an agent's run list reads it first: agent_runs)
		return runjson.Object{"ok": true, "state": "ready", "processes": []any{}, "found_by": "this device's last session"}
	}
	caller := &fakeCaller{reply: respond}
	runSession := func(_ context.Context, runID string) (runjson.Object, bool) {
		return runjson.Object{"device": "d2"}, runID == "agent-1"
	}
	b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "r-fixture", Device: "d2", Token: token, State: v.root, RunSession: runSession})
	if err != nil {
		v.t.Fatal(err)
	}
	if options == nil {
		options = runjson.Object{}
	}
	result, err := b.genericCall(context.Background(), &step{c: &call{}, seq: 1, t0: time.Now(), op: "device", repeat: 1},
		runjson.Object{"name": name, "args": options})
	var refused *runpolicy.Refused
	var verbArgs *runverbs.VerbArgsError
	switch {
	case errors.As(err, &refused):
		result = runjson.Object{"ok": false, "error": refused.Kind}
	case errors.As(err, &verbArgs):
		result = runjson.Object{"ok": false, "error": "usage"}
	case err != nil:
		v.t.Fatalf("%s %v: %T %v", name, options, err, err)
	}
	return result, caller, b
}

// last is the words of the last CLI call after --json --device d2.
func arLast(t *testing.T, caller *fakeCaller) []string {
	t.Helper()
	made := caller.made()
	if len(made) == 0 {
		t.Fatal("no CLI call")
	}
	argv := made[len(made)-1]
	if !slices.Equal(argv[:3], []string{"--json", "--device", "d2"}) {
		t.Fatalf("argv %q does not start --json --device d2", argv)
	}
	return argv[3:]
}

// entry runs verb as scope with pos and flags and answers the words it sent the CLI.
func (v *arVerbs) entry(verb, scope string, pos []any, flags runjson.Object) []string {
	v.t.Helper()
	if flags == nil {
		flags = runjson.Object{}
	}
	options := runjson.Object{"flags": flags}
	if len(pos) > 0 {
		options["pos"] = pos
	}
	result, caller, b := v.execute(verb, options, scope, nil)
	if result["ok"] != true {
		v.t.Fatalf("%s: %v", verb, result)
	}
	if trace := b.Outcome().Trace; len(trace) == 0 || !strings.Contains(string(trace[len(trace)-1]), `"target":""`) {
		v.t.Fatalf("%s: trace %s", verb, trace)
	}
	return arLast(v.t, caller)
}

func arNoCall(t *testing.T, caller *fakeCaller, what string) {
	t.Helper()
	if made := caller.made(); len(made) != 0 {
		t.Fatalf("%s reached the CLI: %q", what, made)
	}
}

func arWords(words ...string) []any {
	out := make([]any, len(words))
	for i, w := range words {
		out[i] = w
	}
	return out
}

// REVIEW-goru-jail finding 5: add, motion, multitouch and push-file put positionals before options with no `--`.
func TestALeadingDashIsRefusedInAWordOrTextPositionalOfARouteWithNoSeparator(t *testing.T) {
	v := arNewVerbs(t)
	for _, value := range []string{"-x", "-", "-rf"} {
		result, caller, _ := v.execute("state-push", runjson.Object{"pos": arWords("Demo", "out/a", value)}, "install", nil)
		if result["error"] != "usage" {
			t.Fatalf("%s: %v", value, result)
		}
		arNoCall(t, caller, value)
	}
	result, caller, _ := v.execute("state-push", runjson.Object{"pos": arWords("Demo", "out/a", "docs/x")}, "install", nil)
	if result["ok"] != true {
		t.Fatalf("push: %v", result)
	}
	argv := arLast(t, caller)
	if !slices.Equal(argv[:3], []string{"state", "push", "Demo"}) || argv[len(argv)-1] != "docs/x" {
		t.Fatalf("push argv %q", argv)
	}
}

// REV-location F1: a route is text, not a short word; a negative latitude is not read as an option.
func TestDeviceLocationTakesARouteOf100PointsAndASouthernPoint(t *testing.T) {
	v := arNewVerbs(t)
	points := make([]string, 100)
	for i := range points {
		points[i] = strconv.FormatFloat(-33.8-float64(i)/1000, 'f', 6, 64) + "," + strconv.FormatFloat(151.2+float64(i)/1000, 'f', 6, 64)
	}
	route := strings.Join(points, " ")
	argv := v.entry("device-location", "drive", arWords("route", route), runjson.Object{"speed": 15})
	if want := []string{"device", "location", "--speed=15", "--", "route", route}; !slices.Equal(argv, want) {
		t.Fatalf("route argv %q", argv)
	}
	argv = v.entry("device-location", "drive", arWords("set", "-33.8688,151.2093"), nil)
	if want := []string{"device", "location", "--", "set", "-33.8688,151.2093"}; !slices.Equal(argv, want) {
		t.Fatalf("set argv %q", argv)
	}
}

func arObj(t *testing.T, text string) runjson.Object {
	t.Helper()
	rec, ok := runjson.DecodeObject([]byte(text))
	if !ok {
		t.Fatalf("not an object: %s", text)
	}
	return rec
}

// arHas says whether argv holds every word of want.
func arHas(argv []string, want ...string) bool {
	for _, w := range want {
		if !slices.Contains(argv, w) {
			return false
		}
	}
	return true
}

func TestCatalogAndArtifactInstall(t *testing.T) {
	v := arNewVerbs(t)
	add := v.entry("app-add", "install", arWords("input/My.app"), arObj(t, `{"name": "Wallet"}`))
	if !slices.Equal(add[:2], []string{"app", "add"}) || !strings.HasSuffix(add[2], "/input/My.app") || !arHas(add, "--name=Wallet") {
		t.Fatalf("add %q", add)
	}
	push := v.entry("state-push", "install", arWords("Wallet", "input/proof.txt", "proof.txt"), nil)
	if !slices.Equal(push[:2], []string{"state", "push"}) || !strings.HasSuffix(push[len(push)-2], "/input/proof.txt") {
		t.Fatalf("push %q", push)
	}
}

func TestLaunchReadinessClearStateAndReset(t *testing.T) {
	v := arNewVerbs(t)
	up := v.entry("up", "drive", nil,
		arObj(t, `{"app": "input/Fixture.app", "minutes": 5, "name": "trial", "app-arg": ["-demo", "one"], "clear-state": true, "no-wait": true}`))
	if up[0] != "up" || !strings.HasPrefix(up[1], "--app=") || !strings.HasSuffix(up[1], "Fixture.app") ||
		!arHas(up, "--app-arg=-demo", "--app-arg=one", "--clear-state", "--no-wait", "--minutes=5", "--name=trial") {
		t.Fatalf("up %q", up)
	}
	v.unpinned(func() { // serve refuses --from and --take-over-data to a pinned token
		if from := v.entry("up", "admin", arWords("Fixture"), arObj(t, `{"from": "d3", "take-over-data": true}`)); !arHas(from, "--from=d3", "--take-over-data") {
			t.Fatalf("up --from %q", from)
		}
	})
	if relaunch := v.entry("relaunch", "drive", nil, arObj(t, `{"clear-state": true}`)); !slices.Equal(relaunch, []string{"relaunch", "--clear-state"}) {
		t.Fatalf("relaunch %q", relaunch)
	}
	if down := v.entry("down", "drive", nil, arObj(t, `{"wait": true}`)); !arHas(down, "--wait") {
		t.Fatalf("down %q", down)
	}
	v.unpinned(func() { // serve refuses down --all to a pinned token
		if all := v.entry("down-all", "admin", nil, nil); !arHas(all, "--all") {
			t.Fatalf("down --all %q", all)
		}
	})
	result, caller, _ := v.execute("down-all", arObj(t, `{"flags": {}}`), "admin", nil)
	if len(result) != 2 || result["ok"] != false || result["error"] != "scope" {
		t.Fatalf("a pinned down --all: %v", result)
	}
	arNoCall(t, caller, "a pinned down --all")
}

func TestDeviceInventoryAndStats(t *testing.T) {
	v := arNewVerbs(t)
	if got := v.entry("status", "drive", nil, nil); got[0] != "status" {
		t.Fatalf("status %q", got)
	}
	if got := v.entry("device-list", "drive", nil, arObj(t, `{"all": true}`)); !slices.Equal(got, []string{"device", "list", "--all"}) {
		t.Fatalf("device list %q", got)
	}
}

func TestFramesAndTree(t *testing.T) {
	v := arNewVerbs(t)
	if got := v.entry("look", "drive", nil, arObj(t, `{"raw": true}`)); !slices.Equal(got, []string{"look", "--raw", "--broker-frame"}) {
		t.Fatalf("look --raw %q", got)
	}
	if got := v.entry("look", "drive", nil, arObj(t, `{"only": "buttons"}`)); !slices.Equal(got, []string{"look", "--only=buttons", "--broker-frame"}) {
		t.Fatalf("look --only %q", got)
	}
}

func TestOCRMatchAndGestures(t *testing.T) {
	v := arNewVerbs(t)
	if got := v.entry("tap", "drive", nil, arObj(t, `{"text": "Continue"}`)); !slices.Equal(got, []string{"tap", "--text=Continue"}) {
		t.Fatalf("tap --text %q", got)
	}
	if got := v.entry("wait", "drive", arWords("Continue"), nil); got[len(got)-1] != "Continue" {
		t.Fatalf("wait %q", got)
	}
	if got := v.entry("gesture-pinch", "drive", []any{1, 2, "1.5"}, nil); !slices.Equal(got[:2], []string{"gesture", "pinch"}) {
		t.Fatalf("pinch %q", got)
	}
	if got := v.entry("gesture-multitouch", "drive", arWords("input/touches.json"), nil); !strings.HasSuffix(got[len(got)-1], "/input/touches.json") {
		t.Fatalf("multitouch %q", got)
	}
	if drag := v.entry("swipe", "drive", []any{1, 2, 30, 40, 300}, arObj(t, `{"hold_ms": 500, "after": "1s"}`)); !arHas(drag, "--hold-ms=500", "--after=1s") {
		t.Fatalf("swipe %q", drag)
	}
	if double := v.entry("tap", "drive", []any{30, 40}, arObj(t, `{"count": 2}`)); !arHas(double, "--count=2") {
		t.Fatalf("double tap %q", double)
	}
}

func TestBasicActionsAcceptTheirDeclaredOptions(t *testing.T) {
	v := arNewVerbs(t)
	for name, opts := range map[string]string{
		"tap":               `{"pos": [1, 2], "flags": {"expect-visible": ["Page"]}}`,
		"type":              `{"pos": ["hello"], "flags": {"clear": true}}`,
		"swipe":             `{"pos": [1, 2, 3, 4, 5], "flags": {}}`,
		"key":               `{"pos": ["return"], "flags": {"timeline": "0:down,50:up"}}`,
		"device-rotate":     `{"pos": ["portrait"], "flags": {}}`,
		"device-appearance": `{"pos": ["dark"], "flags": {"wait": 1}}`,
	} {
		result, caller, _ := v.execute(name, arObj(t, opts), "drive", nil)
		if result["ok"] != true {
			t.Fatalf("%s: %v", name, result)
		}
		words := []string{name}
		if strings.HasPrefix(name, "device-") {
			words = strings.Split(name, "-")
		}
		if got := arLast(t, caller); !slices.Equal(got[:len(words)], words) {
			t.Fatalf("%s: %q", name, got)
		}
	}
	result, caller, _ := v.execute("tap", arObj(t, `{"pos": ["Page"], "flags": {"index": 1}}`), "drive", nil)
	if result["ok"] != true {
		t.Fatalf("tap Page: %v", result)
	}
	if got := arLast(t, caller); !slices.Equal(got, []string{"tap", "--index=1", "Page"}) {
		t.Fatalf("tap Page %q", got)
	}
}

// The broker's route, for a pinned token and an unpinned member: run-done and file are refused whatever the spelling (an alias
// or `cond:arg` is no declared condition of the route: refused as usage before any reading).
func TestAWaitConditionATokenMayNotUseNeverReachesTheCLIInAnySpelling(t *testing.T) {
	v := arNewVerbs(t)
	for _, c := range []struct {
		error  string
		cond   []any
		pinned bool
	}{
		{"scope", arWords("run-done", "r1"), true},
		{"usage", arWords("job", "r1"), true},
		{"usage", arWords("run:r1"), true},
		{"scope", arWords("file", "input/ready"), true},
		{"usage", arWords("file:/x"), true},
		{"scope", arWords("file", "input/ready"), false},
		{"usage", arWords("file:/x"), false},
		{"usage", arWords("job", "r1"), false},
	} {
		v.pinned = c.pinned
		result, caller, _ := v.execute("wait", runjson.Object{"flags": runjson.Object{"for": c.cond}}, "drive", nil)
		v.pinned = true
		if result["error"] != c.error {
			t.Fatalf("pinned %v %q: %v, want %s", c.pinned, c.cond, result, c.error)
		}
		arNoCall(t, caller, "a refused condition")
	}
	if got := v.entry("wait", "drive", nil, arObj(t, `{"for": ["ready"]}`)); !slices.Equal(got[len(got)-2:], []string{"--for", "ready"}) {
		t.Fatalf("wait --for ready %q", got)
	}
}

func TestWaitAssertionsAndBatch(t *testing.T) {
	v := arNewVerbs(t)
	v.unpinned(func() { // a file condition is for an unpinned admin only
		if got := v.entry("wait", "admin", nil, arObj(t, `{"for": ["file", "input/ready"]}`)); got[len(got)-2] != "file" {
			t.Fatalf("wait --for file %q", got)
		}
	})
	if got := v.entry("wait", "drive", arWords("-x"), arObj(t, `{"for": ["ready"]}`)); !slices.Equal(got[len(got)-4:], []string{"--for", "ready", "--", "-x"}) {
		t.Fatalf("options before --: %q", got)
	}
	if got := v.entry("wait", "drive", arWords("Loading"), arObj(t, `{"gone": true}`)); !arHas(got, "--gone") {
		t.Fatalf("wait --gone %q", got)
	}
	// Python kept the script's order of flags (--still --ms=300); Go's JSON objects have none, so the flags come sorted
	if got := v.entry("wait", "drive", nil, arObj(t, `{"still": true, "ms": 300}`)); !slices.Equal(got[1:], []string{"--ms=300", "--still"}) {
		t.Fatalf("wait --still %q", got)
	}
	if got := v.entry("expect", "drive", nil, arObj(t, `{"visible": ["Page"]}`)); !arHas(got, "--visible=Page") {
		t.Fatalf("expect %q", got)
	}
}

func TestRecordingOperations(t *testing.T) {
	v := arNewVerbs(t)
	if got := v.entry("record", "admin", arWords("out/movie"), arObj(t, `{"max-mb": 20}`)); !arHas(got, "--max-mb=20") {
		t.Fatalf("record --max-mb %q", got)
	}
	if got := v.entry("record", "admin", arWords("out/take"), arObj(t, `{"layers": true}`)); !arHas(got, "--layers") {
		t.Fatalf("record --layers %q", got)
	}
}

func TestReportsHistoryAndLogs(t *testing.T) {
	v := arNewVerbs(t)
	for _, name := range []string{"gc-plan", "run-show", "run-list", "logs"} {
		if got := v.entry(name, "admin", nil, nil); len(got) == 0 {
			t.Fatalf("%s sent nothing", name)
		}
	}
	for _, name := range []string{"report", "doctor"} { // serve refuses them a device-pinned token, admin or not
		result, caller, _ := v.execute(name, arObj(t, `{"flags": {}}`), "admin", nil)
		if len(result) != 2 || result["ok"] != false || result["error"] != "scope" {
			t.Fatalf("%s: %v", name, result)
		}
		arNoCall(t, caller, name)
	}
	v.unpinned(func() { // serve refuses logs --run to a pinned token; a member's own run is looked up and named by its id
		if got := v.entry("logs", "drive", nil, arObj(t, `{"run": "last"}`)); !arHas(got, "--run=agent-1") {
			t.Fatalf("logs --run %q", got)
		}
	})
}

func TestFlowsTestsAndManual(t *testing.T) {
	v := arNewVerbs(t)
	for name, pos := range map[string][]any{"test-xctest": arWords("input/tests.xctestrun"), "help": arWords("up"), "first-hour": nil} {
		if got := v.entry(name, "admin", pos, nil); len(got) == 0 {
			t.Fatalf("%s sent nothing", name)
		}
	}
}

func TestScopePathsProjectionAndRecovery(t *testing.T) {
	v := arNewVerbs(t)
	for _, c := range []struct{ name, options, want string }{
		{"app-add", `{"pos": ["input/My.app"]}`, "scope"},
		{"up", `{"flags": {"from": "d3"}}`, "scope"},
		{"up", `{"flags": {"device": "d3"}}`, "usage"},
		{"up", `{"pos": ["../../Fixture.app"]}`, "usage"},
		{"up", `{"pos": ["--force"]}`, "usage"},
		{"state-push", `{"pos": ["Fixture", "../escape"]}`, "scope"},
		{"cli", `{"pos": ["exec"]}`, "usage"},
	} {
		result, caller, b := v.execute(c.name, arObj(t, c.options), "drive", nil)
		if result["error"] != c.want {
			t.Fatalf("%s %s: %v, want %s", c.name, c.options, result, c.want)
		}
		arNoCall(t, caller, c.name)
		if first := b.Outcome().FirstFailed; first != nil {
			t.Fatalf("%s ended the run: %v", c.name, first)
		}
	}
	result, _, b := v.execute("status", runjson.Object{}, "admin", arObj(t,
		`{"ok": true, "state": "ready", "device": "d2", "secret": "not-for-broker", "detail": "token=injected https://example.test/private", "path": "/srv/private"}`))
	text := string(runjson.Encode([]any{result, b.Outcome().Trace}))
	for _, private := range []string{"not-for-broker", "injected", "example.test", "/srv/private"} {
		if strings.Contains(text, private) {
			t.Fatalf("the reply shows %s: %s", private, text)
		}
	}
	if result["device"] != "d2" {
		t.Fatalf("status %v", result)
	}
	d3 := "d3"
	var refused *runpolicy.Refused
	if _, _, err := runverbs.Translate("status", runjson.Object{}, runverbs.Area{Root: v.root}, v.token("drive"), &d3); !errors.As(err, &refused) {
		t.Fatalf("status on another device: %v", err)
	}
}

// Every route that is a public verb of the same name needs the scopes serve's table (VERBS) gives that verb. A verb VERBS
// lists needs drive or install, so one that neither scope reaches is not in it.
func TestManifestScopeForEverySharedPublicVerb(t *testing.T) {
	checked := 0
	for _, name := range runverbs.RouteNames() {
		route, ok := runverbs.RouteNamed(name)
		if !ok {
			t.Fatalf("RouteNames lists %s, RouteNamed has no route", name)
		}
		if !slices.Equal(route.CLI, []string{name}) {
			continue
		}
		granted := []string{}
		for _, scope := range []string{"drive", "install"} {
			if runpolicy.RequireVerbScope(runjson.Object{"scopes": []any{scope}}, name) == nil {
				granted = append(granted, scope)
			}
		}
		if len(granted) == 0 {
			continue
		}
		checked++
		if !slices.Equal(slices.Sorted(slices.Values(route.Scope)), granted) {
			t.Errorf("%s: the route's scopes are %q, serve's %q", name, route.Scope, granted)
		}
	}
	if checked < 5 {
		t.Fatalf("only %d shared verbs", checked)
	}
}

// test_input_expect (REVIEW-1764): d.key takes expect, and it reaches the CLI as the --expect-* options the Go verb reads.
func TestDKeyTakesExpect(t *testing.T) {
	key := arObj(t, `{"name": "return", "expect": {"visible": "Results"}}`)
	spec, _ := runverbs.Method("key")
	shape, _ := spec.Get("args")
	if prop, bad := runverbs.Mismatch(key, shape); bad {
		t.Fatalf("a key with expect does not fit: %q", prop)
	}
	direct, err := typedDirect(spec, key)
	if err != nil || direct == nil {
		t.Fatalf("typedDirect: %v %v", direct, err)
	}
	if direct.op != "key" || string(runjson.Encode(direct.args)) != `{"name":"return"}` {
		t.Fatalf("typedDirect = %s %s", direct.op, runjson.Encode(direct.args))
	}
	argv, err := withExpect([]string{"key", "return"}, direct.expect)
	if err != nil || !slices.Equal(argv, []string{"key", "--expect-visible=Results", "return"}) {
		t.Fatalf("withExpect = %q %v", argv, err)
	}
	caller := &fakeCaller{reply: func([]string) jsonValue { return runjson.Object{"ok": true, "cmd": "key"} }}
	b := newTestBroker(t, caller, nil)
	reply := b.HandleValue(context.Background(), runjson.Object{"op": "device", "args": runjson.Object{"path": "key", "options": key}})
	if reply["ok"] != true {
		t.Fatalf("d.key: %v", reply)
	}
	if made := caller.made(); len(made) != 1 || !arHas(made[0], "key", "--expect-visible=Results", "return") {
		t.Fatalf("d.key sent %q", made)
	}
}

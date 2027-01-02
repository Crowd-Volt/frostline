package suite_test

import (
	"cmp"
	"context"
	"encoding/json"
	"encoding/xml"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"frostline/cli/selfcall"
	"frostline/cli/suite"
	"frostline/domain/nextstep"
)

func put(t *testing.T, path, body string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o750); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
}

// A Maestro-shaped suite: groups in folders with a helper folder, a workspace config choosing the groups, tags.
func tree(t *testing.T) string {
	dir := filepath.Join(t.TempDir(), ".maestro")
	put(t, filepath.Join(dir, "config.yaml"), "flows:\n  - \"e2e/*\"   # the groups\n  - visual/*\nexcludeTags: [optional]\n")
	put(t, filepath.Join(dir, "e2e", "deep.yaml"), "appId: x\nname: Deep links\n---\n- runFlow: ../visual/_common/sign-in.yaml\n")
	put(t, filepath.Join(dir, "e2e", "buy.yaml"), "appId: x\ntags:\n  - money\n---\n- back\n")
	put(t, filepath.Join(dir, "visual", "home.yaml"), "appId: x\nname: 'Home'\n---\n- back\n")
	put(t, filepath.Join(dir, "visual", "lab.yaml"), "appId: x\ntags: [optional, lab]\n---\n- back\n")
	put(t, filepath.Join(dir, "visual", "_common", "sign-in.yaml"), "appId: x\n---\n- back\n")
	put(t, filepath.Join(dir, "top.yaml"), "appId: x\n---\n- back\n")
	return dir
}

func TestParseTellsASuiteFromAFlowFile(t *testing.T) {
	dir := tree(t)
	cwd := filepath.Dir(dir)
	if _, isSuite, _ := suite.Parse([]string{".maestro/top.yaml", "--app", "X"}, cwd); isSuite {
		t.Error("a flow file was read as a suite")
	}
	if _, isSuite, _ := suite.Parse([]string{".maestro", "--help"}, cwd); isSuite {
		t.Error("help went to the suite instead of the grammar")
	}
	o, isSuite, problem := suite.Parse([]string{".maestro", "--app=X", "--dev", "3", "--pin", "e2e/buy.yaml", "-e", "K=V", "--strict", "--env-file", "f.env"}, cwd)
	if !isSuite || problem != nil || o.Devices != 3 || o.App != "X" || o.Dir != dir || o.Config != filepath.Join(dir, "config.yaml") ||
		!slices.Equal(o.Pins, []string{"e2e/buy.yaml"}) || !slices.Equal(o.Pass, []string{"--env", "K=V", "--strict", "--env-file", filepath.Join(cwd, "f.env")}) {
		t.Fatalf("%+v %v %+v", o, isSuite, problem)
	}
	// An 8-vCPU runner runs a full suite on 8 devices (42 flows, 8 devices green 7 of 7, ~380 s against ~510 s on 4).
	if o, _, problem := suite.Parse([]string{".maestro", "--app", "X", "--devices", "8"}, cwd); problem != nil || o.Devices != 8 {
		t.Errorf("--devices 8: %+v %+v", o, problem)
	}
	for name, words := range map[string][]string{
		"too many devices":  {".maestro", "--app", "X", "--devices", "9"},
		"devices on a file": {".maestro/top.yaml", "--app", "X", "--devices", "2"},
		"no app":            {".maestro", "--devices", "2"},
		"a phone on a file": {".maestro/top.yaml", "--app", "X", "--device-type", "iphone-duo-closed"},
		"an iOS on a file":  {".maestro/top.yaml", "--app", "X", "--runtime", "27.2"},
		"a flow's own root": {".maestro", "--app", "X", "--flow-root", "/x"},
		"an unknown flag":   {".maestro", "--app", "X", "--shards", "2"},
		"a value missing":   {".maestro", "--app"},
		"two folders":       {".maestro", ".maestro/e2e", "--app", "X"},
		"secrets for json":  {".maestro", "--app", "X", "--secrets", "s.json"},
	} {
		if _, isSuite, problem := suite.Parse(words, cwd); !isSuite || problem == nil || problem.Code != 2 {
			t.Errorf("%s: suite %v problem %+v", name, isSuite, problem)
		}
	}
	if o, _, problem := suite.Parse([]string{".maestro", "--dry-run"}, cwd); problem != nil || !o.DryRun {
		t.Errorf("a dry run needs no app: %+v", problem)
	}
}

// A config's executionOrder is said not to be kept: a suite whose flows need each other would fail without a word of why.
func TestASuiteSaysThatItDoesNotKeepTheOrder(t *testing.T) {
	dir := t.TempDir()
	put(t, filepath.Join(dir, "a.yaml"), "appId: a\n---\n- back\n")
	for text, want := range map[string]int{"flows: ['*']\n": 0, "executionOrder:\n  continueOnFailure: false\n  flowsOrder:\n    - a\n": 1} {
		put(t, filepath.Join(dir, "config.yaml"), text)
		o := suite.Options{Dir: dir, Config: filepath.Join(dir, "config.yaml")}
		flows, err := suite.Select(&o)
		if err != nil || len(flows) != 1 {
			t.Fatalf("%q: %v, %v", text, flows, err)
		}
		if len(o.Notes) != want || want == 1 && (!strings.Contains(o.Notes[0], "executionOrder is not kept") || !strings.Contains(o.Notes[0], "--pin")) {
			t.Errorf("%q: %q, want %d", text, o.Notes, want)
		}
	}
}

func TestSelectChoosesFlowsAsMaestroDoes(t *testing.T) {
	dir := tree(t)
	timings := filepath.Join(t.TempDir(), "summary.json")
	put(t, timings, `{"flows":[{"file":"visual/home.yaml","seconds":90},{"file":"e2e/deep.yaml","seconds":30}]}`)
	flows, err := suite.Select(&suite.Options{Dir: dir, Config: filepath.Join(dir, "config.yaml"), Timings: timings, Pins: []string{"e2e/b*"}})
	if err != nil {
		t.Fatal(err)
	}
	var got []string
	for _, f := range flows {
		got = append(got, f.Rel+"="+f.Name)
	}
	// globs pick e2e/* and visual/* (not _common, not top.yaml), excludeTags drops lab, timings order (unknown = 60 s), pins last
	want := []string{"visual/home.yaml=Home", "e2e/deep.yaml=Deep links", "e2e/buy.yaml=buy"}
	if !slices.Equal(got, want) {
		t.Errorf("flows %v, want %v", got, want)
	}
	flows, err = suite.Select(&suite.Options{Dir: dir})
	if err != nil || len(flows) != 1 || flows[0].Rel != "top.yaml" {
		t.Errorf("without a config the folder's top-level flows run: %+v %v", flows, err)
	}
	put(t, filepath.Join(dir, "all.yaml"), "flows: ['**']\nincludeTags: [lab]\n")
	flows, err = suite.Select(&suite.Options{Dir: dir, Config: filepath.Join(dir, "all.yaml")})
	if err != nil || len(flows) != 1 || flows[0].Rel != "visual/lab.yaml" {
		t.Errorf("includeTags over ** globs: %+v %v", flows, err)
	}
	if _, err = suite.Select(&suite.Options{Dir: dir, Pins: []string{"../x"}}); err == nil {
		t.Error("a glob that leaves the folder was taken")
	}
	// A pin that matches no chosen flow is refused, not dropped: visual/lab.yaml exists but excludeTags drops it, and
	// payments/* names no file at all.
	for _, pin := range []string{"visual/lab.yaml", "payments/*"} {
		_, err = suite.Select(&suite.Options{Dir: dir, Config: filepath.Join(dir, "config.yaml"), Pins: []string{"e2e/b*", pin}})
		if err == nil || !strings.Contains(err.Error(), "--pin \""+pin+"\" matches none of the 3 flows") {
			t.Errorf("pin %s: %v", pin, err)
		}
	}
}

// The flows a `!` glob names were run with the others, and a glob with `{a,b}` or `**` inside a name chose nothing, without a word.
func TestGlobsLeaveFlowsOutAndChooseAsMaestroDoes(t *testing.T) {
	dir := tree(t)
	for _, c := range []struct{ globs, want string }{
		{`["**", "!e2e/**"]`, "top.yaml visual/_common/sign-in.yaml visual/home.yaml visual/lab.yaml"},
		{`["!visual/_common/*", "!**/lab.yaml", "**"]`, "e2e/buy.yaml e2e/deep.yaml top.yaml visual/home.yaml"},
		{`["e2e/{deep}.yaml", "{visual}/home.yaml"]`, "e2e/deep.yaml visual/home.yaml"},
		{`["**.yaml", "!top*"]`, "e2e/buy.yaml e2e/deep.yaml visual/_common/sign-in.yaml visual/home.yaml visual/lab.yaml"},
		{`["e2e/[!b]*"]`, "e2e/deep.yaml"},
		{`["e2e/[a-c]??.yaml", "top.yam?"]`, "e2e/buy.yaml top.yaml"},
		{`["*"]`, "top.yaml"},
	} {
		put(t, filepath.Join(dir, "config.yaml"), "flows:\n  - "+strings.ReplaceAll(c.globs[1:len(c.globs)-1], ", ", "\n  - ")+"\n")
		flows, err := suite.Select(&suite.Options{Dir: dir, Config: filepath.Join(dir, "config.yaml")})
		var got []string
		for _, f := range flows {
			got = append(got, f.Rel)
		}
		if err != nil || strings.Join(got, " ") != c.want {
			t.Errorf("%s chose %v %v, want %s", c.globs, got, err, c.want)
		}
	}
	// a list with nothing in it is no choice: the folder's own flows run
	for _, empty := range []string{"flows: []\n", "flows:\n", "flows:\nexcludeTags: [lab]\n"} {
		put(t, filepath.Join(dir, "config.yaml"), empty)
		if flows, err := suite.Select(&suite.Options{Dir: dir, Config: filepath.Join(dir, "config.yaml")}); err != nil || len(flows) != 1 || flows[0].Rel != "top.yaml" {
			t.Errorf("%q chose %v %v", empty, flows, err)
		}
	}
	for globs, want := range map[string]string{`"!e2e/*"`: "only leave flows out", `"{e2e/*"`: "not a glob", `"e2e/["`: "not a glob", `"!../x"`: "not a glob"} {
		put(t, filepath.Join(dir, "config.yaml"), "flows:\n  - \"*\"\n  - "+globs+"\n")
		if want == "only leave flows out" {
			put(t, filepath.Join(dir, "config.yaml"), "flows:\n  - "+globs+"\n")
		}
		if _, err := suite.Select(&suite.Options{Dir: dir, Config: filepath.Join(dir, "config.yaml")}); err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("%s: %v, want %q", globs, err, want)
		}
	}
}

func TestTagsOfTheCallAreAddedToTheConfigs(t *testing.T) {
	dir := tree(t) // its config excludes the tag optional
	put(t, filepath.Join(dir, "e2e", "slow.yaml"), "appId: x\ntags: [money, slow]\n---\n- back\n")
	for words, want := range map[string]string{
		"--include-tags money":                           "e2e/buy.yaml e2e/slow.yaml",
		"--include-tags=login,money --exclude-tags slow": "e2e/buy.yaml",
		"--include-tags lab --include-tags slow":         "e2e/slow.yaml",
		"--exclude-tags slow,money":                      "e2e/deep.yaml visual/home.yaml",
		"--include-tags lab":                             "none of the 5 flows",
		"--include-tags ,":                               "takes one or more tags",
	} {
		o, isSuite, problem := suite.Parse(append([]string{dir, "--dry-run"}, strings.Fields(words)...), dir)
		if problem != nil || !isSuite {
			if problem == nil || !strings.Contains(problem.Message, want) {
				t.Errorf("%s: %v %+v", words, isSuite, problem)
			}
			continue
		}
		flows, err := suite.Select(&o)
		var got []string
		for _, f := range flows {
			got = append(got, f.Rel)
		}
		if err != nil {
			got = []string{err.Error()}
		}
		if text := strings.Join(got, " "); text != want && (err == nil || !strings.Contains(text, want)) {
			t.Errorf("%s chose %s, want %s", words, text, want)
		}
	}
}

// fakeBox answers the calls of a suite: each device runs one call at a time, flows take their scripted time.
type fakeBox struct {
	codes   map[string][]int // flow file base -> exit codes of its tries
	broken  map[string]int   // device -> the exit code of every flow call on it, at once
	upCodes map[string]int   // device -> the exit code of its up
	onUp    func(device string)
	upDelay map[string]time.Duration // device -> how long its up takes, outside the lock so other devices' calls go on
	running map[string]bool
	// live: devices already up with the app (a CI job's devices started during its build); a down ends one unless stuck
	live     map[string]bool
	relaunch map[string]int // device -> the exit code of its relaunch --app
	starting map[string]int // device -> how many of its ups are refused because its own session is still starting
	full     map[string]int // device -> how many of its ups are refused because the box is full (-1: every one)
	fullFor  string         // the limit a full answer names (default memory)
	psi      func() float64 // the box's CPU pressure doctor gives (nil: doctor has no load readout)
	counted  string         // the field for the pressure that counts, as doctor writes it ("": a core from before it)
	calls    [][]string
	mu       sync.Mutex
	busyUps  int
	overlap  bool
	stuck    bool // a down answers done and leaves the device up
}

func (b *fakeBox) call(_ context.Context, device string, args []string, _ io.Writer) (int, []byte) {
	b.mu.Lock()
	b.calls = append(b.calls, append([]string{device}, args...))
	if b.running[device] {
		b.overlap = true
	}
	b.running[device] = true
	b.mu.Unlock()
	defer func() { b.mu.Lock(); b.running[device] = false; b.mu.Unlock() }()
	switch args[0] {
	case "doctor":
		if b.psi == nil {
			return 0, []byte(`{"ok":true,"cmd":"doctor"}`)
		}
		return 0, []byte(fmt.Sprintf(`{"ok":true,"cmd":"doctor","load":{"host":{"vcpus":4,"psi_cpu_some_avg10":%.2f,`+
			`"mem_available_bytes":11732836352},%s"mem_headroom_bytes":6242492416}}`, b.psi(), b.counted))
	case "up":
		time.Sleep(b.upDelay[device])
		b.mu.Lock()
		defer b.mu.Unlock()
		if b.busyUps > 0 {
			b.busyUps--
			return 3, []byte(`{"ok":false,"error":"busy","message":"another device is starting"}`)
		}
		if b.onUp != nil {
			b.onUp(device)
		}
		if n := b.full[device]; n != 0 { // the box's answer (4.38.45, captured on a lab)
			b.full[device] = max(n-1, -1)
			return 4, []byte(`{"cmd":"up","error":"full","limit":{"name":"` + cmp.Or(b.fullFor, "memory") + `","scope":"box"},"message":"the box is full"}`)
		}
		if code := b.upCodes[device]; code != 0 {
			return code, []byte(`{"ok":false,"message":"up failed"}`)
		}
		if b.starting[device] > 0 {
			b.starting[device]--
			return 3, []byte(`{"error":"busy","holders":[{"device":"` + device + `","state":"starting"}],"session":"agent-1-` + device + `"}`)
		}
		if b.live[device] { // the box's answer to an up of a device already up (4.38.34.1, captured on a lab)
			return 3, []byte(`{"cmd":"up","device":"` + device + `","error":"busy","holders":[{"device":"` + device +
				`","app":"X","state":"ready"}],"message":"X is already running on device ` + device + `","ok":false,"session":"agent-1-` + device + `"}`)
		}
		return 0, []byte(`{"ok":true}`)
	case "relaunch":
		b.mu.Lock()
		defer b.mu.Unlock()
		if code := b.relaunch[device]; code != 0 {
			return code, []byte(`{"ok":false,"error":"usage","message":"relaunch --app needs the device host"}`)
		}
		return 0, []byte(`{"ok":true}`)
	case "down":
		b.mu.Lock()
		defer b.mu.Unlock()
		if !b.stuck {
			delete(b.live, device)
		}
		return 0, []byte(`{"ok":true}`)
	}
	file := filepath.Base(args[2])
	if code, ok := b.broken[device]; ok {
		return code, []byte(`{"ok":false,"message":"the device's supervisor is gone"}`)
	}
	time.Sleep(5 * time.Millisecond)
	b.mu.Lock()
	codes := b.codes[file]
	code := 0
	if len(codes) != 0 {
		code, b.codes[file] = codes[0], codes[1:]
	}
	b.mu.Unlock()
	if out := slices.Index(args, "--output"); out > 0 && code == 11 {
		_ = os.MkdirAll(args[out+1], 0o750)
		_ = os.WriteFile(filepath.Join(args[out+1], "report.json"), []byte(`{"name":"Bought","flow_s":4.5,"steps":[
			{"n":"1","cmd":"runFlow","status":"failed","error":"outer"},{"n":"1.2","cmd":"tapOn","status":"failed","error":"no Buy"}]}`), 0o600)
	}
	return code, []byte(`{"ok":false,"message":"exit ` + string(rune('0'+code%10)) + `"}`)
}

func runSuite(t *testing.T, b *fakeBox, o *suite.Options) (int, *suite.Summary) {
	t.Helper()
	b.running = map[string]bool{}
	return runCall(t.Context(), t, o, b.call)
}

func TestRunSpreadsFlowsOverDevicesAndWritesOneJUnit(t *testing.T) {
	dir := tree(t)
	out := filepath.Join(t.TempDir(), "out")
	b := &fakeBox{busyUps: 1, codes: map[string][]int{"buy.yaml": {11}, "home.yaml": {1, 0}}}
	o := &suite.Options{Dir: dir, App: "X", Config: filepath.Join(dir, "config.yaml"), Output: out, Devices: 2, Pins: []string{"e2e/buy.yaml"}}
	code, s := runSuite(t, b, o)
	if code != 11 || s.Totals["passed"] != 2 || s.Totals["failed"] != 1 || s.Retried != 1 || !slices.Equal(s.Live, []string{"suite-1", "suite-2"}) {
		t.Fatalf("exit %d summary %+v", code, s)
	}
	if b.overlap {
		t.Error("two calls ran on one device at once")
	}
	// both devices come up at once, the up the box refused as busy is tried again, both go down at the end
	var ups, downs []string
	for _, c := range b.calls {
		switch c[1] {
		case "up":
			ups = append(ups, c[0])
		case "down":
			downs = append(downs, c[0])
		case "test":
			if c[0] == "" || !slices.Contains(c, "--flow-root") || c[slices.Index(c, "--flow-root")+1] != dir || c[slices.Index(c, "--app")+1] != "X" {
				t.Errorf("flow call %v", c)
			}
			if n := strings.TrimPrefix(c[0], "suite-"); !slices.Contains(c, "MAESTRO_SHARD_ID="+n) ||
				!slices.Contains(c, map[string]string{"1": "MAESTRO_SHARD_INDEX=0", "2": "MAESTRO_SHARD_INDEX=1"}[n]) {
				t.Errorf("a flow on %s is not told which device of the suite it runs on: %v", c[0], c)
			}
		}
	}
	slices.Sort(ups)
	slices.Sort(downs)
	if len(ups) != 3 || ups[0] != "suite-1" || ups[2] != "suite-2" || !slices.Equal(downs, []string{"suite-1", "suite-2"}) {
		t.Errorf("ups %v downs %v", ups, downs)
	}
	for _, r := range s.Flows {
		if r.File == "e2e/buy.yaml" && (r.Name != "Bought" || r.Step != "1.2" || r.Cmd != "tapOn" || r.Error != "no Buy" || r.Status != "failed") {
			t.Errorf("failed row %+v", r)
		}
	}
	data, err := os.ReadFile(filepath.Join(out, "junit.xml")) //nolint:gosec // the test's own output
	if err != nil {
		t.Fatal(err)
	}
	var junit struct {
		Suites []struct {
			Cases []struct {
				Failure *struct{} `xml:"failure"`
				Name    string    `xml:"name,attr"`
			} `xml:"testcase"`
			Tests    int `xml:"tests,attr"`
			Failures int `xml:"failures,attr"`
		} `xml:"testsuite"`
	}
	if err = xml.Unmarshal(data, &junit); err != nil || len(junit.Suites) != 1 || junit.Suites[0].Tests != 3 || junit.Suites[0].Failures != 1 {
		t.Fatalf("junit %s %v", data, err)
	}
	var written suite.Summary
	data, err = os.ReadFile(filepath.Join(out, "summary.json")) //nolint:gosec // the test's own output
	if err != nil || json.Unmarshal(data, &written) != nil || len(written.Flows) != 3 {
		t.Errorf("summary.json %s %v", data, err)
	}
	if _, err = os.Stat(filepath.Join(out, "summary.txt")); err != nil {
		t.Error(err)
	}
}

func TestRunExitsAsOneFlowDoes(t *testing.T) {
	dir := tree(t)
	cfg := filepath.Join(dir, "config.yaml")
	for name, c := range map[string]struct {
		codes map[string][]int
		want  int
	}{
		"all passed":             {nil, 0},
		"a step failed":          {map[string][]int{"deep.yaml": {11}}, 11},
		"a flow refused":         {map[string][]int{"deep.yaml": {2}}, 2},
		"infra twice is infra":   {map[string][]int{"deep.yaml": {5, 5}, "home.yaml": {11}}, 5},
		"infra once then passed": {map[string][]int{"deep.yaml": {5, 0}}, 0},
	} {
		b := &fakeBox{codes: c.codes}
		code, _ := runSuite(t, b, &suite.Options{Dir: dir, App: "X", Config: cfg, Output: filepath.Join(t.TempDir(), "o"), Devices: 2})
		if code != c.want {
			t.Errorf("%s: exit %d, want %d", name, code, c.want)
		}
	}
	b := &fakeBox{busyUps: 100}
	code, s := runSuite(t, b, &suite.Options{Dir: dir, App: "X", Config: cfg, Output: filepath.Join(t.TempDir(), "o"), Devices: 1})
	if code != 3 || s.Totals["not-run"] != 3 || len(s.Ups) != 1 || s.Ups[0].Tries != 13 {
		t.Errorf("no device: exit %d %+v", code, s)
	}
}

func TestDryRunChecksEveryFlowWithoutDevices(t *testing.T) {
	dir := tree(t)
	b := &fakeBox{codes: map[string][]int{"home.yaml": {2}}}
	code, s := runSuite(t, b, &suite.Options{Dir: dir, Config: filepath.Join(dir, "config.yaml"), Output: filepath.Join(t.TempDir(), "o"), DryRun: true, Devices: 1})
	if code != 2 || s.Totals["invalid"] != 1 || len(s.Ups) != 0 {
		t.Fatalf("exit %d %+v", code, s)
	}
	for _, c := range b.calls {
		if c[0] != "" || c[1] != "test" || !slices.Contains(c, "--dry-run") || slices.Contains(c, "--app") {
			t.Errorf("dry-run call %v", c)
		}
	}
}

// A suite of n top-level flows, f01.yaml .. fNN.yaml, without a config.
func flatTree(t *testing.T, n int) string {
	dir := filepath.Join(t.TempDir(), ".maestro")
	for i := 1; i <= n; i++ {
		put(t, filepath.Join(dir, fmt.Sprintf("f%02d.yaml", i)), "appId: x\n---\n- back\n")
	}
	return dir
}

// flowCalls is the flow calls of each device.
func (b *fakeBox) flowCalls() map[string]int {
	calls := map[string]int{}
	for _, c := range b.calls {
		if c[1] == "test" {
			calls[c[0]]++
		}
	}
	return calls
}

func (b *fakeBox) downs() []string {
	var downs []string
	for _, c := range b.calls {
		if c[1] == "down" {
			downs = append(downs, c[0])
		}
	}
	slices.Sort(downs)
	return downs
}

// REVIEW #2195 finding 1: a device whose calls fail at once took a flow every few ms and marked 18 of 20 flows infra while the
// healthy device sat idle. Its infra tries now go to the healthy device, and it stops taking flows after two in a row.
func TestABrokenDeviceStopsTakingFlowsAndTheyRunOnTheHealthyOne(t *testing.T) {
	dir := flatTree(t, 20)
	b := &fakeBox{broken: map[string]int{"suite-2": 1}}
	code, s := runSuite(t, b, &suite.Options{Dir: dir, App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 2})
	if code != 0 || s.Totals["passed"] != 20 || b.flowCalls()["suite-2"] > 2 {
		t.Fatalf("exit %d totals %v flow calls %v", code, s.Totals, b.flowCalls())
	}
	for _, r := range s.Flows {
		if r.Device != "suite-1" || r.Attempts[len(r.Attempts)-1].Device != "suite-1" {
			t.Errorf("row %+v", r)
		}
		if len(r.Attempts) == 2 && r.Attempts[0].Device != "suite-2" {
			t.Errorf("a retry stayed on its device: %+v", r)
		}
	}
	if !slices.Equal(b.downs(), []string{"suite-1", "suite-2"}) {
		t.Errorf("downs %v", b.downs())
	}
}

// Pinned flows leave a broken first device too, still one after another.
func TestPinnedFlowsMoveOffABrokenFirstDevice(t *testing.T) {
	dir := flatTree(t, 6)
	b := &fakeBox{broken: map[string]int{"suite-1": 21}}
	code, s := runSuite(t, b, &suite.Options{Dir: dir, App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 3, Pins: []string{"f0[1-3].yaml"}})
	if code != 0 || s.Totals["passed"] != 6 || b.flowCalls()["suite-1"] > 2 || b.overlap {
		t.Fatalf("exit %d totals %v flow calls %v overlap %v", code, s.Totals, b.flowCalls(), b.overlap)
	}
	var pinned []string
	for _, c := range b.calls {
		if c[1] == "test" && c[0] != "suite-1" && slices.Contains([]string{"f01.yaml", "f02.yaml", "f03.yaml"}, filepath.Base(c[3])) {
			pinned = append(pinned, c[0]+" "+filepath.Base(c[3]))
		}
	}
	if len(pinned) != 3 || pinned[0][:7] != pinned[2][:7] {
		t.Errorf("pinned flows ran %v", pinned)
	}
}

// hostBusy is a box whose core refuses the first n flow calls before the flow begins, in the core's own answer.
func hostBusy(b *fakeBox, n int) suite.Caller {
	var mu sync.Mutex
	b.running = map[string]bool{}
	return func(ctx context.Context, device string, args []string, w io.Writer) (int, []byte) {
		mu.Lock()
		refuse := args[0] == "test" && n != 0
		if refuse {
			n--
		}
		mu.Unlock()
		if refuse {
			return 22, []byte(`{"cmd":"test","error":"device-failed","message":"could not start the command: the flow's folder could not be made","why":"host-busy","ok":false}`)
		}
		return b.call(ctx, device, args, w)
	}
}

// A host that will not start any flow for a while says nothing about the devices: they took two such refusals each for their own
// fault, and one device of four ran a whole suite. The calls are asked again, and no flow loses a try to them.
func TestAHostThatRefusesFlowsForAWhileCostsNoDeviceAndNoTry(t *testing.T) {
	b := &fakeBox{}
	env := suite.Env{Call: hostBusy(b, 12), Say: func(string) {}, Now: time.Now, HostPause: 5 * time.Millisecond, HostWait: time.Minute}
	o := &suite.Options{Dir: flatTree(t, 30), App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 3}
	code, s := runEnv(t.Context(), t, o, env)
	if code != 0 || s.Totals["passed"] != 30 || s.Ran != 3 {
		t.Fatalf("exit %d totals %v ran %d, flow calls %v", code, s.Totals, s.Ran, b.flowCalls())
	}
	for _, r := range s.Flows {
		if len(r.Attempts) != 1 {
			t.Errorf("%s: a refusal counted as a try: %+v", r.File, r.Attempts)
		}
	}
}

// The wait for such a host ends: its refusals are the flows' results then, and still no device's fault.
func TestTheWaitForAHostThatRefusesEveryFlowIsBounded(t *testing.T) {
	b := &fakeBox{}
	var said []string
	var mu sync.Mutex
	say := func(line string) { mu.Lock(); defer mu.Unlock(); said = append(said, line) }
	env := suite.Env{Call: hostBusy(b, -1), Say: say, Now: time.Now, HostPause: 5 * time.Millisecond, HostWait: 50 * time.Millisecond}
	o := &suite.Options{Dir: flatTree(t, 30), App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 3}
	code, s := runEnv(t.Context(), t, o, env)
	if code != 22 || s.Totals["infra"] != 30 || s.WallS > 20 {
		t.Fatalf("exit %d totals %v wall %.1f", code, s.Totals, s.WallS)
	}
	all := strings.Join(said, "\n")
	if strings.Contains(all, "takes no more") || strings.Count(all, "WAIT ") != 1 {
		t.Errorf("said:\n%s", all)
	}
}

// The last healthy device keeps running: with one device, every flow still gets its two tries, so a wrong guess never leaves a
// flow unrun.
func TestTheLastDeviceIsNeverQuarantined(t *testing.T) {
	dir := flatTree(t, 3)
	b := &fakeBox{broken: map[string]int{"suite-1": 1}}
	code, s := runSuite(t, b, &suite.Options{Dir: dir, App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 1})
	if code != 1 || s.Totals["infra"] != 3 || b.flowCalls()["suite-1"] != 6 {
		t.Fatalf("exit %d totals %v flow calls %v", code, s.Totals, b.flowCalls())
	}
}

// A down that hangs kept every device after it up, and the suite's answer waited for it alone.
func TestADownThatHangsHoldsNoOtherDeviceUp(t *testing.T) {
	b := &fakeBox{running: map[string]bool{}}
	other := make(chan struct{})
	call := func(ctx context.Context, device string, args []string, progress io.Writer) (int, []byte) {
		if args[0] == "down" && device == "suite-1" {
			select {
			case <-other:
			case <-time.After(5 * time.Second):
				t.Error("suite-2 was not taken down while the down of suite-1 ran")
			}
		}
		if args[0] == "down" && device == "suite-2" {
			close(other)
		}
		return b.call(ctx, device, args, progress)
	}
	code, s := runCall(t.Context(), t, &suite.Options{Dir: flatTree(t, 4), App: "X", Output: filepath.Join(t.TempDir(), "out"), Devices: 2}, call)
	if code != 0 || s.Totals["passed"] != 4 {
		t.Errorf("exit %d totals %v", code, s.Totals)
	}
}

// REVIEW #2195 finding 2: a device whose up failed or was interrupted half way was never downed.
func TestEveryDeviceWhoseUpWasTriedGoesDown(t *testing.T) {
	dir := flatTree(t, 3)
	b := &fakeBox{upCodes: map[string]int{"suite-2": 5}}
	code, s := runSuite(t, b, &suite.Options{Dir: dir, App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 3})
	if code != 0 || s.Totals["passed"] != 3 || !slices.Equal(b.downs(), []string{"suite-1", "suite-2", "suite-3"}) {
		t.Errorf("failed up: exit %d downs %v", code, b.downs())
	}
	ctx, cancel := context.WithCancel(t.Context())
	b = &fakeBox{running: map[string]bool{}, onUp: func(device string) {
		if device == "suite-2" {
			cancel() // Ctrl-C during suite-2's up, while the others come up too
		}
	}}
	// Enough flows that the interrupt finds some not run.
	o := &suite.Options{Dir: flatTree(t, 20), App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 3}
	b.upCodes = map[string]int{"suite-2": 130}
	code, _ = runCall(ctx, t, o, b.call)
	// Every up started at once, so every device goes down, the one whose up was interrupted too.
	if code != 130 || !slices.Equal(b.downs(), []string{"suite-1", "suite-2", "suite-3"}) {
		t.Errorf("interrupted up: exit %d downs %v", code, b.downs())
	}
}

// REVIEW #2431 finding 1: a broken first device holds its retries for the next device; when that device's up fails, the end of the
// ups must wake it, or the suite never ends.
func TestABrokenFirstDeviceIsWokenWhenTheLastUpFails(t *testing.T) {
	// suite-1 burns its first tries during suite-2's slow up, then waits for it; that up fails.
	b := &fakeBox{running: map[string]bool{}, broken: map[string]int{"suite-1": 1}, upCodes: map[string]int{"suite-2": 5},
		upDelay: map[string]time.Duration{"suite-2": 300 * time.Millisecond}}
	code, s := runCall(t.Context(), t, &suite.Options{Dir: flatTree(t, 3), App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 2},
		b.call)
	if code != 1 || s.Totals["infra"] != 3 || b.flowCalls()["suite-1"] != 6 {
		t.Fatalf("exit %d totals %v flow calls %v", code, s.Totals, b.flowCalls())
	}
}

// REVIEW #2195 finding 2: SIGTERM (docker stop, a CI cancel, timeout(1)) killed the front with no downs at all.
// The devices of a suite keep their names, and an app's scene with them: each call says that a test begins (appdata.py, begins_a_test).
func TestASuitesCallsSayThatATestBegins(t *testing.T) {
	var mu sync.Mutex
	verbs := map[string]bool{}
	call := func(ctx context.Context, _ string, args []string, _ io.Writer) (int, []byte) {
		mu.Lock()
		defer mu.Unlock()
		verbs[args[0]] = true
		if !slices.Equal(selfcall.Env(ctx), []string{"FROSTLINE_KEPT_SCENE=0"}) {
			t.Errorf("%q says %q", args, selfcall.Env(ctx))
		}
		return 0, []byte(`{"ok":true}`)
	}
	code, handled := suite.Route(t.Context(), []string{"test", "flow", flatTree(t, 2), "--app", "X", "--output", filepath.Join(t.TempDir(), "o")},
		suite.Front{Stdout: io.Discard, Stderr: io.Discard, Call: noLoad(call), Refuse: func(_, m string, _ nextstep.Step, c int) int { t.Error(m); return c },
			Failure: func(err error) int { t.Error(err); return 1 }})
	if !handled || code != 0 || !verbs["up"] || !verbs["test"] {
		t.Errorf("exit %d handled %v calls %v", code, handled, verbs)
	}
}

func TestSIGTERMStopsTheFlowsAndTakesTheDevicesDown(t *testing.T) {
	dir := flatTree(t, 4)
	var mu sync.Mutex
	var downs []string
	var once sync.Once
	// A device may run flows before the other's up was called: the signal waits for suite-2's up, so both devices have one to undo.
	bothUp := make(chan struct{})
	call := func(ctx context.Context, device string, args []string, _ io.Writer) (int, []byte) {
		switch args[0] {
		case "up":
			if device == "suite-2" {
				close(bothUp)
			}
			return 0, []byte(`{"ok":true}`)
		case "down":
			mu.Lock()
			downs = append(downs, device)
			mu.Unlock()
			return 0, []byte(`{"ok":true}`)
		}
		<-bothUp
		once.Do(func() { _ = syscall.Kill(syscall.Getpid(), syscall.SIGTERM) })
		select {
		case <-ctx.Done():
			return 130, []byte(`{"ok":false,"message":"interrupted"}`)
		case <-time.After(10 * time.Second):
			return 0, []byte(`{"ok":true}`)
		}
	}
	var stdout, stderr strings.Builder
	code, handled := suite.Route(t.Context(), []string{"test", "flow", dir, "--app", "X", "--devices", "2", "--output", filepath.Join(t.TempDir(), "o")},
		suite.Front{Stdout: &stdout, Stderr: &stderr, Call: noLoad(call), Refuse: func(_, m string, _ nextstep.Step, c int) int { t.Error(m); return c },
			Failure: func(err error) int { t.Error(err); return 1 }})
	slices.Sort(downs)
	if !handled || code != 130 || !slices.Equal(downs, []string{"suite-1", "suite-2"}) {
		t.Errorf("exit %d handled %v downs %v\n%s", code, handled, downs, stderr.String())
	}
}

// runCall runs the suite with a scripted call, and fails when it does not end within 10 s. The box has no load readout, so the
// devices start at once.
func runCall(ctx context.Context, t *testing.T, o *suite.Options, call suite.Caller) (int, *suite.Summary) {
	t.Helper()
	return runEnv(ctx, t, o, suite.Env{Call: noLoad(call), Say: func(string) {}, Now: time.Now, UpPause: time.Millisecond})
}

// noLoad answers doctor as a box with no load readout (a core without a load reader), and passes every other call to call.
func noLoad(call suite.Caller) suite.Caller {
	return func(ctx context.Context, device string, args []string, progress io.Writer) (int, []byte) {
		if args[0] == "doctor" {
			return 0, []byte(`{"ok":true,"cmd":"doctor"}`)
		}
		return call(ctx, device, args, progress)
	}
}

func runEnv(ctx context.Context, t *testing.T, o *suite.Options, env suite.Env) (int, *suite.Summary) {
	t.Helper()
	flows, err := suite.Select(o)
	if err != nil {
		t.Fatal(err)
	}
	type result struct {
		s    *suite.Summary
		err  error
		code int
	}
	done := make(chan result, 1)
	go func() {
		code, s, err := suite.Run(ctx, o, flows, env)
		done <- result{s, err, code}
	}()
	select {
	case r := <-done:
		if r.err != nil {
			t.Fatal(r.err)
		}
		return r.code, r.s
	case <-time.After(10 * time.Second):
		t.Fatal("the suite did not end")
	}
	return 0, nil
}

// A retry that arrives after the other device emptied the queue still runs there: a device stops only when nothing is left
// running either.
func TestARetryAfterTheQueueEmptiedStillRuns(t *testing.T) {
	dir := flatTree(t, 2)
	var mu sync.Mutex
	tries := map[string]int{}
	call := func(_ context.Context, _ string, args []string, _ io.Writer) (int, []byte) {
		if args[0] != "test" {
			return 0, []byte(`{"ok":true}`)
		}
		f := filepath.Base(args[2])
		mu.Lock()
		tries[f]++
		n := tries[f]
		mu.Unlock()
		if f == "f01.yaml" && n == 1 {
			time.Sleep(200 * time.Millisecond) // the other device has run f02 and found the queue empty by now
			return 1, []byte(`{"ok":false,"message":"gone"}`)
		}
		time.Sleep(5 * time.Millisecond)
		return 0, []byte(`{"ok":true}`)
	}
	code, s := runCall(t.Context(), t, &suite.Options{Dir: dir, App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 2}, call)
	r := s.Flows[0]
	if code != 0 || len(r.Attempts) != 2 || r.Attempts[0].Device == r.Attempts[1].Device {
		t.Fatalf("exit %d row %+v", code, r)
	}
}

// Interrupted while a retry waits for another device: the flow keeps its try in its row, and the suite exits 130.
func TestAnInterruptWithARetryWaitingKeepsTheTryAndExits130(t *testing.T) {
	dir := flatTree(t, 2)
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	f02 := make(chan struct{})
	var once sync.Once
	call := func(c context.Context, _ string, args []string, _ io.Writer) (int, []byte) {
		if args[0] != "test" {
			return 0, []byte(`{"ok":true}`)
		}
		if filepath.Base(args[2]) == "f01.yaml" {
			<-f02 // the other device holds f02 before f01 ends, so f01's retry can only wait
			time.AfterFunc(100*time.Millisecond, cancel)
			return 1, []byte(`{"ok":false,"message":"gone"}`)
		}
		once.Do(func() { close(f02) })
		<-c.Done() // f02 holds its device until the interrupt
		return 130, []byte(`{"ok":false,"message":"interrupted"}`)
	}
	code, s := runCall(ctx, t, &suite.Options{Dir: dir, App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 2}, call)
	if code != 130 || s.Flows[0].Status != "infra" || len(s.Flows[0].Attempts) != 1 {
		t.Fatalf("exit %d row %+v", code, s.Flows[0])
	}
}

// A device runs flows as soon as its own up is done: suite-1 takes the first flow while suite-2 and suite-3 are still coming up,
// instead of sitting idle until every up has finished.
func TestADeviceRunsFlowsWhileTheNextOnesComeUp(t *testing.T) {
	dir := flatTree(t, 6)
	var mu sync.Mutex
	var calls []string
	flowStarted := make(chan struct{})
	// A suite that waits for every up before any flow would wait for suite-2 and suite-3 forever: they give up just inside
	// runCall's own 10 s bound, so such a suite fails on the order below.
	noFlow := make(chan struct{})
	giveUp := time.AfterFunc(8*time.Second, func() { close(noFlow) })
	defer giveUp.Stop()
	var once sync.Once
	call := func(_ context.Context, device string, args []string, _ io.Writer) (int, []byte) {
		mu.Lock()
		calls = append(calls, device+" "+args[0])
		mu.Unlock()
		switch args[0] {
		case "up":
			switch device {
			case "suite-1": // takes long enough that a flows' time counted from the start of the suite shows
				time.Sleep(200 * time.Millisecond)
			case "suite-2": // ends once a flow started
				select {
				case <-flowStarted:
				case <-noFlow:
				}
			case "suite-3": // a slow up: still going 600 ms after the first flow started, however late that start comes
				select { // ordered by the flow itself, not by sleeps racing on a loaded box (12-09: 600 ms lost to 200 ms + a flow)
				case <-flowStarted:
				case <-noFlow:
				}
				time.Sleep(600 * time.Millisecond)
			}
			mu.Lock()
			calls = append(calls, device+" up-done")
			mu.Unlock()
			return 0, []byte(`{"ok":true}`)
		case "down":
			return 0, []byte(`{"ok":true}`)
		}
		once.Do(func() { close(flowStarted) })
		time.Sleep(5 * time.Millisecond)
		return 0, []byte(`{"ok":true}`)
	}
	code, s := runCall(t.Context(), t, &suite.Options{Dir: dir, App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 3}, call)
	firstFlow := slices.IndexFunc(calls, func(c string) bool { return strings.HasSuffix(c, " test") })
	up3 := slices.Index(calls, "suite-3 up-done")
	if firstFlow < 0 || up3 < 0 || firstFlow > up3 || firstFlow != slices.Index(calls, "suite-1 test") {
		t.Fatalf("the first flow started at call %d, suite-3 was up at call %d: %v", firstFlow, up3, calls)
	}
	var ups, downs []string
	for _, u := range s.Ups {
		ups = append(ups, u.Device)
	}
	for _, c := range calls {
		if strings.HasSuffix(c, " down") {
			downs = append(downs, strings.TrimSuffix(c, " down"))
		}
	}
	slices.Sort(downs)
	all := []string{"suite-1", "suite-2", "suite-3"}
	if code != 0 || s.Totals["passed"] != 6 || !slices.Equal(ups, all) || !slices.Equal(s.Live, all) || !slices.Equal(downs, all) {
		t.Errorf("exit %d totals %v ups %v live %v downs %v", code, s.Totals, ups, s.Live, downs)
	}
	// The flows' time began with suite-1's join, so it overlaps the ups' time by at least suite-3's slow up.
	if s.FlowsS+s.UpS < s.WallS+0.2 {
		t.Errorf("up %.1f s + flows %.1f s, wall %.1f s: the flows did not overlap the ups", s.UpS, s.FlowsS, s.WallS)
	}
	if s.FlowsS > s.WallS-s.Ups[0].Seconds+0.15 { // the summary's seconds are rounded to 0.1: allow that, plus float error
		t.Errorf("flows %.1f s, wall %.1f s, suite-1's up %.1f s: the flows' time began before suite-1 was up", s.FlowsS, s.WallS, s.Ups[0].Seconds)
	}
}

// The devices come up at once: the core starts devices in parallel. MEASURED on an 8-vCPU box: 4 ups one after another took ~50 s,
// at once 18 s (8 ups: ~101 s against 29 s). The summary still lists the ups in device order.
func TestTheDevicesComeUpAtOnce(t *testing.T) {
	var mu sync.Mutex
	upping, most := 0, 0
	call := func(_ context.Context, device string, args []string, progress io.Writer) (int, []byte) {
		switch args[0] {
		case "up":
			_, _ = fmt.Fprintf(progress, "frostline up: booting %s\n", device)
			mu.Lock()
			upping++
			slow := device == "suite-1" // the first device comes up last: Live must still be in device order
			mu.Unlock()
			if slow {
				time.Sleep(50 * time.Millisecond)
			}
			mu.Lock()
			most = max(most, upping)
			mu.Unlock()
			time.Sleep(100 * time.Millisecond)
			mu.Lock()
			upping--
			mu.Unlock()
			return 0, []byte(`{"ok":true}`)
		case "down":
			return 0, []byte(`{"ok":true}`)
		}
		time.Sleep(5 * time.Millisecond)
		return 0, []byte(`{"ok":true}`)
	}
	out := filepath.Join(t.TempDir(), "o")
	code, s := runCall(t.Context(), t, &suite.Options{Dir: flatTree(t, 6), App: "X", Output: out, Devices: 3}, call)
	var ups []string
	for _, u := range s.Ups {
		ups = append(ups, u.Device)
	}
	all := []string{"suite-1", "suite-2", "suite-3"}
	if code != 0 || most != 3 || !slices.Equal(ups, all) || !slices.Equal(s.Live, all) {
		t.Fatalf("exit %d, at most %d ups at once (want 3), ups %v live %v", code, most, ups, s.Live)
	}
	// Each up's progress is in its own log: lines of ups that run at once would not say which device they belong to.
	for _, d := range all {
		if log, err := os.ReadFile(filepath.Join(out, "up-"+d+".log")); err != nil || string(log) != "frostline up: booting "+d+"\n" { //nolint:gosec // the test's own output
			t.Errorf("%s's up log %q %v", d, log, err)
		}
	}
}

// Interrupted before the first up: no device is started (so none is taken down), and the exit says interrupted.
func TestAnInterruptBeforeTheUpsStartsNothing(t *testing.T) {
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	var mu sync.Mutex
	var calls []string
	call := func(_ context.Context, device string, args []string, _ io.Writer) (int, []byte) {
		mu.Lock()
		calls = append(calls, device+" "+args[0])
		mu.Unlock()
		return 0, []byte(`{"ok":true}`)
	}
	code, s := runCall(ctx, t, &suite.Options{Dir: flatTree(t, 2), App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 3}, call)
	if code != 130 || len(calls) != 0 || len(s.Ups) != 0 {
		t.Fatalf("exit %d calls %v ups %+v", code, calls, s.Ups)
	}
}

// An up that fails because the suite was interrupted exits 130, not with that up's own code: the caller stopped the suite.
func TestAnInterruptedUpExitsInterrupted(t *testing.T) {
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	call := func(_ context.Context, _ string, args []string, _ io.Writer) (int, []byte) {
		if args[0] == "up" {
			cancel()
			return 1, []byte(`{"ok":false,"message":"interrupted half way"}`)
		}
		return 0, []byte(`{"ok":true}`)
	}
	code, s := runCall(ctx, t, &suite.Options{Dir: flatTree(t, 2), App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 1}, call)
	if code != 130 || len(s.Ups) != 1 || s.Ups[0].Code != 1 {
		t.Fatalf("exit %d ups %+v", code, s.Ups)
	}
}

// A suite may name the phone and the iOS of its devices: every up has the two words as `frostline up` takes them, and no flow call has
// them. A device that is already up may be another phone, which relaunch --app would keep: it goes down first.
func TestASuiteStartsThePhoneAndTheIOSItNames(t *testing.T) {
	dir := tree(t)
	parsed, _, problem := suite.Parse([]string{dir, "--app", "X", "--devices", "2", "--device-type", "iphone-duo-closed", "--runtime=27.2-duo", "--adopt-up"}, dir)
	named := []string{"--device-type", "iphone-duo-closed", "--runtime", "27.2-duo"}
	if problem != nil || !slices.Equal(parsed.Up, named) || len(parsed.Pass) != 0 {
		t.Fatalf("%+v %+v", parsed, problem)
	}
	parsed.Output = filepath.Join(t.TempDir(), "out")
	b := &fakeBox{live: map[string]bool{"suite-1": true}}
	if code, s := runSuite(t, b, &parsed); code != 0 || s.Totals["passed"] != 3 {
		t.Fatalf("exit %d %+v", code, s)
	}
	var first []string
	for _, call := range b.calls {
		switch {
		case call[1] == "up" && !slices.Equal(call[len(call)-6:], append(named[:4:4], call[len(call)-2:]...)) && !slices.Equal(call[len(call)-4:], named):
			t.Errorf("up without the phone or the iOS: %v", call)
		case call[1] == "test" && (slices.Contains(call, "--device-type") || slices.Contains(call, "--runtime")):
			t.Errorf("a flow call names them: %v", call)
		case call[1] == "relaunch":
			t.Errorf("a phone of another kind was kept: %v", call)
		}
		if call[0] == "suite-1" && len(first) < 3 {
			first = append(first, call[1])
		}
	}
	if !slices.Equal(first, []string{"up", "down", "up"}) {
		t.Errorf("suite-1, which was up: %v", first)
	}
}

// With --adopt-up, a device that is already up with the app (a CI job starts the suite's devices during its build, before it adds
// the new build) is moved to the app's new build with relaunch --app before it takes a flow; one whose relaunch is refused is taken down and
// brought up again; one still up after its down takes no flow. A device joins the pool as its own up ends, so a suite-2 that comes up after
// suite-1 has run every flow takes none: its calls are read until its first flow or the suite's own down at the end, whichever comes first.
func TestADeviceAlreadyUpIsMovedToTheNewBuildBeforeItsFlows(t *testing.T) {
	dir := tree(t)
	for _, c := range []struct {
		relaunch map[string]int
		name     string
		want     []string // suite-2's calls before its first flow or the suite's own down
		live     []string
		stuck    bool
	}{
		{name: "relaunched", want: []string{"up", "relaunch"}, live: []string{"suite-1", "suite-2"}},
		{name: "relaunch refused", relaunch: map[string]int{"suite-2": 2}, want: []string{"up", "relaunch", "down", "up"},
			live: []string{"suite-1", "suite-2"}},
		{name: "still up after its down", relaunch: map[string]int{"suite-2": 2}, stuck: true,
			want: []string{"up", "relaunch", "down", "up"}, live: []string{"suite-1"}}, // no flow
	} {
		t.Run(c.name, func(t *testing.T) {
			b := &fakeBox{live: map[string]bool{"suite-1": true, "suite-2": true}, relaunch: c.relaunch, stuck: c.stuck}
			o := &suite.Options{Dir: dir, App: "X", Config: filepath.Join(dir, "config.yaml"), Output: filepath.Join(t.TempDir(), "out"), Devices: 2,
				AdoptUp: true}
			code, s := runSuite(t, b, o)
			if code != 0 || s.Totals["passed"] != 3 || !slices.Equal(s.Live, c.live) {
				t.Fatalf("exit %d live %v summary %+v", code, s.Live, s)
			}
			var before []string
			flowed := false
			for _, call := range b.calls {
				if call[0] != "suite-2" {
					continue
				}
				if call[1] == "test" || slices.Equal(call, []string{"suite-2", "down"}) { // its first flow, or the suite's own down
					flowed = call[1] == "test"
					break
				}
				before = append(before, call[1])
				if call[1] == "down" && len(before) < len(c.want) && !slices.Equal(call, []string{"suite-2", "down", "--wait"}) {
					t.Errorf("down call %v, want down --wait", call)
				}
				if call[1] == "relaunch" && (len(call) != 4 || call[2] != "--app" || call[3] != "X") {
					t.Errorf("relaunch call %v", call)
				}
			}
			if !slices.Equal(before, c.want) {
				t.Errorf("suite-2 before its flows: %v, want %v", before, c.want)
			}
			if c.stuck && flowed {
				t.Errorf("suite-2 still up after its down took a flow")
			}
			if up := s.Ups[1]; up.Relaunched != (c.name == "relaunched") || (c.stuck && up.Code == 0) {
				t.Errorf("suite-2's up %+v", up)
			}
			if !s.Ups[0].Relaunched {
				t.Errorf("suite-1's up %+v: not relaunched", s.Ups[0])
			}
		})
	}
}

// A device whose own session is still starting is not moved: its up is tried again as any busy up is.
func TestADeviceStillStartingIsWaitedForNotRelaunched(t *testing.T) {
	dir := tree(t)
	b := &fakeBox{starting: map[string]int{"suite-1": 1}}
	o := &suite.Options{Dir: dir, App: "X", Config: filepath.Join(dir, "config.yaml"), Output: filepath.Join(t.TempDir(), "out"), Devices: 1, AdoptUp: true}
	code, s := runSuite(t, b, o)
	if code != 0 || len(s.Ups) != 1 || s.Ups[0].Tries != 2 || s.Ups[0].Relaunched {
		t.Fatalf("exit %d ups %+v", code, s.Ups)
	}
	for _, c := range b.calls {
		if c[1] == "relaunch" || c[1] == "down" && c[0] == "suite-1" && c[len(c)-1] == "--wait" {
			t.Errorf("call %v", c)
		}
	}
}

// Only a busy up whose own session holds this device, ready, is a device to relaunch: a busy answer with no session (every device
// in use) or naming another device is retried as busy, never relaunched or taken down.
func TestABusyUpOfAnotherKindIsNotRelaunched(t *testing.T) {
	for _, c := range []struct{ name, answer string }{
		{"no session", `{"error":"busy","holders":[{"device":"suite-1","state":"ready"}]}`},
		{"another device", `{"error":"busy","holders":[{"device":"suite-9","state":"ready"}],"session":"agent-1-suite-9"}`},
	} {
		t.Run(c.name, func(t *testing.T) {
			var calls [][]string
			refused := false
			call := func(_ context.Context, device string, args []string, _ io.Writer) (int, []byte) {
				calls = append(calls, append([]string{device}, args...))
				if args[0] == "up" && !refused {
					refused = true
					return 3, []byte(c.answer)
				}
				return 0, []byte(`{"ok":true}`)
			}
			dir := tree(t)
			o := &suite.Options{Dir: dir, App: "X", Config: filepath.Join(dir, "config.yaml"), Output: filepath.Join(t.TempDir(), "out"), Devices: 1,
				AdoptUp: true}
			code, s := runCall(t.Context(), t, o, call)
			if code != 0 || s.Ups[0].Tries != 2 || s.Ups[0].Relaunched {
				t.Fatalf("exit %d ups %+v", code, s.Ups)
			}
			for _, k := range calls[:2] {
				if k[1] != "up" {
					t.Errorf("calls %v: want two ups first", calls)
				}
			}
		})
	}
}

// Without --adopt-up a device that is already up and ready is busy like any other, as before the takeover existed: its up is tried
// again and fails, and it is never relaunched or taken down (with --wait) and never takes a flow. Nothing tells a device this job
// started apart from one another job of the same account is using, so the takeover is only for the job that asked for it.
func TestADeviceAlreadyUpIsNotTakenOverWithoutAdoptUp(t *testing.T) {
	dir := tree(t)
	b := &fakeBox{live: map[string]bool{"suite-1": true}}
	o := &suite.Options{Dir: dir, App: "X", Config: filepath.Join(dir, "config.yaml"), Output: filepath.Join(t.TempDir(), "out"), Devices: 1}
	code, s := runSuite(t, b, o)
	if code == 0 || len(s.Ups) != 1 || s.Ups[0].Code == 0 || s.Ups[0].Relaunched || s.Ups[0].Tries != 13 {
		t.Fatalf("exit %d ups %+v", code, s.Ups)
	}
	ups := 0
	for _, c := range b.calls {
		switch {
		case c[1] == "up":
			ups++
		case c[1] == "relaunch" || c[1] == "test" || slices.Equal(c, []string{"suite-1", "down", "--wait"}):
			t.Errorf("call %v without --adopt-up", c)
		}
	}
	if ups != 13 {
		t.Errorf("%d ups, want 13 (the busy retries)", ups)
	}
}

// --adopt-up is a suite's flag: it makes the call a suite, and the parsed options carry it.
func TestAdoptUpIsASuiteFlag(t *testing.T) {
	dir := tree(t)
	o, isSuite, err := suite.Parse([]string{dir, "--app", "X", "--adopt-up"}, dir)
	if err != nil || !isSuite || !o.AdoptUp {
		t.Fatalf("suite %v err %v options %+v", isSuite, err, o)
	}
	if o, _, _ := suite.Parse([]string{dir, "--app", "X"}, dir); o.AdoptUp {
		t.Fatal("AdoptUp without the flag")
	}
	if _, isSuite, err := suite.Parse([]string{filepath.Join(dir, "e2e", "buy.yaml"), "--adopt-up"}, dir); !isSuite || err == nil {
		t.Fatalf("a flow file with --adopt-up: suite %v err %v", isSuite, err)
	}
}

// A relaunch that ends because the run was interrupted is neither a refusal nor a reason for a down: the device's up ends there,
// with no "refused the new build" line and no down --wait (the suite's own down at the end still runs).
func TestAnInterruptedRelaunchIsNotTakenDown(t *testing.T) {
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	var mu sync.Mutex
	var calls [][]string
	var said []string
	call := func(_ context.Context, device string, args []string, _ io.Writer) (int, []byte) {
		mu.Lock()
		defer mu.Unlock()
		calls = append(calls, append([]string{device}, args...))
		switch args[0] {
		case "up":
			return 3, []byte(`{"error":"busy","holders":[{"device":"` + device + `","state":"ready"}],"session":"agent-1-` + device + `"}`)
		case "relaunch":
			cancel()
			return 130, []byte(`{"ok":false,"error":"interrupted","message":"interrupted"}`)
		}
		return 0, []byte(`{"ok":true}`)
	}
	dir := tree(t)
	o := &suite.Options{Dir: dir, App: "X", Config: filepath.Join(dir, "config.yaml"), Output: filepath.Join(t.TempDir(), "out"), Devices: 1, AdoptUp: true}
	flows, err := suite.Select(o)
	if err != nil {
		t.Fatal(err)
	}
	say := func(line string) { mu.Lock(); said = append(said, line); mu.Unlock() }
	code, s, err := suite.Run(ctx, o, flows, suite.Env{Call: call, Say: say, Now: time.Now, UpPause: time.Millisecond})
	if err != nil || code != 130 || len(s.Ups) != 1 || s.Ups[0].Code == 0 || s.Ups[0].Relaunched {
		t.Fatalf("exit %d err %v ups %+v", code, err, s.Ups)
	}
	for _, c := range calls {
		if slices.Equal(c, []string{"suite-1", "down", "--wait"}) || c[1] == "test" {
			t.Errorf("call %v after an interrupted relaunch", c)
		}
	}
	for _, line := range said {
		if strings.Contains(line, "refused the new build") {
			t.Errorf("said %q for an interrupted relaunch", line)
		}
	}
}

// A down --wait the box refuses (after a refused relaunch) fails the device: no second up and no flow on it.
func TestARefusedDownFailsTheDevice(t *testing.T) {
	var mu sync.Mutex
	var calls [][]string
	call := func(_ context.Context, device string, args []string, _ io.Writer) (int, []byte) {
		mu.Lock()
		defer mu.Unlock()
		calls = append(calls, append([]string{device}, args...))
		switch {
		case args[0] == "up":
			return 3, []byte(`{"error":"busy","holders":[{"device":"` + device + `","state":"ready"}],"session":"agent-1-` + device + `"}`)
		case args[0] == "relaunch":
			return 2, []byte(`{"ok":false,"error":"usage","message":"relaunch --app needs the device host"}`)
		case args[0] == "down" && len(args) > 1:
			return 1, []byte(`{"ok":false,"message":"the device did not stop"}`)
		}
		return 0, []byte(`{"ok":true}`)
	}
	dir := tree(t)
	o := &suite.Options{Dir: dir, App: "X", Config: filepath.Join(dir, "config.yaml"), Output: filepath.Join(t.TempDir(), "out"), Devices: 1, AdoptUp: true}
	code, s := runCall(t.Context(), t, o, call)
	if code == 0 || len(s.Ups) != 1 || s.Ups[0].Code == 0 || s.Ups[0].Error != "the device did not stop" {
		t.Fatalf("exit %d ups %+v", code, s.Ups)
	}
	ups := 0
	for _, c := range calls {
		if c[1] == "up" {
			ups++
		}
		if c[1] == "test" {
			t.Errorf("flow call %v on a device whose down was refused", c)
		}
	}
	if ups != 1 {
		t.Errorf("%d ups, want 1: calls %v", ups, calls)
	}
}

// A suite goes on with the devices that came up, and its answer says so: asked, ran (from the flows' own tries) and refused with
// the box's reason. MEASURED 12-17, 4.38.45 on 16 GB: 8 asked, 5 ran, and the summary said "devices": 8.
func TestTheSummarySaysHowManyDevicesRan(t *testing.T) {
	b := &fakeBox{upCodes: map[string]int{"suite-2": 4}}
	o := &suite.Options{Dir: flatTree(t, 8), App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 3}
	code, s := runSuite(t, b, o)
	want := []suite.Refusal{{Device: "suite-2", Reason: "up failed", Code: 4}}
	if code != 0 || s.Asked != 3 || s.Ran != 2 || !slices.Equal(s.Refused, want) {
		t.Fatalf("exit %d asked %d ran %d refused %v", code, s.Asked, s.Ran, s.Refused)
	}
	if w := s.Warning(); w != "warning: 2 of 3 devices ran flows; suite-2 did not come up: up failed" {
		t.Errorf("warning %q", w)
	}
	raw, err := os.ReadFile(filepath.Join(o.Output, "summary.json"))
	if err != nil {
		t.Fatal(err)
	}
	var got map[string]any
	if err := json.Unmarshal(raw, &got); err != nil || got["asked"] != 3.0 || got["ran"] != 2.0 || got["devices"] != nil {
		t.Errorf("summary.json asked %v ran %v devices %v (%v)", got["asked"], got["ran"], got["devices"], err)
	}
	if head := suite.Lines(s)[0]; !strings.Contains(head, "on 2 of 3 devices") {
		t.Errorf("summary.txt %q", head)
	}
}

func TestADeviceThatCameUpAndRanNothingIsNotCounted(t *testing.T) {
	_, s := runSuite(t, &fakeBox{}, &suite.Options{Dir: flatTree(t, 1), App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 2})
	if s.Ran != 1 || len(s.Live) != 2 || !strings.Contains(s.Warning(), "1 of 2 devices ran flows; the flows were all taken") {
		t.Errorf("ran %d live %v warning %q", s.Ran, s.Live, s.Warning())
	}
	if _, s = runSuite(t, &fakeBox{}, &suite.Options{Dir: flatTree(t, 8), App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 2}); s.Warning() != "" {
		t.Errorf("every device ran, and it warned: %q", s.Warning())
	}
}

// A box that is full while the first devices start has room once they are up: the refused up is asked again while the others run
// flows, and its device joins them.
func TestADeviceRefusedAsFullJoinsWhenThereIsRoom(t *testing.T) {
	b := &fakeBox{full: map[string]int{"suite-3": 2}}
	code, s := runSuite(t, b, &suite.Options{Dir: flatTree(t, 60), App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 3})
	if code != 0 || s.Ran != 3 || len(s.Refused) != 0 || s.Ups[2].Tries != 3 || s.Warning() != "" {
		t.Fatalf("exit %d ran %d refused %v up %+v warning %q", code, s.Ran, s.Refused, s.Ups[2], s.Warning())
	}
	if b.flowCalls()["suite-3"] == 0 || b.flowCalls()["suite-1"] == 0 {
		t.Errorf("flow calls %v", b.flowCalls())
	}
}

// The wait for room ends with the last waiting flow, and the suite does not wait for a device it has no flow for.
func TestTheWaitForRoomEndsWithTheFlows(t *testing.T) {
	b := &fakeBox{running: map[string]bool{}, full: map[string]int{"suite-2": -1}}
	env := suite.Env{Call: b.call, Say: func(string) {}, Now: time.Now, UpPause: time.Hour}
	o := &suite.Options{Dir: flatTree(t, 6), App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 2}
	code, s := runEnv(t.Context(), t, o, env)
	if code != 0 || s.Ran != 1 || s.WallS > 20 || len(s.Refused) != 1 || s.Refused[0].Code != 4 || s.Refused[0].Reason != "the box is full" {
		t.Fatalf("exit %d ran %d wall %.1f refused %+v", code, s.Ran, s.WallS, s.Refused)
	}
}

// Nothing of the suite's own can make room when none of its devices came up, and the administrator's count of devices is no room
// to wait for: both are told at once.
func TestARefusalNoWaitCanEndIsToldAtOnce(t *testing.T) {
	for name, b := range map[string]*fakeBox{
		"every device refused":      {full: map[string]int{"suite-1": -1, "suite-2": -1}},
		"the administrator's limit": {full: map[string]int{"suite-2": -1}, fullFor: "devices"},
	} {
		b.running = map[string]bool{}
		env := suite.Env{Call: b.call, Say: func(string) {}, Now: time.Now, UpPause: 20 * time.Millisecond}
		o := &suite.Options{Dir: flatTree(t, 40), App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 2}
		_, s := runEnv(t.Context(), t, o, env)
		if up := s.Ups[1]; up.Code != 4 || up.Waited > 1 || (b.fullFor != "" && up.Tries != 1) {
			t.Errorf("%s: %+v", name, up)
		}
	}
}

// The wait is bounded: a box that stays full is told so after RoomWait, and the other devices run the flows.
// An up that answers late (a box short of CPU) is cut at the limit too: the bound holds inside a try, not only between tries.
func TestTheWaitForRoomCutsAnUpThatHangs(t *testing.T) {
	b := &fakeBox{running: map[string]bool{}, full: map[string]int{"suite-2": 1}}
	var mu sync.Mutex
	ups := 0
	call := func(ctx context.Context, device string, args []string, w io.Writer) (int, []byte) {
		if device == "suite-2" && args[0] == "up" {
			mu.Lock()
			ups++
			n := ups
			mu.Unlock()
			if n > 1 { // the retry hangs until its context ends
				<-ctx.Done()
				return 1, []byte(`{"ok":false,"message":"interrupted"}`)
			}
		}
		return b.call(ctx, device, args, w)
	}
	env := suite.Env{Call: call, Say: func(string) {}, Now: time.Now, UpPause: time.Millisecond, RoomWait: 50 * time.Millisecond}
	o := &suite.Options{Dir: flatTree(t, 200), App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 2}
	code, s := runEnv(t.Context(), t, o, env)
	if code != 0 || s.Ran != 1 || s.Ups[1].Waited > 0.5 || s.Totals["passed"] != 200 || !strings.Contains(s.Ups[1].Error, "full") {
		t.Fatalf("exit %d ran %d up %+v", code, s.Ran, s.Ups[1])
	}
}

func TestTheWaitForRoomIsBounded(t *testing.T) {
	b := &fakeBox{running: map[string]bool{}, full: map[string]int{"suite-2": -1}}
	env := suite.Env{Call: b.call, Say: func(string) {}, Now: time.Now, UpPause: time.Millisecond, RoomWait: 20 * time.Millisecond}
	o := &suite.Options{Dir: flatTree(t, 60), App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 2}
	code, s := runEnv(t.Context(), t, o, env)
	if code != 0 || s.Ran != 1 || s.Ups[1].Waited > 0.2 || s.Totals["passed"] != 60 {
		t.Fatalf("exit %d ran %d up %+v", code, s.Ran, s.Ups[1])
	}
}

// roomEnv is an Env whose waits for CPU room are short.
func roomEnv(call suite.Caller, say func(string)) suite.Env {
	return suite.Env{Call: call, Say: say, Now: time.Now, UpPause: time.Millisecond, RoomPoll: time.Millisecond}
}

func TestTheNextDeviceStartsWhenTheCPUHasRoom(t *testing.T) {
	var mu sync.Mutex
	reads := 0
	b := &fakeBox{running: map[string]bool{}, psi: func() float64 { // over the line for the first 3 reads, then under
		mu.Lock()
		defer mu.Unlock()
		reads++
		if reads <= 3 {
			return 91
		}
		return 12
	}}
	var said []string
	say := func(l string) { mu.Lock(); said = append(said, l); mu.Unlock() }
	o := &suite.Options{Dir: flatTree(t, 400), App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 3}
	env := roomEnv(b.call, say)
	env.RoomPoll = 60 * time.Millisecond // 3 reads over the line: about 0.2 s of waiting, which the summary's tenths show
	code, s := runEnv(t.Context(), t, o, env)
	if code != 0 || len(s.Live) != 3 || s.Totals["passed"] != 400 {
		t.Fatalf("exit %d live %v totals %v", code, s.Live, s.Totals)
	}
	var ups []string // the devices start in order, one after another
	for _, c := range b.calls {
		if c[1] == "up" {
			ups = append(ups, c[0])
		}
	}
	if !slices.Equal(ups, []string{"suite-1", "suite-2", "suite-3"}) {
		t.Errorf("ups %v", ups)
	}
	all := strings.Join(said, "\n")
	if !strings.Contains(all, "up suite-2: waits for room: the box's CPU is busy: psi cpu some 91% over the last 10 s, and a device starts under 70% read 2 times in a row") ||
		!strings.Contains(all, "flows wait for a device") || !strings.Contains(all, "GiB of memory available") {
		t.Errorf("said:\n%s", all)
	}
	if s.Ups[1].Waited <= 0 || s.Ups[0].Waited != 0 {
		t.Errorf("ups %+v", s.Ups)
	}
}

// The box's pressure is high all along, but doctor says that the part that counts is not: another group's own CPU limit.
func TestThePressureOfAnotherGroupsCPULimitHoldsNoDevice(t *testing.T) {
	b := &fakeBox{running: map[string]bool{}, psi: func() float64 { return 97 }, counted: `"cpu_pressure":0.04,`}
	o := &suite.Options{Dir: flatTree(t, 400), App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 3}
	code, s := runEnv(t.Context(), t, o, roomEnv(b.call, func(l string) {
		if strings.Contains(l, "waits for room") {
			t.Errorf("a device waited: %s", l)
		}
	}))
	if code != 0 || len(s.Live) != 3 || s.Totals["passed"] != 400 {
		t.Fatalf("exit %d live %v totals %v", code, s.Live, s.Totals)
	}
}

func TestADeviceWithNoCPURoomIsNotStartedOnceTheFlowsAreTaken(t *testing.T) {
	b := &fakeBox{running: map[string]bool{}, psi: func() float64 { return 97 }}
	o := &suite.Options{Dir: flatTree(t, 30), App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 3}
	code, s := runEnv(t.Context(), t, o, roomEnv(b.call, func(string) {}))
	if code != 0 || s.Ran != 1 || s.Totals["passed"] != 30 || !slices.Equal(s.Live, []string{"suite-1"}) {
		t.Fatalf("exit %d ran %d live %v totals %v", code, s.Ran, s.Live, s.Totals)
	}
	for _, up := range s.Ups[1:] {
		if !up.Held || up.Code != 4 || !strings.Contains(up.Error, "psi cpu some 97%") && !strings.Contains(up.Error, "no flow was left") {
			t.Errorf("up %+v", up)
		}
	}
	if !strings.Contains(s.Ups[1].Error, "not started: the box's CPU is busy: psi cpu some 97%") {
		t.Errorf("up %+v", s.Ups[1])
	}
	for _, c := range b.calls {
		if (c[1] == "up" || c[1] == "down") && c[0] != "suite-1" {
			t.Errorf("a held device was started or taken down: %v", c)
		}
	}
	if l := strings.Join(suite.Lines(s), "\n"); !strings.Contains(l, "device suite-2 was not started: the box's CPU is busy") {
		t.Errorf("lines:\n%s", l)
	}
}

func TestABoxWithNoLoadReadoutStartsEveryDeviceAtOnce(t *testing.T) {
	b := &fakeBox{running: map[string]bool{}, upDelay: map[string]time.Duration{"suite-1": 300 * time.Millisecond}}
	env := suite.Env{Call: b.call, Say: func(string) {}, Now: time.Now, UpPause: time.Millisecond} // the default 10 s poll
	o := &suite.Options{Dir: flatTree(t, 20), App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 4}
	t0 := time.Now()
	code, s := runEnv(t.Context(), t, o, env)
	if code != 0 || len(s.Live) != 4 || time.Since(t0) > 5*time.Second {
		t.Fatalf("exit %d live %v in %s", code, s.Live, time.Since(t0))
	}
	doctors := 0
	for _, c := range b.calls {
		if c[1] == "doctor" {
			doctors++
		}
		if c[1] == "up" && slices.Contains(c, "--queue") { // the box's own line, as before
			t.Errorf("up %v", c)
		}
	}
	if doctors != 1 { // asked once; the box has no readout, so the rest start without asking
		t.Errorf("doctor asked %d times", doctors)
	}
}

func TestOneLullUnderTheLineDoesNotStartADevice(t *testing.T) {
	var mu sync.Mutex
	reads := 0
	b := &fakeBox{running: map[string]bool{}, psi: func() float64 { // a busy box with a lull between flows every other read
		mu.Lock()
		defer mu.Unlock()
		reads++
		return []float64{88, 41}[reads%2]
	}}
	o := &suite.Options{Dir: flatTree(t, 60), App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 2}
	code, s := runEnv(t.Context(), t, o, roomEnv(b.call, func(string) {}))
	if code != 0 || s.Ran != 1 || !s.Ups[1].Held || reads < 2 {
		t.Fatalf("exit %d ran %d reads %d up %+v", code, s.Ran, reads, s.Ups[1])
	}
}

// 12-17, lab 7 (4 vCPU): a device the core held in its own line ("the box is full: the running devices ask 5.90 cores") had
// already handed its turn on, and three more devices started behind it in a lull; the suite took 770 s against 554 s.
func TestADeviceTheBoxHoldsHoldsTheNextOnesToo(t *testing.T) {
	b := &fakeBox{running: map[string]bool{}, full: map[string]int{"suite-2": 3}, fullFor: "cpu", psi: func() float64 { return 10 }}
	o := &suite.Options{Dir: flatTree(t, 400), App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 3}
	code, s := runEnv(t.Context(), t, o, roomEnv(b.call, func(string) {}))
	if code != 0 || len(s.Live) != 3 {
		t.Fatalf("exit %d live %v ups %+v", code, s.Live, s.Ups)
	}
	last2, first3 := -1, -1
	for k, c := range b.calls {
		switch {
		case c[0] == "suite-2" && c[1] == "up":
			last2 = k
		case c[0] == "suite-3" && c[1] == "up" && first3 < 0:
			first3 = k
		}
	}
	if first3 < last2 {
		t.Errorf("suite-3 was started (call %d) while suite-2 was still refused (its last up: call %d)", first3, last2)
	}
}

// An up the box let in takes a while to boot: the next device asks for room meanwhile, and only the gated ups ask the box to answer
// within 30 s (--queue 30).
func TestTheNextDeviceAsksWhileTheUpBeforeItBoots(t *testing.T) {
	b := &fakeBox{running: map[string]bool{}, psi: func() float64 { return 10 }, upDelay: map[string]time.Duration{"suite-2": 500 * time.Millisecond}}
	var mu sync.Mutex
	var order []string
	call := func(ctx context.Context, device string, args []string, w io.Writer) (int, []byte) {
		code, last := b.call(ctx, device, args, w)
		if args[0] == "up" {
			mu.Lock()
			order = append(order, device+" "+strings.Join(args[4:], " "))
			mu.Unlock()
		}
		return code, last
	}
	env := roomEnv(call, func(string) {})
	env.RoomAdmitted = 50 * time.Millisecond
	o := &suite.Options{Dir: flatTree(t, 400), App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 3}
	code, s := runEnv(t.Context(), t, o, env)
	if code != 0 || len(s.Live) != 3 {
		t.Fatalf("exit %d live %v", code, s.Live)
	}
	if want := []string{"suite-1 ", "suite-3 --queue 30", "suite-2 --queue 30"}; !slices.Equal(order, want) { // ups in the order they ended
		t.Errorf("ups ended %q, want %q", order, want)
	}
}

func TestABoxWithRoomToSpareStartsTheNextDeviceOnOneRead(t *testing.T) {
	var mu sync.Mutex
	reads := 0
	b := &fakeBox{running: map[string]bool{}, psi: func() float64 { mu.Lock(); defer mu.Unlock(); reads++; return 20 }}
	env := roomEnv(b.call, func(string) {})
	env.RoomPoll = time.Hour // a second read would never come
	o := &suite.Options{Dir: flatTree(t, 200), App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 3}
	if code, s := runEnv(t.Context(), t, o, env); code != 0 || len(s.Live) != 3 || reads != 3 { // one to learn, one per device after the first
		t.Fatalf("exit %d live %v reads %d", code, s.Live, reads)
	}
}

// Each read is a doctor, about a second of the core's CPU: a device the box keeps busy reads less and less often, down to one read
// every 6 polls, not one a poll through the whole suite.
func TestADeviceHeldLongReadsLessOften(t *testing.T) {
	var mu sync.Mutex
	reads := 0
	b := &fakeBox{running: map[string]bool{}, psi: func() float64 { mu.Lock(); defer mu.Unlock(); reads++; return 97 }}
	env := roomEnv(b.call, func(string) {})
	env.RoomPoll = 10 * time.Millisecond
	o := &suite.Options{Dir: flatTree(t, 80), App: "X", Output: filepath.Join(t.TempDir(), "o"), Devices: 2}
	t0 := time.Now()
	code, s := runEnv(t.Context(), t, o, env)
	took := time.Since(t0)
	mu.Lock()
	defer mu.Unlock()
	if most := 5 + int(took/(60*time.Millisecond)); code != 0 || !s.Ups[1].Held || reads > most {
		t.Fatalf("exit %d up %+v: %d reads in %s, at most %d", code, s.Ups[1], reads, took, most)
	}
}

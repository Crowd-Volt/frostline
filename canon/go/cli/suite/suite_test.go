package suite_test

import (
	"context"
	"encoding/json"
	"encoding/xml"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/cli/suite"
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
	for name, words := range map[string][]string{
		"too many devices":  {".maestro", "--app", "X", "--devices", "5"},
		"devices on a file": {".maestro/top.yaml", "--app", "X", "--devices", "2"},
		"no app":            {".maestro", "--devices", "2"},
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

// fakeBox answers the calls of a suite: each device runs one call at a time, flows take their scripted time.
type fakeBox struct {
	codes   map[string][]int // flow file base -> exit codes of its tries
	running map[string]bool
	calls   [][]string
	mu      sync.Mutex
	busyUps int
	overlap bool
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
	case "up":
		b.mu.Lock()
		defer b.mu.Unlock()
		if b.busyUps > 0 {
			b.busyUps--
			return 3, []byte(`{"ok":false,"error":"busy","message":"another device is starting"}`)
		}
		return 0, []byte(`{"ok":true}`)
	case "down":
		return 0, []byte(`{"ok":true}`)
	}
	file := filepath.Base(args[2])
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
	flows, err := suite.Select(o)
	if err != nil {
		t.Fatal(err)
	}
	code, summary, err := suite.Run(t.Context(), o, flows, suite.Env{Call: b.call, Say: func(string) {}, Now: time.Now, UpPause: time.Millisecond})
	if err != nil {
		t.Fatal(err)
	}
	return code, summary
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
	// devices come up one at a time, the busy up is tried again, both go down at the end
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
			if strings.HasSuffix(c[3], "buy.yaml") && c[0] != "suite-1" {
				t.Errorf("the pinned flow ran on %s", c[0])
			}
		}
	}
	if !slices.Equal(ups, []string{"suite-1", "suite-1", "suite-2"}) || !slices.Equal(downs, []string{"suite-1", "suite-2"}) {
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

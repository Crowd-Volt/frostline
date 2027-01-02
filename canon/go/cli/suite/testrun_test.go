package suite

import (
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
	"testing"
	"time"

	"frostline/schema"
)

// xcbox answers `test xctest` calls as the box does: it runs what --part names and leaves the summary.json of that.
type xcbox struct {
	l      *Listing
	bad    map[string]string                                      // test -> its result, when not passed
	silent map[string]bool                                        // tests the runner says nothing about
	once   map[string]bool                                        // tests of two classes of one name, of which one has no result
	answer func(device string, part, try int) (int, string, bool) // an answer in place of a run; false: run
	names  map[string]bool                                        // the run names it has seen: a refused call leaves its folder too, and a name is taken once
	calls  [][]string
	mu     sync.Mutex
}

// taken is whether name was used before, and it is used now.
func (b *xcbox) taken(name string) bool {
	b.mu.Lock()
	defer b.mu.Unlock()
	was := b.names[name]
	if b.names == nil {
		b.names = map[string]bool{}
	}
	b.names[name] = true
	return was
}

func (b *xcbox) call(_ context.Context, device string, args []string, _ io.Writer) (int, []byte) {
	b.mu.Lock()
	b.calls = append(b.calls, append([]string{device}, args...))
	b.mu.Unlock()
	if args[0] != "test" {
		return 0, []byte(`{"ok":true}`)
	}
	if name := args[slices.Index(args, "--name")+1]; b.taken(name) {
		return 2, []byte(`{"ok":false,"error":"usage","message":"a test run named ` + name + ` is already there"}`)
	}
	value := func(flag string) string {
		if i := slices.Index(args, flag); i >= 0 {
			return args[i+1]
		}
		return ""
	}
	dir, spec := value("--evidence-dir"), value("--part")
	var part, try int
	if _, err := fmt.Sscanf(filepath.Base(dir), "%d-try%d", &part, &try); err != nil {
		try = 1
		_, _ = fmt.Sscan(filepath.Base(dir), &part)
	}
	time.Sleep(2 * time.Millisecond)
	if b.answer != nil {
		if code, body, taken := b.answer(device, part, try); taken {
			return code, []byte(body)
		}
	}
	plan := newTestPlan(b.l, 1, nil)
	places := map[string]bool{}
	fields := strings.Split(spec, ":")
	for i, c := range plan.all {
		named := spec != "" && slices.Contains(mustPlaces(fields[2]), i)
		places[c.name] = spec == "" || named == (fields[1] == "only")
	}
	sum := map[string]any{"target": "T", "mode": "hosted", "iterations": 1, "finished": true, "stops": []string{"suite"}, "skipped_classes": []string{}}
	tests, red := []map[string]any{}, false
	for _, id := range b.l.Selected {
		class, name, _ := strings.Cut(id, "/")
		if !places[class] || b.silent[id] || b.once[id] && slices.ContainsFunc(tests, func(t map[string]any) bool { return t["class"] == "Mod."+class && t["name"] == name }) {
			continue
		}
		result := "passed"
		if bad := b.bad[id]; bad != "" {
			result, red = bad, red || bad != "skipped" && bad != flaky
		}
		row := map[string]any{"class": "Mod." + class, "name": name, "result": result, "seconds": 1.5, "iteration": "it"}
		if result == "failed" {
			row["failures"] = []string{"F.swift:3: no <good>"}
			row["picture"], row["elements"] = "failed-"+name+".png", "../"+name+".txt"
		}
		if result == flaky {
			row["tries"] = []map[string]any{{"result": "failed", "failures": []string{"F.swift:9: once"}}, {"result": "crashed"}, {"result": "passed"}}
		}
		tests = append(tests, row)
	}
	sum["tests"] = tests
	data, _ := json.Marshal(sum)
	_ = os.WriteFile(filepath.Join(dir, "summary.json"), data, 0o600)
	if red {
		return 1, []byte(`{"ok":false,"error":"test-failed","message":"a test failed"}`)
	}
	return 0, []byte(`{"ok":true}`)
}

func mustPlaces(text string) []int {
	var out []int
	for piece := range strings.SplitSeq(text, ",") {
		var a, z int
		if n, _ := fmt.Sscanf(piece, "%d-%d", &a, &z); n < 2 {
			z = a
		}
		for ; a <= z; a++ {
			out = append(out, a)
		}
	}
	return out
}

func splitRun(ctx context.Context, t *testing.T, b *xcbox, o *TestOptions) *TestSummary {
	t.Helper()
	if o.Shards == 0 {
		o.Shards = 1
	}
	o.Name, o.Output, o.Command = "run", t.TempDir(), []string{"test", "xctest", "/p"}
	r := runParts(ctx, o, newTestPlan(b.l, o.Shards, nil), Env{Call: b.call, Now: time.Now, Say: func(s string) { t.Log(s) },
		UpPause: time.Millisecond, RoomWait: 40 * time.Millisecond, RoomAdmitted: time.Millisecond})
	s := r.report(b.l, ctx.Err() != nil)
	if err := s.write(); err != nil {
		t.Fatal(err)
	}
	return s
}

// everyTestOnce fails unless each test of the list has one row in the summary and one case in the JUnit file.
func everyTestOnce(t *testing.T, l *Listing, s *TestSummary) {
	t.Helper()
	var want, rows, cases []string
	want = append(want, l.Selected...)
	for i := range s.Tests {
		rows = append(rows, s.Tests[i].ID())
	}
	data, err := os.ReadFile(s.JUnit)
	if err != nil {
		t.Fatal(err)
	}
	var file testClasses
	if err = xml.Unmarshal(data, &file); err != nil {
		t.Fatal(err)
	}
	n := 0
	for _, c := range file.Suites {
		n += c.Tests
		for _, tc := range c.Cases {
			if tc.Classname != "frostline" {
				cases = append(cases, key(tc.Classname)+"/"+tc.Name)
			}
		}
	}
	slices.Sort(want)
	slices.Sort(rows)
	slices.Sort(cases)
	if !slices.Equal(rows, want) || !slices.Equal(cases, want) || file.Tests != n {
		t.Fatalf("the list has %d tests, the summary %d, the JUnit file %d (it says %d)", len(want), len(rows), len(cases), file.Tests)
	}
}

func TestASplitRunIsOneReport(t *testing.T) {
	l := bundle(20)
	for _, devices := range []int{1, 3, 8} {
		b := &xcbox{l: l, bad: map[string]string{"C003Tests/test0": "failed", "C011Tests/test1": "skipped"}}
		s := splitRun(t.Context(), t, b, &TestOptions{Devices: devices})
		everyTestOnce(t, l, s)
		if s.OK || s.Exit != 1 || s.Failed != 1 || s.Skipped != 1 || s.Passed != len(l.Selected)-2 || s.FailedTest != "C003Tests/test0" ||
			s.FailureText != "F.swift:3: no <good>" || s.Error != "test-failed" || len(s.NoResult)+len(s.Doubled)+len(s.Repeated) != 0 {
			t.Errorf("%d devices: %+v", devices, s)
		}
		for i := range s.Tests { // the picture of a failed UI test, as the results folder names it
			if row := &s.Tests[i]; row.Result == "failed" && row.Picture != fmt.Sprintf("parts/%d/failed-test0.png", row.Part) || row.Elements != "" {
				t.Errorf("%d devices: picture %q, elements %q", devices, row.Picture, row.Elements)
			}
		}
	}
	if s := splitRun(t.Context(), t, &xcbox{l: l}, &TestOptions{Devices: 4}); !s.OK || s.Exit != 0 || s.Error != "" || s.Rerun != "" {
		t.Errorf("a good suite: %+v", s)
	}
}

// A test that failed at first and passed when it ran again makes no run red, and every report says its name and what it said.
func TestAFlakyTestIsNoFailureAndIsNamed(t *testing.T) {
	l := bundle(20)
	b := &xcbox{l: l, bad: map[string]string{"C003Tests/test0": flaky}}
	s := splitRun(t.Context(), t, b, &TestOptions{Devices: 3})
	everyTestOnce(t, l, s)
	if !s.OK || s.Exit != 0 || s.Flaky != 1 || s.Failed != 0 || s.Passed != len(l.Selected)-1 || s.Run != len(l.Selected) {
		t.Errorf("%+v", s)
	}
	if text := strings.Join(TestLines(s), "\n"); !strings.Contains(text, "C003Tests/test0") || !strings.Contains(text, flaky) {
		t.Errorf("not named: %s", text)
	}
	data, err := os.ReadFile(s.JUnit)
	if err != nil {
		t.Fatal(err)
	}
	if text := string(data); strings.Count(text, "<flakyFailure") != 2 || !strings.Contains(text, "F.swift:9: once") || strings.Contains(text, "<failure") || strings.Contains(text, "<error") {
		t.Errorf("JUnit: %s", text)
	}
}

// A phone that dies takes its call with it: the part runs once more elsewhere, and the report says so.
func TestAPartWithoutResultsRunsOnceMoreAndIsTold(t *testing.T) {
	l := bundle(20)
	b := &xcbox{l: l, answer: func(_ string, part, try int) (int, string, bool) {
		return 7, `{"ok":false,"error":"device-failure","message":"the device ended"}`, part == 2 && try == 1
	}}
	s := splitRun(t.Context(), t, b, &TestOptions{Devices: 4})
	everyTestOnce(t, l, s)
	if !s.OK || len(s.Repeated) != 1 || s.Repeated[0].Part != 2 || s.Repeated[0].Message != "the device ended" {
		t.Fatalf("%+v", s)
	}
	if text := strings.Join(TestLines(s), "\n"); !strings.Contains(text, "part 2 ran once more") {
		t.Errorf("not told: %s", text)
	}
}

func TestAPartThatNeverHasResultsIsRedWithItsNames(t *testing.T) {
	l := bundle(20)
	b := &xcbox{l: l, answer: func(_ string, part, _ int) (int, string, bool) {
		return 7, `{"ok":false,"error":"device-failure","message":"the device ended"}`, part == 2
	}}
	s := splitRun(t.Context(), t, b, &TestOptions{Devices: 4})
	everyTestOnce(t, l, s)
	if s.OK || s.Exit != 1 || len(s.NoResult) == 0 || s.Run+len(s.NoResult) != len(l.Selected) || !strings.Contains(s.Message, "part 2 of") {
		t.Fatalf("exit %d, %d without a result: %s", s.Exit, len(s.NoResult), s.Message)
	}
}

// The runner's own word is not enough: a test of the list that no summary has is told, though every part says it passed.
func TestATestThatNobodyHasAResultOfIsRed(t *testing.T) {
	l := bundle(20)
	s := splitRun(t.Context(), t, &xcbox{l: l, silent: map[string]bool{"C004Tests/test1": true}}, &TestOptions{Devices: 3})
	everyTestOnce(t, l, s)
	if s.OK || s.Exit != 1 || !slices.Equal(s.NoResult, []string{"C004Tests/test1"}) {
		t.Fatalf("exit %d without a result %v", s.Exit, s.NoResult)
	}
	l.OwnSuites = []string{"C004Tests"} // it chooses its tests itself: what it did not run it did not choose
	if s = splitRun(t.Context(), t, &xcbox{l: l, silent: map[string]bool{"C004Tests/test1": true}}, &TestOptions{Devices: 3}); !s.OK {
		t.Errorf("a class that chooses its own tests: %s", s.Message)
	}
}

// Two modules of one bundle may each have a class CartTests with a test testTotal. No name tells them apart, so they stay in the part that
// runs everything the others do not, each has its result, and when one of the two has none that is told.
func TestTwoClassesOfOneNameAreTwo(t *testing.T) {
	const twin = "C003Tests"
	listing := func() *Listing {
		l := bundle(12)
		for _, id := range slices.Clone(l.Selected) {
			if strings.HasPrefix(id, twin+"/") {
				l.Selected = append(l.Selected, id)
			}
		}
		slices.Sort(l.Selected)
		l.SameName = []string{twin}
		return l
	}
	l := listing()
	for shards := 1; shards <= 4; shards++ {
		p := newTestPlan(l, shards, nil)
		at := slices.IndexFunc(p.all, func(c class) bool { return c.name == twin })
		for s := range p.shards {
			for _, pt := range p.parts(s, 3) {
				if here := slices.Contains(pt.classes, at); here != pt.loose {
					t.Errorf("%d shards: a part with the two classes: %v, runs what is not named: %v", shards, here, pt.loose)
				}
			}
		}
	}
	s := splitRun(t.Context(), t, &xcbox{l: l}, &TestOptions{Devices: 3})
	if s.Exit != 0 || s.Run != len(l.Selected) || len(s.Doubled)+len(s.NoResult) != 0 {
		t.Errorf("exit %d, %d of %d ran, doubled %v, no result %v", s.Exit, s.Run, len(l.Selected), s.Doubled, s.NoResult)
	}
	s = splitRun(t.Context(), t, &xcbox{l: l, once: map[string]bool{twin + "/test0": true}}, &TestOptions{Devices: 3})
	if s.Exit != 1 || !slices.Equal(s.NoResult, []string{twin + "/test0"}) || s.Run != len(l.Selected)-1 {
		t.Errorf("one of the two has no result: exit %d, no result %v, %d ran", s.Exit, s.NoResult, s.Run)
	}
}

func TestARefusalOfTheCallIsNotRepeatedOnEveryDevice(t *testing.T) {
	b := &xcbox{l: bundle(20), answer: func(string, int, int) (int, string, bool) {
		return 2, `{"ok":false,"error":"usage","message":"no XCTest files on this machine"}`, true
	}}
	s := splitRun(t.Context(), t, b, &TestOptions{Devices: 1})
	if s.Exit != 2 || s.Error != "usage" || !strings.Contains(s.Message, "no XCTest files") || len(s.Repeated) != 0 || len(b.calls) > 2 {
		t.Errorf("exit %d %s %q after %d calls", s.Exit, s.Error, s.Message, len(b.calls))
	}
}

func TestAFullBoxLeavesThePartsToTheOthers(t *testing.T) {
	l := bundle(20)
	b := &xcbox{l: l, answer: func(device string, _, _ int) (int, string, bool) {
		return 4, `{"ok":false,"error":"full","message":"the box is full","limit":{"name":"memory"}}`, device != "suite-1"
	}}
	s := splitRun(t.Context(), t, b, &TestOptions{Devices: 3})
	everyTestOnce(t, l, s)
	if !s.OK || s.Ran < 1 || len(s.Refused) == 0 {
		t.Fatalf("exit %d ran %d refused %+v: %s", s.Exit, s.Ran, s.Refused, s.Message)
	}
	for _, p := range s.Parts {
		if p.Device != "suite-1" {
			t.Errorf("part %d has its results from %s", p.Part, p.Device)
		}
	}
	b.answer = func(string, int, int) (int, string, bool) {
		return 4, `{"ok":false,"error":"full","message":"the box is full","limit":{"name":"memory"}}`, true
	}
	b.names = nil
	if s = splitRun(t.Context(), t, b, &TestOptions{Devices: 3}); s.OK || s.Exit != 4 || s.Error != "full" {
		t.Errorf("a box that is full throughout: exit %d %s", s.Exit, s.Error)
	}
}

func TestAnInterruptedRunIsNotGreen(t *testing.T) {
	ctx, cancel := context.WithCancel(t.Context())
	l := bundle(20)
	b := &xcbox{l: l, answer: func(_ string, part, _ int) (int, string, bool) {
		if part == 3 {
			cancel()
			return 130, `{"ok":false,"error":"interrupted","message":"interrupted"}`, true
		}
		return 0, "", false
	}}
	s := splitRun(ctx, t, b, &TestOptions{Devices: 2})
	everyTestOnce(t, l, s)
	if s.OK || s.Exit != 130 || !slices.ContainsFunc(b.calls, func(c []string) bool { return c[1] == "down" }) {
		t.Errorf("exit %d, calls %v", s.Exit, b.calls)
	}
}

func TestShardsHaveOnePlanAndTogetherTheSuite(t *testing.T) {
	l := bundle(20)
	seen, plans := map[string]int{}, map[string]bool{}
	for i := range 3 {
		s := splitRun(t.Context(), t, &xcbox{l: l}, &TestOptions{Devices: 2, Shards: 3, Shard: i})
		if !s.OK || s.Shard == nil || s.Shard.Index != i+1 || s.Shard.Count != 3 || s.Selected != s.Run {
			t.Fatalf("shard %d: %+v", i+1, s)
		}
		plans[s.Shard.Plan] = true
		for j := range s.Tests {
			seen[s.Tests[j].ID()]++
		}
	}
	if len(plans) != 1 || len(seen) != len(l.Selected) {
		t.Errorf("%d plans, %d of %d tests", len(plans), len(seen), len(l.Selected))
	}
}

func TestTheEndSaysHowToRunTheFailedOnesAlone(t *testing.T) {
	l := bundle(40)
	s := splitRun(t.Context(), t, &xcbox{l: l, bad: map[string]string{"C003Tests/test0": "failed", "C011Tests/test1": "crashed"}}, &TestOptions{Devices: 3})
	if want := "frostline test xctest --only=C003Tests/test0 --only=C011Tests/test1 /p"; !sameWords(s.Rerun, want) {
		t.Errorf("%q, want %q", s.Rerun, want)
	}
	if text := strings.Join(TestLines(s), "\n"); !strings.HasSuffix(text, "alone, on one phone:\n  "+s.Rerun) {
		t.Errorf("not at the end: %s", text)
	}
	for i := range s.Tests {
		if s.Tests[i].Device == "" || s.Tests[i].Part == 0 {
			t.Fatalf("%s does not say where it ran", s.Tests[i].ID())
		}
	}
	data, err := os.ReadFile(s.JUnit)
	if err != nil || strings.Count(string(data), ` hostname="suite-`) != 40 {
		t.Errorf("a class of the JUnit file does not name its device: %v %s", err, data)
	}
	bad := map[string]string{}
	for _, id := range l.Selected[:30] {
		bad[id] = "failed"
	}
	s = splitRun(t.Context(), t, &xcbox{l: l, bad: bad}, &TestOptions{Devices: 3})
	if strings.Contains(s.Rerun, "/test") || !strings.Contains(s.Rerun, "--only=C000Tests") {
		t.Errorf("30 failed tests are named by their classes: %q", s.Rerun)
	}
	command := []string{"test", "xctest", "--only=A", "--minutes=30", "/a folder/p"}
	s = &TestSummary{Tests: []TestRow{{Class: "SwiftTesting", Name: "adds()", Result: "failed", Framework: "swift-testing"},
		{Class: "M.A", Name: "testB", Result: "passed"}, {Class: "N.A", Name: "testB", Result: "failed"}}} // --only N.A/testB runs M.A's (MEASURED on iOS 26.5)
	if got, left := s.rerun(command); got != "" || !slices.Equal(left, []string{"SwiftTesting/adds()", "N.A/testB"}) {
		t.Errorf("tests that no name reaches: %q, %v", got, left)
	}
	s.Tests = append(s.Tests, TestRow{Class: "M.B", Name: "testB", Result: "failed"})
	s.Rerun, s.Unnamed = s.rerun(command)
	if s.Rerun != "frostline test xctest --minutes=30 --only=B/testB '/a folder/p'" {
		t.Errorf("%q", s.Rerun)
	}
	if text := strings.Join(TestLines(s), "\n"); !strings.HasSuffix(text, "2 failed that no name can run alone: SwiftTesting/adds(), N.A/testB") {
		t.Errorf("what the command leaves out is not said: %s", text)
	}
}

func TestAFailedSwiftTestIsRunAgainByItsName(t *testing.T) {
	s := &TestSummary{Tests: []TestRow{{Class: "Shop.Outer/Inner", Name: "deep(n:)", Result: "failed", Framework: "swift-testing"},
		{Class: "Shop", Name: "alone()", Result: "crashed", Framework: "swift-testing"},
		{Class: "Shop", Name: "(outside every test)", Result: "crashed", Framework: "swift-testing"}}}
	got, left := s.rerun([]string{"test", "xctest", "/p"})
	if got != "frostline test xctest '--only=Outer/Inner/deep(n:)' '--only=alone()' /p" || !slices.Equal(left, []string{"Shop/(outside every test)"}) {
		t.Errorf("%q, %v", got, left)
	}
}

// sameWords is whether two commands have the same words, whatever the order of their options.
func sameWords(a, b string) bool {
	x, y := strings.Fields(a), strings.Fields(b)
	slices.Sort(x)
	slices.Sort(y)
	return slices.Equal(x, y)
}

func parseCall(t *testing.T, given string) (*TestOptions, *Error) {
	t.Helper()
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	var args schema.RawArgs
	if err = json.Unmarshal([]byte(given), &args); err != nil {
		t.Fatal(err)
	}
	o, _, problem := ParseTests(catalog.Parser("test xctest"), args, "/work", time.Unix(0, 0))
	return o, problem
}

func TestTwoSuitesOfTheSameSecondHaveNamesAndFoldersOfTheirOwn(t *testing.T) {
	a, problem := parseCall(t, `{"target":"/p","devices":2}`)
	b, second := parseCall(t, `{"target":"/p","devices":2}`)
	if problem != nil || second != nil {
		t.Fatal(problem, second)
	}
	if a.Name == b.Name || a.Output == b.Output || !strings.HasPrefix(a.Name, "test-19700101T000000-") || !strings.HasPrefix(a.Output, "/work/frostline-test-19700101-000000-") {
		t.Errorf("%q in %q, and %q in %q", a.Name, a.Output, b.Name, b.Output)
	}
}

func TestTheCallOfAPartHasTheWordsOfTheCall(t *testing.T) {
	o, problem := parseCall(t, `{"target":"/p","devices":4,"shard":"2/3","timings":"t.json","output":"out","junit":"j.xml","name":"nightly","minutes":30,
		"max_iterations":6,"same_path":["/a","/b=/c"],"same_path_rw":true,"clear_state":false,"language":"fr-FR","xctestrun":null}`)
	if problem != nil {
		t.Fatal(problem)
	}
	want := []string{"test", "xctest", "--minutes=30", "--language=fr-FR", "--same-path=/a", "--same-path=/b=/c", "--same-path-rw", "/p"}
	if !slices.Equal(o.Command, want) || o.Devices != 4 || o.Shard != 1 || o.Shards != 3 || o.Output != "/work/out" || o.JUnit != "/work/j.xml" || o.Name != "nightly" {
		t.Errorf("%+v", o)
	}
	for name, given := range map[string]string{
		"no devices":            `{"target":"/p","devices":0}`,
		"too many devices":      `{"target":"/p","devices":9}`,
		"a shard of zero":       `{"target":"/p","shard":"0/3"}`,
		"a shard over the end":  `{"target":"/p","shard":"4/3"}`,
		"a shard without count": `{"target":"/p","shard":"2"}`,
		"timings alone":         `{"target":"/p","timings":"t.json"}`,
		"output alone":          `{"target":"/p","output":"o"}`,
	} {
		if _, problem := parseCall(t, given); problem == nil || problem.Code != 2 {
			t.Errorf("%s: %+v", name, problem)
		}
	}
}

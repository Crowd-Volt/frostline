package suite

import (
	"cmp"
	"encoding/json"
	"encoding/xml"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"time"

	"frostline/domain/nextstep"
)

// noResult is a test that was to run and that nothing says ran. It fails the run.
const noResult = "no-result"

// severity orders results from good to bad: a test that ran twice counts as its worse one.
var severity = map[string]int{"passed": 1, "expected_failure": 2, "skipped": 3, "flaky": 4, "failed": 5, "crashed": 6, noResult: 7} //nolint:gochecknoglobals // a constant table

// flaky is the result of a test that failed at first and passed when it ran again.
const flaky = "flaky"

// TestSummary is the summary.json of a split run. Its counts and tests are named as in the summary.json of one `test xctest`.
type TestSummary struct {
	Shard           *ShardOf  `json:"shard,omitempty"`
	Cmd             string    `json:"cmd"`
	Target          string    `json:"target"`
	Mode            string    `json:"mode,omitempty"`
	Error           string    `json:"error,omitempty"`
	Message         string    `json:"message,omitempty"`
	FailedTest      string    `json:"failed_test,omitempty"`
	FailedStep      string    `json:"failed_step,omitempty"`
	FailureText     string    `json:"failure_text,omitempty"`
	TestDir         string    `json:"test_dir"`
	SummaryFile     string    `json:"summary"`
	JUnit           string    `json:"junit"`
	Began           string    `json:"began"`
	Suite           string    `json:"suite"` // what the static list said: the same for every shard of the same products
	Notes           []string  `json:"notes,omitempty"`
	Rerun           string    `json:"rerun,omitempty"`            // the command that runs what was not good once more, alone, on one device
	Unnamed         []string  `json:"rerun_leaves_out,omitempty"` // what it cannot name
	NoResult        []string  `json:"no_result"`                  // the tests that were to run and have no result
	Doubled         []string  `json:"doubled"`                    // the tests that more than one part has a result of
	Repeated        []PartRow `json:"repeated"`                   // the tries that ended without results, whose part ran once more
	SkippedClasses  []string  `json:"skipped_classes"`            // classes that ended the process outside a test
	Parts           []PartRow `json:"parts"`
	Refused         []Refusal `json:"refused,omitempty"`
	Coverage        *Coverage `json:"coverage,omitempty"` // --enable-code-coverage
	Tests           []TestRow `json:"tests"`
	Seconds         float64   `json:"seconds"`
	Asked           int       `json:"devices"`
	Ran             int       `json:"devices_ran"`
	Selected        int       `json:"selected"` // the tests of the static list that this run was to run
	Run             int       `json:"run"`
	Passed          int       `json:"passed"`
	Failed          int       `json:"failed"`
	Skipped         int       `json:"skipped"`
	Crashed         int       `json:"crashed"`
	ExpectedFailure int       `json:"expected_failure"`
	Flaky           int       `json:"flaky,omitempty"` // failed at first and passed when it ran again (--retry-tests-on-failure)
	Exit            int       `json:"exit"`
	Finished        bool      `json:"finished"`
	OK              bool      `json:"ok"`
}

// report puts the parts together.
func (r *testRun) report(l *Listing, interrupted bool) *TestSummary {
	o := r.o
	s := &TestSummary{Cmd: "test xctest", Target: l.Target, TestDir: o.Output, SummaryFile: filepath.Join(o.Output, "summary.json"),
		JUnit: filepath.Join(o.Output, "junit.xml"), Began: r.start.UTC().Format(time.RFC3339), Suite: r.plan.digest, Asked: o.Devices, NoResult: []string{}, Doubled: []string{},
		Repeated: []PartRow{}, SkippedClasses: []string{}, Parts: []PartRow{}, Tests: []TestRow{}, Finished: true}
	if o.JUnit != "" {
		s.JUnit = o.JUnit
	}
	if o.Shards > 1 {
		s.Shard = &ShardOf{Plan: r.plan.id, Index: o.Shard + 1, Count: o.Shards}
	}
	place := map[string]int{} // of a test in s.Tests, over all parts
	ran := map[string]int{}   // how many results a name has: two classes of one name have two tests of one
	var all []string
	owner := map[string]int{}
	infra := 0
	for i := range r.parts {
		row := r.final[i]
		wanted := r.plan.tests(&r.parts[i])
		s.Selected += len(wanted)
		all = append(all, wanted...)
		if row == nil {
			row = &PartRow{Part: i + 1, Error: "not-started", Message: "it was not started", Rest: r.parts[i].loose, Classes: []string{}, Exit: exitInterrupted}
			if r.fatal != nil {
				row.Message, row.Exit = r.fatal.Message, r.fatal.Exit
			}
		}
		s.Parts = append(s.Parts, *row)
		if row.sum == nil {
			s.Finished = false
			if infra == 0 {
				infra = row.Exit
			}
		} else {
			s.Mode, s.Finished = row.sum.Mode, s.Finished && row.sum.Finished
			s.SkippedClasses = append(s.SkippedClasses, row.sum.SkippedClasses...)
			if row.Note != "" && !slices.Contains(s.Notes, row.Note) {
				s.Notes = append(s.Notes, row.Note)
			}
			for n := range row.sum.Tests {
				t := row.sum.Tests[n]
				t.Part, t.Device = row.Part, row.Device
				t.Picture, t.Elements = beside(o.Output, row.Dir, t.Picture), beside(o.Output, row.Dir, t.Elements)
				at, had := place[t.ID()]
				switch {
				case !had:
					ran[t.ID()]++
					place[t.ID()], owner[t.ID()] = len(s.Tests), i
					s.Tests = append(s.Tests, t)
				case owner[t.ID()] != i:
					if !slices.Contains(s.Doubled, t.ID()) {
						s.Doubled = append(s.Doubled, t.ID())
					}
					if severity[t.Result] > severity[s.Tests[at].Result] {
						s.Tests[at] = t
					}
				default: // two tests of one name in one part: two classes of two modules, both told
					ran[t.ID()]++
					s.Tests = append(s.Tests, t)
				}
			}
		}
	}
	// A test may have run in another part than the one that was to run it: only now is it known to have no result.
	for _, id := range all {
		if ran[id]--; ran[id] < 0 {
			s.NoResult = append(s.NoResult, id)
		}
	}
	for _, id := range s.NoResult {
		class, name, _ := strings.Cut(id, "/")
		s.Tests = append(s.Tests, TestRow{Class: class, Name: name, Result: noResult})
	}
	for i := range r.rows {
		if row := &r.rows[i]; row.sum == nil && r.final[row.Part-1] != nil && r.final[row.Part-1].Try != row.Try {
			s.Repeated = append(s.Repeated, *row)
		}
	}
	r.devices(s)
	s.count()
	switch {
	case interrupted:
		s.Exit = exitInterrupted
	case infra != 0 && (r.fatal != nil || s.Run == 0): // nothing of the suite is known: the reason's own exit, as one `test xctest` has
		s.Exit = infra
	case !s.good() || infra != 0 || s.Run == 0 && len(r.parts) != 0:
		s.Exit = 1
	}
	s.OK = s.Exit == 0
	s.explain(r)
	s.Rerun, s.Unnamed = s.rerun(o.Command)
	s.Seconds = seconds(r.env.Now().Sub(r.start))
	return s
}

// beside is FILE of a part's folder DIR as OUTPUT names it: parts/3/failed-A.testB.png.
func beside(output, dir, file string) string {
	rel, err := filepath.Rel(output, filepath.Join(dir, file))
	if file == "" || file != filepath.Base(file) || err != nil {
		return ""
	}
	return rel
}

func (s *TestSummary) count() {
	for i := range s.Tests {
		switch s.Tests[i].Result {
		case "passed":
			s.Passed++
		case "failed":
			s.Failed++
		case "skipped":
			s.Skipped++
		case "crashed":
			s.Crashed++
		case "expected_failure":
			s.ExpectedFailure++
		case flaky:
			s.Flaky++
		}
	}
	s.Run = len(s.Tests) - len(s.NoResult)
}

// good is what makes one `test xctest` pass, and that no test is without a result.
func (s *TestSummary) good() bool {
	return s.Failed == 0 && s.Crashed == 0 && s.Finished && len(s.SkippedClasses) == 0 && len(s.NoResult) == 0
}

func (r *testRun) devices(s *TestSummary) {
	ran := map[string]bool{}
	for i := range r.rows {
		ran[r.rows[i].Device] = true
	}
	s.Ran = len(ran)
	for _, up := range r.ups {
		if up.Code != 0 {
			s.Refused = append(s.Refused, Refusal{Device: up.Device, Reason: up.Error, Waited: up.Waited, Code: up.Code})
		}
	}
}

// explain gives a run that is not good its first reason, in the words one `test xctest` uses.
func (s *TestSummary) explain(r *testRun) {
	if len(r.parts) == 0 {
		s.Notes = append(s.Notes, fmt.Sprintf("no test class falls to this shard: the suite has %d classes for %d shards", len(r.plan.all), r.o.Shards))
	}
	if s.OK {
		return
	}
	s.Error = "test-failed"
	for i := range s.Tests {
		t := &s.Tests[i]
		if t.Result != "failed" && t.Result != "crashed" {
			continue
		}
		s.FailedTest, s.FailedStep, s.FailureText = t.ID(), t.FailedStep, "runner stopped ("+t.Stop+")"
		if t.Result == "failed" {
			s.FailureText = "the framework reported a failure without an assertion message"
		}
		if len(t.Failures) != 0 {
			s.FailureText = t.Failures[0]
		}
		if s.FailedStep == "" {
			s.FailedStep = s.FailedTest
		}
		s.Message = s.FailedStep + ": " + s.FailureText
		return
	}
	for i := range s.Parts {
		if p := &s.Parts[i]; p.sum == nil {
			s.Message = fmt.Sprintf("part %d of %d has no results: %s", p.Part, len(s.Parts), p.Message)
			if p.Error != "not-started" && s.Run == 0 {
				s.Error = p.Error
			}
			return
		}
	}
	switch {
	case len(s.SkippedClasses) != 0:
		s.FailedStep, s.FailureText = s.SkippedClasses[0], "test class stopped outside a test case"
	case len(s.NoResult) != 0:
		s.FailedStep, s.FailureText = s.NoResult[0], fmt.Sprintf("%d tests that were to run have no result", len(s.NoResult))
	case s.Run == 0:
		s.FailedStep, s.FailureText = "test runner", "no tests ran"
	default:
		s.FailedStep, s.FailureText = "test runner", "suite did not finish"
	}
	s.Message = s.FailedStep + ": " + s.FailureText
}

// swiftID is a Swift test as --only takes it: Suite/test(), and test() alone when it is in no suite.
func (t *TestRow) swiftID() string {
	if strings.Contains(t.Class, ".") {
		return t.ID()
	}
	return t.Name
}

// maxRerun is how many names the command to run the failed tests again carries: past it, it names their classes.
const maxRerun = 20

// rerun is that command, "" when nothing failed that can be named, and what it leaves out because no name reaches it: a Swift Testing test of
// an XCTest that says its function alone, a test of two classes with one name.
func (s *TestSummary) rerun(command []string) (typed string, unnamed []string) {
	var tests, classes []string
	of := map[string]string{} // the class of a last name, "" when two classes have it: XCTest takes the bundle's own by that name, whatever module stands before it
	for i := range s.Tests {
		class := s.Tests[i].Class
		if was, had := of[key(class)]; had && was != class {
			class = ""
		}
		of[key(s.Tests[i].Class)] = class
	}
	for i := range s.Tests {
		t := &s.Tests[i]
		if t.Result != "failed" && t.Result != "crashed" && t.Result != noResult {
			continue
		}
		if t.Framework != "" { // its suite and its function are its name, whatever class of XCTest is called the same
			if t.Class == "SwiftTesting" || !strings.HasSuffix(t.Name, ")") || strings.HasPrefix(t.Name, "(") {
				unnamed = append(unnamed, t.Class+"/"+t.Name)
			} else if id := t.swiftID(); !slices.Contains(tests, id) {
				tests, classes = append(tests, id), append(classes, id)
			}
			continue
		}
		if of[key(t.Class)] == "" {
			unnamed = append(unnamed, t.Class+"/"+t.Name)
			continue
		}
		tests = append(tests, t.ID())
		if class := key(t.Class); !slices.Contains(classes, class) {
			classes = append(classes, class)
		}
	}
	if len(tests) > maxRerun {
		tests = classes
	}
	if len(tests) == 0 || len(tests) > maxRerun {
		return "", unnamed
	}
	words, products := []string{"frostline"}, ""
	for i, w := range command {
		switch {
		case strings.HasPrefix(w, "--only="), w == "--profiles": // the coverage of some tests is not that of the suite
		case i == len(command)-1:
			products = w
		default:
			words = append(words, w)
		}
	}
	for _, name := range tests {
		words = append(words, "--only="+name)
	}
	return nextstep.ShellWords(append(words, products)), unnamed
}

// TestLines is the summary for a person.
func TestLines(s *TestSummary) []string {
	head := fmt.Sprintf("%s: %d tests ran", s.Target, s.Run)
	if s.Shard != nil {
		head = fmt.Sprintf("%s, shard %d of %d: %d tests ran", s.Target, s.Shard.Index, s.Shard.Count, s.Run)
	}
	head += fmt.Sprintf(" on %d of %d devices in %.0f s: %d passed, %d failed", s.Ran, s.Asked, s.Seconds, s.Passed+s.ExpectedFailure, s.Failed)
	for _, more := range []struct {
		word string
		n    int
	}{{"crashed", s.Crashed}, {flaky, s.Flaky}, {"skipped", s.Skipped}, {"without a result", len(s.NoResult)}} {
		if more.n != 0 {
			head += fmt.Sprintf(", %d %s", more.n, more.word)
		}
	}
	lines := []string{head}
	for i := range s.Tests {
		t := &s.Tests[i]
		switch t.Result {
		case "failed", "crashed", flaky:
			why := strings.Join(t.Failures[:min(1, len(t.Failures))], "")
			if why == "" {
				why = t.Stop
			}
			lines = append(lines, fmt.Sprintf("  %-9s %s  %s (part %d, %s)", t.Result, t.ID(), clip(why, 300), t.Part, t.Device))
		}
	}
	for i, id := range s.NoResult {
		if i == 20 {
			lines = append(lines, fmt.Sprintf("  and %d more without a result", len(s.NoResult)-i))
			break
		}
		lines = append(lines, "  no result "+id)
	}
	for i := range s.Parts {
		if p := &s.Parts[i]; p.sum == nil {
			lines = append(lines, fmt.Sprintf("  part %d has no results (exit %d): %s", p.Part, p.Exit, clip(p.Message, 300)))
		} else if p.Relaunched != 0 {
			lines = append(lines, fmt.Sprintf("  part %d on %s was started again %d times after it stopped (%s): the tests that had begun did not run again",
				p.Part, p.Device, p.Relaunched, strings.Join(p.Stops[:max(0, len(p.Stops)-1)], ", ")))
		}
	}
	for i := range s.Repeated {
		p := &s.Repeated[i]
		lines = append(lines, fmt.Sprintf("  part %d ran once more: on %s it ended without results after %.0f s (%s)", p.Part, p.Device, p.Seconds, clip(p.Message, 300)))
	}
	if len(s.Doubled) != 0 {
		lines = append(lines, fmt.Sprintf("  %d tests ran in more than one part, and the worse result counts: %s", len(s.Doubled), clip(strings.Join(s.Doubled, ", "), 300)))
	}
	for _, d := range s.Refused {
		lines = append(lines, fmt.Sprintf("  device %s did not run: %s", d.Device, clip(d.Reason, 300)))
	}
	for _, n := range s.Notes {
		lines = append(lines, "  note: "+n)
	}
	if c := s.Coverage; c != nil {
		lines = append(lines, fmt.Sprintf("code coverage: %.1f %% of %d lines in %d files: %s", c.Percent, c.Lines, c.Files, c.LCOV))
	}
	lines = append(lines, "JUnit: "+s.JUnit, "summary: "+s.SummaryFile)
	if s.Rerun != "" {
		lines = append(lines, "To run the failed ones again, alone, on one phone:", "  "+s.Rerun)
	}
	if n := len(s.Unnamed); n != 0 {
		lines = append(lines, fmt.Sprintf("%d failed that no name can run alone: %s", n, strings.Join(s.Unnamed[:min(n, 10)], ", ")))
	}
	return lines
}

type testCase struct {
	Failure   *junitFailure  `xml:"failure,omitempty"`
	Error     *junitFailure  `xml:"error,omitempty"`
	Skipped   *junitSkipped  `xml:"skipped,omitempty"`
	Out       string         `xml:"system-out,omitempty"`
	Classname string         `xml:"classname,attr"`
	Name      string         `xml:"name,attr"`
	Time      string         `xml:"time,attr,omitempty"`
	Flaky     []junitFailure `xml:"flakyFailure,omitempty"`
}

type junitSkipped struct {
	Why string `xml:"message,attr,omitempty"`
}

type testClass struct {
	Name     string     `xml:"name,attr"`
	Hostname string     `xml:"hostname,attr,omitempty"` // the device it ran on: a class stays on one
	Cases    []testCase `xml:"testcase"`
	Tests    int        `xml:"tests,attr"`
	Failures int        `xml:"failures,attr"`
	Errors   int        `xml:"errors,attr"`
	Skipped  int        `xml:"skipped,attr"`
}

type testClasses struct {
	XMLName  xml.Name     `xml:"testsuites"`
	Name     string       `xml:"name,attr"`
	Suites   []*testClass `xml:"testsuite"`
	Tests    int          `xml:"tests,attr"`
	Failures int          `xml:"failures,attr"`
	Errors   int          `xml:"errors,attr"`
	Skipped  int          `xml:"skipped,attr"`
}

// testJUnit is the JUnit file, in the shape one `test xctest` writes: a testsuite for each class.
func testJUnit(s *TestSummary) ([]byte, error) {
	all := testClasses{Name: s.Target, Tests: len(s.Tests), Failures: s.Failed, Errors: s.Crashed + len(s.NoResult), Skipped: s.Skipped}
	by := map[string]*testClass{}
	for i := range s.Tests {
		t := &s.Tests[i]
		c := by[t.Class]
		if c == nil {
			c = &testClass{Name: t.Class, Hostname: t.Device}
			by[t.Class] = c
			all.Suites = append(all.Suites, c)
		}
		tc := testCase{Classname: t.Class, Name: t.Name}
		if t.Seconds != nil {
			tc.Time = fmt.Sprintf("%.3f", *t.Seconds)
		}
		text := strings.Join(t.Failures, "\n")
		first, _, _ := strings.Cut(text, "\n")
		c.Tests++
		switch t.Result {
		case "failed":
			if first == "" {
				first, text = "failed", "failed"
			}
			tc.Failure, c.Failures = &junitFailure{Message: clip(first, 300), Type: "failed", Text: text}, c.Failures+1
		case flaky: // a pass, with each failure before it
			for _, try := range t.Tries {
				if why := strings.Join(try.Failures, "\n"); try.Result != "passed" && try.Result != "expected_failure" {
					first, _, _ = strings.Cut(cmp.Or(why, try.Result), "\n")
					tc.Flaky = append(tc.Flaky, junitFailure{Message: clip(first, 300), Type: try.Result, Text: cmp.Or(why, try.Result)})
				}
			}
		case "skipped":
			tc.Skipped, c.Skipped = &junitSkipped{Why: clip(t.SkippedWhy, 300)}, c.Skipped+1
		case "crashed":
			tc.Error, c.Errors = &junitFailure{Message: "crashed", Type: "crashed",
				Text: fmt.Sprintf("started in %s, no result line (the process exited, hung or was stopped: %s)", t.Iteration, t.Stop)}, c.Errors+1
			if t.Framework != "" && first != "" { // what it said before that, or why a run that no test can answer for is not good
				tc.Error.Message, tc.Error.Text = clip(first, 300), text
			}
		case noResult:
			tc.Error, c.Errors = &junitFailure{Message: "no result", Type: noResult, Text: "it was to run, and nothing says that it did"}, c.Errors+1
		case "expected_failure":
			tc.Out = fmt.Sprintf("expected failure: %d known issue(s)", t.KnownIssue)
		}
		c.Cases = append(c.Cases, tc)
	}
	// A part that has no results and no named test (Swift Testing alone): the file must not read as good.
	for i := range s.Parts {
		if p := &s.Parts[i]; p.sum == nil && p.Rest {
			c := &testClass{Name: "frostline", Tests: 1, Errors: 1, Cases: []testCase{{Classname: "frostline", Name: fmt.Sprintf("part %d", p.Part),
				Error: &junitFailure{Message: "no results", Type: noResult, Text: p.Message}}}}
			all.Suites, all.Tests, all.Errors = append(all.Suites, c), all.Tests+1, all.Errors+1
		}
	}
	data, err := xml.MarshalIndent(all, "", "  ")
	if err != nil {
		return nil, fmt.Errorf("write the JUnit file: %w", err)
	}
	return append([]byte(xml.Header), append(data, '\n')...), nil
}

// write writes junit.xml, summary.json and summary.txt.
func (s *TestSummary) write() error {
	junit, err := testJUnit(s)
	if err != nil {
		return err
	}
	data, err := json.MarshalIndent(s, "", " ")
	if err != nil {
		return fmt.Errorf("write the summary: %w", err)
	}
	for _, f := range []struct {
		path string
		data []byte
	}{{s.JUnit, junit}, {s.SummaryFile, append(data, '\n')}, {filepath.Join(s.TestDir, "summary.txt"), []byte(strings.Join(TestLines(s), "\n") + "\n")}} {
		if err := os.WriteFile(f.path, f.data, 0o644); err != nil { //nolint:gosec // the caller's results
			return fmt.Errorf("write the results: %w", err)
		}
	}
	return nil
}

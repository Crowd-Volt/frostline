package suite

import (
	"encoding/json"
	"encoding/xml"
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

type junitFailure struct {
	Message string `xml:"message,attr"`
	Type    string `xml:"type,attr"`
	Text    string `xml:",chardata"`
}

type junitCase struct {
	Failure   *junitFailure `xml:"failure,omitempty"`
	Error     *junitFailure `xml:"error,omitempty"`
	Skipped   *struct{}     `xml:"skipped,omitempty"`
	Name      string        `xml:"name,attr"`
	Classname string        `xml:"classname,attr"`
	Time      string        `xml:"time,attr"`
}

type junitSuite struct {
	XMLName  xml.Name    `xml:"testsuite"`
	Name     string      `xml:"name,attr"`
	Time     string      `xml:"time,attr"`
	Cases    []junitCase `xml:"testcase"`
	Tests    int         `xml:"tests,attr"`
	Failures int         `xml:"failures,attr"`
	Errors   int         `xml:"errors,attr"`
	Skipped  int         `xml:"skipped,attr"`
}

type junitSuites struct {
	XMLName xml.Name     `xml:"testsuites"`
	Name    string       `xml:"name,attr"`
	Suites  []junitSuite `xml:"testsuite"`
}

// write writes junit.xml (not for a dry run), summary.json and summary.txt into the output folder.
func write(s *Summary) error {
	if !s.DryRun {
		s.JUnit = filepath.Join(s.Output, "junit.xml")
		suite := junitSuite{Name: filepath.Base(s.Suite), Tests: len(s.Flows), Time: fmt.Sprintf("%.1f", s.WallS)}
		for i := range s.Flows {
			r := &s.Flows[i]
			c := junitCase{Name: r.Name, Classname: r.File, Time: fmt.Sprintf("%.1f", r.Seconds)}
			detail := &junitFailure{Type: r.Status, Message: clip(strings.TrimSpace(fmt.Sprintf("step %s %s: %s", r.Step, r.Cmd, r.Error)), 1000),
				Text: fmt.Sprintf("device %s, output %s", r.Device, r.Output)}
			switch r.Status {
			case "passed":
			case "failed", "invalid":
				c.Failure, suite.Failures = detail, suite.Failures+1
			case "not-run":
				c.Skipped, suite.Skipped = &struct{}{}, suite.Skipped+1
			default:
				c.Error, suite.Errors = detail, suite.Errors+1
			}
			suite.Cases = append(suite.Cases, c)
		}
		data, err := xml.MarshalIndent(junitSuites{Name: "frostline", Suites: []junitSuite{suite}}, "", " ")
		if err != nil {
			return err
		}
		if err = os.WriteFile(s.JUnit, append([]byte(xml.Header), append(data, '\n')...), 0o644); err != nil { //nolint:gosec // the caller's results
			return fmt.Errorf("write junit.xml: %w", err)
		}
	}
	data, err := json.MarshalIndent(s, "", " ")
	if err != nil {
		return err
	}
	if err = os.WriteFile(filepath.Join(s.Output, "summary.json"), append(data, '\n'), 0o644); err != nil { //nolint:gosec // the caller's results
		return fmt.Errorf("write summary.json: %w", err)
	}
	if err = os.WriteFile(filepath.Join(s.Output, "summary.txt"), []byte(strings.Join(Lines(s), "\n")+"\n"), 0o644); err != nil { //nolint:gosec // the caller's results
		return fmt.Errorf("write summary.txt: %w", err)
	}
	return nil
}

// Lines is the human summary: totals, then each flow that did not pass.
func Lines(s *Summary) []string {
	verb := "ran"
	if s.DryRun {
		verb = "checked"
	}
	head := fmt.Sprintf("%s %d flows of %s", verb, len(s.Flows), s.Suite)
	if !s.DryRun {
		head += fmt.Sprintf(" on %d of %d devices", s.Ran, s.Asked)
	}
	totals := []string{}
	for _, k := range []string{"passed", "failed", "invalid", "infra", "not-run"} {
		if n := s.Totals[k]; n != 0 || k == "passed" || k == "failed" {
			totals = append(totals, fmt.Sprintf("%d %s", n, k))
		}
	}
	lines := []string{head + ": " + strings.Join(totals, ", "),
		fmt.Sprintf("wall %.1f s (devices up %.1f s; flows %.1f s from the first device up, so the two overlap); %d retried",
			s.WallS, s.UpS, s.FlowsS, s.Retried)}
	for _, up := range s.Ups {
		switch {
		case up.Held:
			lines = append(lines, fmt.Sprintf("  device %s was %s (it waited %.1f s)", up.Device, up.Error, up.Waited))
		case up.Code != 0:
			lines = append(lines, fmt.Sprintf("  device %s did not come up (exit %d): %s", up.Device, up.Code, up.Error))
		case up.Waited > 0:
			lines = append(lines, fmt.Sprintf("  device %s joined after waiting %.1f s for room", up.Device, up.Waited))
		}
	}
	for i := range s.Flows {
		if r := &s.Flows[i]; r.Status != "passed" {
			lines = append(lines, fmt.Sprintf("  %-7s %s: %s", r.Status, r.File, clip(strings.TrimSpace(strings.TrimPrefix(fmt.Sprintf("step %s %s: %s", r.Step, r.Cmd, r.Error), "step  : ")), 300)))
		}
	}
	if s.JUnit != "" {
		lines = append(lines, "JUnit: "+s.JUnit)
	}
	lines = append(lines, "summary: "+filepath.Join(s.Output, "summary.json"))
	return lines
}

package parity

import (
	"encoding/base64"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"testing"

	"frostline/domain/domaintest"
	"frostline/domain/redact"
	"frostline/domain/redact/redacttest"
)

// The floor on a line that holds more than one secret: what one shape hides must not take away what a later one needs to find the
// next. Python's own scrub_bytes answers, run here (testdata/redact_mixed_gen.py,
// REVIEW-1770b's fuzz). When that Python goes, record
// its answers first. Every check runs all floorLines without the race detector (check.py NORACE_TESTS): it is one goroutine, and
// Scrub from many goroutines is raced in domain/redact (TestScrubFromManyGoroutinesAtOnce). Under the detector (a release's race
// run) it scrubs the first raceLines of the same lines, every shape of the corpus many times over: all floorLines took 125 s
// there alone on dev-box, 12 s without, and 263 to 600 s on a loaded 8-CPU lab, past go test's 10 minutes (12-15).
const floorLines, raceLines = 100_000, 5_000

func TestRedactHidesAtLeastWhatPythonHidesOnMixedLines(t *testing.T) {
	domaintest.NoneStarted(t)
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3 to ask")
	}
	tools, err := filepath.Abs("../../stack/tools")
	if err != nil {
		t.Fatal(err)
	}
	lines := floorLines
	if domaintest.RaceDetector() {
		lines = raceLines
	}
	answers := filepath.Join(t.TempDir(), "cases.json")
	command := exec.CommandContext(t.Context(), "python3", "-B", "-I", "testdata/redact_mixed_gen.py", tools, answers, "1770", strconv.Itoa(lines)) // #nosec G204 -- test oracle
	if out, failed := command.CombinedOutput(); failed != nil {
		t.Fatalf("%v: %s", failed, out)
	}
	raw, err := os.ReadFile(answers) // #nosec G304 -- the file this test asked for
	if err != nil {
		t.Fatal(err)
	}
	var cases []struct {
		In      string `json:"in_b64"`
		Python  string `json:"py_b64"`
		IPEmail bool   `json:"ip_email"`
	}
	if err := json.Unmarshal(raw, &cases); err != nil || len(cases) != lines {
		t.Fatalf("%d cases, %v", len(cases), err)
	}
	showsMore := 0
	for _, c := range cases {
		in, _ := base64.StdEncoding.DecodeString(c.In)
		python, _ := base64.StdEncoding.DecodeString(c.Python)
		got := redact.Scrub(in, nil, c.IPEmail)
		if !redacttest.Shows(redact.DecodeReplace(got), redact.DecodeReplace(python)) {
			if showsMore++; showsMore <= 5 {
				t.Logf("in     %.600q\n python %.600q\n go     %.600q", in, python, got)
			}
		}
	}
	if showsMore != 0 {
		t.Errorf("%d of %d lines show text Python hid", showsMore, lines)
	}
}

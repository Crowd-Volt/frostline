package parity

import (
	"encoding/base64"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"sync"
	"sync/atomic"
	"testing"

	"frostline/domain/redact"
	"frostline/domain/redact/redacttest"
)

// The floor on a line that holds more than one secret: what one shape hides must not take away what a later one needs to find the
// next. Python's own scrub_bytes answers, run here (testdata/redact_mixed_gen.py,
// REVIEW-1770b's fuzz). When that Python goes, record
// its answers first.
func TestRedactHidesAtLeastWhatPythonHidesOnMixedLines(t *testing.T) {
	t.Parallel()
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3 to ask")
	}
	tools, err := filepath.Abs("../../stack/tools")
	if err != nil {
		t.Fatal(err)
	}
	const lines = 100_000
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
	// the race detector makes a regular expression ten times slower: the lines are shared out
	var showsMore atomic.Int64
	var workers sync.WaitGroup
	const share = 8
	for first := range share {
		workers.Go(func() {
			for i := first; i < len(cases); i += share {
				c := cases[i]
				in, _ := base64.StdEncoding.DecodeString(c.In)
				python, _ := base64.StdEncoding.DecodeString(c.Python)
				got := redact.Scrub(in, nil, c.IPEmail)
				if !redacttest.Shows(redact.DecodeReplace(got), redact.DecodeReplace(python)) && showsMore.Add(1) <= 5 {
					t.Logf("in     %.600q\n python %.600q\n go     %.600q", in, python, got)
				}
			}
		})
	}
	workers.Wait()
	if n := showsMore.Load(); n != 0 {
		t.Errorf("%d of %d lines show text Python hid", n, lines)
	}
}

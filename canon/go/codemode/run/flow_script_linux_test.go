package run_test

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

// The scripts of a Maestro flow (runScript, evalScript) run in this worker too, which the flow engine starts itself
// (canon/stack/tools/frostline_flow_script.py): its tests need the real one.
func TestAFlowsScriptsInTheRealWorker(t *testing.T) {
	goru := os.Getenv("FROSTLINE_TEST_GORU")
	if goru == "" {
		t.Skip("requires a built frostline-goru worker (FROSTLINE_TEST_GORU)")
	}
	tools, err := filepath.Abs("../../../stack/tools")
	if err != nil {
		t.Fatal(err)
	}
	command := exec.CommandContext(t.Context(), "python3", "-B", "-W", "ignore", "-m", "unittest", "discover", "-s", "tests", "-p", "flow_script_worker.py") //nolint:gosec // the repository's own test
	command.Dir = tools
	command.Env = append(os.Environ(), "FROSTLINE_TEST_GORU="+goru)
	out, err := command.CombinedOutput()
	if err != nil || !strings.Contains(string(out), "\nOK\n") {
		t.Fatalf("%v\n%s", err, out)
	}
}

//go:build linux

package main

import (
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"frostline/internal/lastwords"
)

// A core that does not start leaves its reason for the command that finds no core, as the words of that very start, and says the same
// in its own log.
func TestACoreThatDoesNotStartLeavesItsReason(t *testing.T) {
	const child = "FROSTLINE_TEST_CORE_MAIN"
	if os.Getenv(child) != "" {
		os.Args = []string{"frostline-core", "serve", "--home", "../../..", "--wrapper", "/bin/false"}
		main()
		t.Fatal("main returned")
	}
	state := t.TempDir()
	if err := os.Mkdir(filepath.Join(state, "control-socket"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(state, "control-socket", "tap-state.sqlite"), []byte("this is no store at all, and long enough to be read as one"), 0o600); err != nil {
		t.Fatal(err)
	}
	binary, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	cmd := exec.CommandContext(t.Context(), binary, "-test.run=^TestACoreThatDoesNotStartLeavesItsReason$") //nolint:gosec // this test binary
	cmd.Env = append(os.Environ(), child+"=1", "FROSTLINE_STATE="+state, "INVOCATION_ID=this-start")
	out, err := cmd.CombinedOutput()
	var ended *exec.ExitError
	if !errors.As(err, &ended) || ended.ExitCode() != 1 {
		t.Fatalf("the core ended with %v: %s", err, out)
	}
	words := lastwords.Of(state, "this-start")
	if !strings.HasPrefix(words, "open state store: ") {
		t.Fatalf("it left %q and said %s", words, out)
	}
	if !strings.Contains(string(out), "frostline-core: "+words) {
		t.Errorf("its log says something else than %q: %s", words, out)
	}
}

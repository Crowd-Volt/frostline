package main

import (
	"strings"
	"testing"
)

// Build tools read the help of `simctl runtime` to see whether they can ask it, and take the front's own page for a broken simctl.
func TestTheHelpOfSimctlRuntimeIsApples(t *testing.T) {
	app, stdout, stderr := compareApp(t, 501, nil)
	if code := app.run(t.Context(), []string{"simctl", "runtime", "-h"}); code != 0 || stdout.Len() != 0 || !strings.Contains(stderr.String(), "Usage: simctl runtime <operation> <arguments>") ||
		!strings.Contains(stderr.String(), "match list") {
		t.Errorf("%d %q %q", code, stdout, stderr)
	}
	for _, line := range [][]string{{"simctl", "--help"}, {"help", "simctl"}} {
		app, stdout, _ := compareApp(t, 501, nil)
		if code := app.run(t.Context(), line); code != 0 || !strings.Contains(stdout.String(), "frostline simctl WORD") {
			t.Errorf("%v: %d %q", line, code, stdout)
		}
	}
}

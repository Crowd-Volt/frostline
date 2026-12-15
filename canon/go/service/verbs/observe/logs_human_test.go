package observeverbs

import (
	"strings"
	"testing"
)

// A person's `frostline logs` shows the lines it read (dogfood 12-14: only the path, size and count were printed), with an
// app's control characters escaped, and the note on what was left out.
func TestLogsHumanShowsTheLines(t *testing.T) {
	reply := newObject().set("ok", true).set("cmd", "logs").set("path", "/var/lib/frostline/runs/r/run-sh.log").
		set("size", 508).set("count", 3).set("truncated", false).
		set("lines", []string{"wrapper-exit=0", "red \x1b[31mtext\x07", "tab\there"}).
		set("note", "12 runtime lines hidden: --all shows them")
	got := logsHuman(reply)
	want := strings.Join([]string{
		"✓ logs · path /var/lib/frostline/runs/r/run-sh.log, size 508, count 3, truncated False",
		"wrapper-exit=0",
		`red \x1b[31mtext\a`,
		"tab\there",
		"  12 runtime lines hidden: --all shows them",
	}, "\n")
	if got != want {
		t.Fatalf("logsHuman:\n%s\nwant:\n%s", got, want)
	}
}

func TestLogsHumanWithNoLinesIsTheSummary(t *testing.T) {
	reply := newObject().set("ok", true).set("source", "app").set("lines", []string{}).set("cursor", 0)
	if got, want := logsHuman(reply), "✓ logs · source app, cursor 0"; got != want {
		t.Fatalf("logsHuman = %q, want %q", got, want)
	}
}

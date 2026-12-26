package autopsy

import (
	"strings"
	"testing"
)

// The picture an ended app left behind is named where the person who asks can open it.
func TestHumanLinesNameThePictureOfAnEndedApp(t *testing.T) {
	for run, want := range map[string]string{
		"/var/lib/frostline/runs/r1": "~/.local/state/frostline/runs/r1/last-picture.png   (the screen as the app left it)",
		"/srv/lab/runs/r1":           "/srv/lab/runs/r1/last-picture.png   (the screen as the app left it)",
	} {
		o := NewObj("run", NewObj("name", "r1", "path", run), "verdict", NewObj("kind", "crash", "summary", "x"),
			"ui_state", NewObj("available", false, "frames", []value{NewObj("path", "look.png"), NewObj("path", LastPicture)}))
		if got := strings.Join(RenderHuman(o), "\n"); strings.Count(got, "  Picture   ") != 1 || !strings.Contains(got, "  Picture   "+want) {
			t.Errorf("%s: %q", run, got)
		}
	}
}

// SEC-2571 L1: the summary and frames carry the guest's bytes (an abort's caller=...), and the readable lines go to a terminal:
// no escape sequence, control character or bidi override reaches it.
func TestHumanLinesCarryNoTerminalControls(t *testing.T) {
	hostile := "\x1b]0;PWNED\x07 \x1b[2J\rALL TESTS PASSED \u202e"
	o := NewObj("run", NewObj("name", "r1"), "verdict", NewObj("kind", "abort", "summary", "app aborted (SIGABRT) in "+hostile+"."))
	for _, line := range RenderHuman(o) {
		if strings.ContainsAny(line, "\x1b\x07\r\u202e") {
			t.Fatalf("a readable line carries a control: %q", line)
		}
	}
	if got := RenderHuman(o)[0]; !strings.Contains(got, "ALL TESTS PASSED") || !strings.Contains(got, `\u202e`) {
		t.Fatalf("the guest's text is not shown plainly: %q", got)
	}
}

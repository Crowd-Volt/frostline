package autopsy

import (
	"strings"
	"testing"
)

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

package observe

import "testing"

func TestTerminalTextRemovesCompleteControls(t *testing.T) {
	text := "Start\x1b[31mred\x1b[0m \x1b]0;title\aend\u009b1m!"
	if got := TerminalText(text); got != "Startred end!" {
		t.Fatalf("terminal text = %q", got)
	}
}

func TestOutputsEscapeGuestStringsButRowsKeepThemRaw(t *testing.T) {
	label := "Line one\nLine \x1b[31mtwo"
	row := RefRow{Label: &label, Description: "near '" + label + "'", RefTraits: RefTraits{Value: "a\tb"}}
	safe := row.Terminal()
	if *safe.Label != "Line oneLine two" || safe.Value != "ab" || safe.Description != "near 'Line oneLine two'" {
		t.Fatalf("unsafe terminal row: %+v", safe)
	}
	if *row.Label != label {
		t.Fatalf("terminal copy changed the stored row: %q", *row.Label)
	}
	summary := LabelSummary{Labels: []LabelRow{{Label: label, Identifier: "i\x07d", Process: "p\x1b]0;x\a"}},
		Examples: []HiddenNode{{Class: "C\x00ls"}}}
	summary.Terminal()
	if got := summary.Labels[0]; got.Label != "Line oneLine two" || got.Identifier != "id" || got.Process != "p" ||
		summary.Examples[0].Class != "Cls" {
		t.Fatalf("unsafe summary: %+v", summary)
	}
	match := LabelMatch{Label: label, Class: "A\nB", Process: "\x1bPpayload\x1b\\ok"}
	match.Terminal()
	if match.Label != "Line oneLine two" || match.Class != "AB" || match.Process != "ok" {
		t.Fatalf("unsafe match: %+v", match)
	}
}

package observe

import (
	"fmt"
	"testing"
)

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

// review of #1447 r2 (nit from #1555), root's decision on LRM and RLM: U+202A to U+202E and U+2066 to U+2069 (embeddings,
// overrides and isolates) are format characters, not controls, and a guest label with one can reorder the row it is
// printed in, so they are written as visible escapes. The plain marks LRM and RLM (U+200E, U+200F) are kept: right-to-left
// labels carry them and Python prints them. So are the joiners and the other format characters a label needs (ZWJ and
// ZWNJ in emoji and Indic scripts).
func TestTerminalTextWritesBidiControlsAsVisibleEscapes(t *testing.T) {
	for _, r := range []rune{'\u202a', '\u202b', '\u202c', '\u202d', '\u202e', '\u2066', '\u2067', '\u2068', '\u2069'} {
		want := "pay" + fmt.Sprintf("\\u%04x", r) + "txt"
		if got := TerminalText("pay" + string(r) + "txt"); got != want {
			t.Errorf("U+%04X: %q, want %q", r, got, want)
		}
	}
	if got := TerminalText("evil\u202egnp.exe"); got != "evil"+"\\"+"u202egnp.exe" {
		t.Errorf("an override in a file name: %q", got)
	}
	for _, kept := range []string{"👨\u200d👩\u200d👧", "क\u200cष", "שלום עולם", "مرحبا", "⁥x", "\u202fPM", "\u2060"} {
		if got := TerminalText(kept); got != kept {
			t.Errorf("%q must pass unchanged, got %q", kept, got)
		}
	}
	// Controls and escapes beside a bidi mark are still removed.
	if got := TerminalText("a\x1b[31m\u202eb\x07"); got != "a"+"\\"+"u202eb" {
		t.Errorf("mixed: %q", got)
	}
	for _, r := range []rune{0x200e, 0x200f} {
		if got := TerminalText("a" + string(r) + "b"); got != "a"+string(r)+"b" {
			t.Errorf("U+%04X must pass unchanged: %q", r, got)
		}
	}
	// The escape covers exactly the ranges named: the code points next to them are not bidirectional controls.
	for _, r := range []rune{0x200d, 0x2010, 0x2029, 0x2065, 0x206a, 0x206f} {
		if got := TerminalText("a" + string(r) + "b"); got != "a"+string(r)+"b" {
			t.Errorf("U+%04X is not a bidirectional control: %q", r, got)
		}
	}
}

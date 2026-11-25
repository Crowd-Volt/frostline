package observe

import (
	"fmt"
	"strings"
	"unicode"
	"unicode/utf8"
)

// TerminalText removes control characters and complete terminal escape
// sequences, and writes the bidirectional embeddings, overrides and isolates
// (U+202A to U+202E, U+2066 to U+2069) as visible \uXXXX text, so a guest label
// cannot reorder the line it is printed in. The marks LRM and RLM (U+200E,
// U+200F) pass unchanged: right-to-left labels carry them. Guest
// strings stay raw inside the validated tree, because the legacy reference file
// and label matching compare them exactly; escape them only where they reach a
// terminal or a caller.
func TerminalText(text string) string {
	if strings.IndexFunc(text, func(r rune) bool { return unicode.IsControl(r) || isBidiControl(r) }) == -1 {
		return text
	}
	var out strings.Builder
	for text != "" {
		r, size := utf8.DecodeRuneInString(text)
		text = text[size:]
		switch r {
		case '\x1b':
			text = skipEscape(text)
		case '\u009b': // CSI
			text = skipCSI(text)
		case '\u009d': // OSC
			text = skipControlString(text, true)
		case '\u0090', '\u0098', '\u009e', '\u009f': // DCS, SOS, PM, APC
			text = skipControlString(text, false)
		default:
			switch {
			case isBidiControl(r):
				fmt.Fprintf(&out, "\\u%04x", r)
			case !unicode.IsControl(r):
				out.WriteRune(r)
			}
		}
	}
	return out.String()
}

// isBidiControl reports the embeddings, overrides and isolates: the format characters that can reorder a line. The
// plain marks LRM and RLM (U+200E, U+200F) are not among them; right-to-left labels carry them, and Python prints them.
func isBidiControl(r rune) bool {
	return r >= '\u202a' && r <= '\u202e' || r >= '\u2066' && r <= '\u2069'
}

func skipEscape(text string) string {
	if text == "" {
		return text
	}
	switch text[0] {
	case '[':
		return skipCSI(text[1:])
	case ']':
		return skipControlString(text[1:], true)
	case 'P', 'X', '^', '_':
		return skipControlString(text[1:], false)
	default:
		i := 0
		for i < len(text) && text[i] >= 0x20 && text[i] <= 0x2f {
			i++
		}
		if i < len(text) && text[i] >= 0x30 && text[i] <= 0x7e {
			i++
		}
		return text[i:]
	}
}

func skipCSI(text string) string {
	for i := range len(text) {
		b := text[i]
		if b >= 0x40 && b <= 0x7e {
			return text[i+1:]
		}
		if b < 0x20 || b > 0x3f {
			return text[i:]
		}
	}
	return ""
}

func skipControlString(text string, osc bool) string {
	for text != "" {
		if strings.HasPrefix(text, "\x1b\\") {
			return text[2:]
		}
		r, n := utf8.DecodeRuneInString(text)
		text = text[n:]
		if r == '\u009c' || r == '\a' && osc {
			return text
		}
	}
	return ""
}

// Terminal replaces every string that came from the guest with its terminal
// safe form, in place. Use it on a summary that no one else holds.
func (s *LabelSummary) Terminal() {
	for i := range s.Labels {
		row := &s.Labels[i]
		row.Label, row.Identifier, row.Process = TerminalText(row.Label), TerminalText(row.Identifier), TerminalText(row.Process)
	}
	for i := range s.Examples {
		s.Examples[i].Class = TerminalText(s.Examples[i].Class)
	}
}

// Terminal replaces the match's guest strings with their terminal safe form,
// in place.
func (m *LabelMatch) Terminal() {
	m.Label, m.Class, m.Process = TerminalText(m.Label), TerminalText(m.Class), TerminalText(m.Process)
}

// Terminal returns a copy of the row with terminal safe strings. The stored
// ref file keeps the raw strings that the legacy resolver compares.
func (r *RefRow) Terminal() RefRow {
	safe := *r
	if r.Label != nil {
		label := TerminalText(*r.Label)
		safe.Label = &label
	}
	safe.Description = TerminalText(r.Description)
	safe.Value, safe.Placeholder = TerminalText(r.Value), TerminalText(r.Placeholder)
	return safe
}

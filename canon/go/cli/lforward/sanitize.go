package lforward

import (
	"strings"
	"unicode"
)

// Clean drops the control characters of text that came from the box (or from a process the box influences) before it is stored
// or printed: an escape sequence in it could write the terminal's clipboard, clear the screen or spoof a link. A tab stays; a
// line break becomes a space. JSON output escapes control bytes on its own, so this is for what a person reads.
func Clean(text string) string {
	return strings.Map(func(r rune) rune {
		switch {
		case r == '\t':
			return r
		case r == '\n' || r == '\r':
			return ' '
		case unicode.IsControl(r) || r == 0x2028 || r == 0x2029 || r == 0xfeff:
			return -1
		}
		return r
	}, text)
}

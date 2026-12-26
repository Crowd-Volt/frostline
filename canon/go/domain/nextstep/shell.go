package nextstep

import (
	"fmt"
	"strings"
	"unicode"
	"unicode/utf8"
)

// ShellQuote is a text as one word of a command that a person or an agent pastes into a shell: shlex.quote, and frostline_errors.shell_word.
// A label, an app's name and a path are not our words, and quotes written for Go or for JSON are not a shell's. A text with a control
// character is written as $'...', so it stays on one line and none reaches the terminal raw.
func ShellQuote(s string) string {
	switch {
	case s == "":
		return "''"
	case strings.ContainsFunc(s, unicode.IsControl) || !utf8.ValidString(s):
		return ansiWord(s)
	case !strings.ContainsFunc(s, shellSpecial):
		return s
	}
	return "'" + strings.ReplaceAll(s, "'", `'"'"'`) + "'"
}

// ShellWords is a whole call's words, each as ShellQuote writes it.
func ShellWords(words []string) string {
	written := make([]string, len(words))
	for i, word := range words {
		written[i] = ShellQuote(word)
	}
	return strings.Join(written, " ")
}

func shellSpecial(r rune) bool {
	return (r < 'a' || r > 'z') && (r < 'A' || r > 'Z') && (r < '0' || r > '9') && !strings.ContainsRune("@%+=:,./-_", r)
}

// ansiWord is s in the form that bash and zsh read escapes in: a control character, a quote, a backslash and a byte that is no text as octal
// numbers. A plain sh, which does not know the form, reads one word too.
func ansiWord(s string) string {
	var out strings.Builder
	out.WriteString("$'")
	for size := 0; s != ""; s = s[size:] {
		var r rune
		r, size = utf8.DecodeRuneInString(s)
		switch {
		case r == '\n':
			out.WriteString(`\n`)
		case r == '\t':
			out.WriteString(`\t`)
		case unicode.IsControl(r) || r == '\'' || r == '\\' || r == utf8.RuneError && size == 1:
			for _, b := range []byte(s[:size]) {
				_, _ = fmt.Fprintf(&out, `\%03o`, b)
			}
		default:
			out.WriteString(s[:size])
		}
	}
	out.WriteByte('\'')
	return out.String()
}

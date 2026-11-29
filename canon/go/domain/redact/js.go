package redact

import (
	"regexp"
	"unicode"
	"unicode/utf8"
)

// uniSpace is Python's \s in a str pattern: every character str.isspace() is true for.
const uniSpace = `\t\n\v\f\r\x{1c}-\x{1f} \x{85}\x{a0}\x{1680}\x{2000}-\x{200a}\x{2028}\x{2029}\x{202f}\x{205f}\x{3000}`

var jsShapes = []struct {
	pattern *regexp.Regexp
	replace string
}{
	{regexp.MustCompile(`(?i)(bearer|basic)[` + uniSpace + `]+[A-Za-z0-9._~+/=-]{8,}`), "${1} " + Redacted},
	{regexp.MustCompile(`eyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]*`), "<redacted-jwt>"},
	{regexp.MustCompile(`(?i)((?:access|refresh|id|auth|session|csrf|api|secret|private)?[_-]?(?:token|key|secret|password|passwd|pwd|cookie|authorization|signature|sig)["']?[` +
		uniSpace + `]*[:=][` + uniSpace + `]*["']?)[^` + uniSpace + `"'&,;}]{4,}`), "${1}" + Redacted},
	{regexp.MustCompile(`[A-Za-z0-9+_=-]{40,}`), Redacted},
}

// JSRedact is the token filter the in-app console sink applies, again at read time (older logs, rows of older kits).
func JSRedact(text string) string {
	for i, shape := range jsShapes {
		if i == 0 {
			text = replaceAtWordStart(shape.pattern, text, shape.replace)
			continue
		}
		text = shape.pattern.ReplaceAllString(text, shape.replace)
	}
	return text
}

// replaceAtWordStart is ReplaceAllString for a pattern that Python spells with a leading \b: its \w holds every letter and digit of
// Unicode, Go's only ASCII, so the boundary is checked on the rune before the match.
func replaceAtWordStart(pattern *regexp.Regexp, text, template string) string {
	var out []byte
	at, from := 0, 0
	for from < len(text) {
		loc := pattern.FindStringSubmatchIndex(text[from:])
		if loc == nil {
			break
		}
		start := from + loc[0]
		if before, _ := utf8.DecodeLastRuneInString(text[:start]); start > 0 && isWordRune(before) {
			from = start + 1
			continue
		}
		out = append(out, text[at:start]...)
		out = pattern.ExpandString(out, template, text[from:], loc)
		at = from + loc[1]
		from = at
	}
	if out == nil {
		return text
	}
	return string(append(out, text[at:]...))
}

func isWordRune(r rune) bool {
	return r == '_' || unicode.IsLetter(r) || unicode.IsDigit(r) || unicode.IsNumber(r)
}

// DecodeReplace is Python's bytes.decode("utf-8", "replace"): one U+FFFD for each maximal invalid part, where Go's conversion gives
// one for each invalid byte.
func DecodeReplace(raw []byte) string {
	if utf8.Valid(raw) {
		return string(raw)
	}
	out := make([]rune, 0, len(raw))
	for i := 0; i < len(raw); {
		r, size := utf8.DecodeRune(raw[i:])
		if r != utf8.RuneError || size > 1 {
			out = append(out, r)
			i += size
			continue
		}
		i += invalidLength(raw[i:])
		out = append(out, utf8.RuneError)
	}
	return string(out)
}

// invalidLength is how many bytes of a maximal invalid subpart start at raw[0]: a lead byte with the continuation bytes that can still
// belong to a well-formed sequence, or the one byte that can begin none.
func invalidLength(raw []byte) int {
	lead := raw[0]
	need, low, high := 0, byte(0x80), byte(0xbf)
	switch {
	case lead >= 0xc2 && lead <= 0xdf:
		need = 1
	case lead == 0xe0:
		need, low = 2, 0xa0
	case lead >= 0xe1 && lead <= 0xec, lead == 0xee, lead == 0xef:
		need = 2
	case lead == 0xed:
		need, high = 2, 0x9f
	case lead == 0xf0:
		need, low = 3, 0x90
	case lead >= 0xf1 && lead <= 0xf3:
		need = 3
	case lead == 0xf4:
		need, high = 3, 0x8f
	default:
		return 1
	}
	n := 1
	for n <= need && n < len(raw) {
		b := raw[n]
		if b < low || b > high {
			break
		}
		low, high = 0x80, 0xbf
		n++
	}
	return n
}

package runverbs

import (
	"strings"
	"unicode"
	"unicode/utf8"

	"frostline/domain/lazyre"
)

// nextMax is the most code points of a hint a script reads; a longer one is dropped. Our longest, for a device that another agent session
// started (service/custody.go), has 395 with the longest name; its test holds it under this number.
const nextMax = 400

// hostPathPattern is frostline_run._HOST_PATH with Python's Unicode \s and \w: a path that starts at the root, the home
// folder or a relative step, or one of the box's well-known top folders.
var hostPathPattern = lazyre.New( //nolint:gochecknoglobals // a compiled constant
	"(?:^|[\\t-\\r\\x{1C}-\\x{20}\\x{85}\\x{A0}\\x{1680}\\x{2000}-\\x{200A}\\x{2028}\\x{2029}\\x{202F}\\x{205F}\\x{3000}=(\"'`:,])(?:~|\\.{1,2})?/[\\p{L}\\p{N}_.@%+~-]" +
		"|/(?:home|root|etc|var|tmp|opt|usr|Users|mnt|srv|run|proc|dev|Volumes|private)/")

// sudoPattern is the word sudo in any case (Python's re.IGNORECASE: ſ is an s); the word boundaries are checked apart.
var sudoPattern = lazyre.New(`(?i)sudo`) //nolint:gochecknoglobals // a compiled constant

// safeNext is frostline_run.safe_next: VALUE as a hint a script may read, or false. Control, format (BiDi) and line-separator
// characters are removed, runs of space folded; a hint longer than nextMax, one naming a host path, or (for a member) an admin-only
// option or sudo, in these letters or in wide ones, is dropped whole: half a command is worse than none. The rest stays as it was
// written (Python gave the plain form, NFKC, and cut a long one): a label in a command is found, and is one word, only in its own letters.
func safeNext(value any, member bool, adminFlags []string) (string, bool) {
	raw, ok := value.(string)
	if !ok {
		return "", false
	}
	var kept strings.Builder
	for _, r := range raw {
		switch r {
		case '\n', '\r', '\t', '\v', '\f', 0x85, 0x2028, 0x2029:
			r = ' '
		}
		if !removedCategory(r) {
			kept.WriteRune(r)
		}
	}
	text := strings.Join(nextFields(kept.String()), " ")
	plain := nfkc(text) // to look at, never to give back
	if text == "" || utf8.RuneCountInString(text) > nextMax || hostPathPattern.MatchString(plain) {
		return "", false
	}
	if member && (namesSudo(plain) || namesAdminFlag(plain, adminFlags)) {
		return "", false
	}
	return text, true
}

// removedCategory is a character of the categories safe_next removes: Cc, Cf, Cs, Co, Cn (no category), Zl and Zp.
func removedCategory(r rune) bool {
	if unicode.In(r, unicode.Cc, unicode.Cf, unicode.Cs, unicode.Co, unicode.Zl, unicode.Zp) {
		return true
	}
	return !unicode.In(r, unicode.L, unicode.M, unicode.N, unicode.P, unicode.S, unicode.Z)
}

// nextWordRune is Python's Unicode \w for one character: a letter, a number or the underscore.
func nextWordRune(r rune) bool { return r == '_' || unicode.IsLetter(r) || unicode.IsNumber(r) }

// standsAlone reports text[start:end] with no word character or '-' just before or just after it ((?<![\w-]) and (?![\w-])).
func standsAlone(text string, start, end int) bool {
	if before, size := utf8.DecodeLastRuneInString(text[:start]); size > 0 && (before == '-' || nextWordRune(before)) {
		return false
	}
	after, size := utf8.DecodeRuneInString(text[end:])
	return size == 0 || after != '-' && !nextWordRune(after)
}

// namesSudo is frostline_run._SUDO's search.
func namesSudo(text string) bool {
	for _, at := range sudoPattern.FindAllStringIndex(text, -1) {
		if standsAlone(text, at[0], at[1]) {
			return true
		}
	}
	return false
}

// namesAdminFlag is frostline_run._names_admin_flag: does TEXT name an admin-only option, however it is attached: `--flag
// value`, `--flag=value`, in brackets, quotes or before punctuation? A longer option that merely starts with the same letters
// (`--from-limit` vs `--from`) is its own name. Every occurrence of each flag is tried, overlapping ones too.
func namesAdminFlag(text string, flags []string) bool {
	for _, flag := range flags {
		if flag == "" {
			continue
		}
		for from := 0; from <= len(text); {
			i := strings.Index(text[from:], flag)
			if i < 0 {
				break
			}
			start := from + i
			if standsAlone(text, start, start+len(flag)) {
				return true
			}
			_, size := utf8.DecodeRuneInString(text[start:])
			from = start + max(size, 1)
		}
	}
	return false
}

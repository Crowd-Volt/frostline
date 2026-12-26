package runverbs

import (
	"strings"
	"unicode/utf8"

	"frostline/domain/nextstep"
)

// commandMax is the most code points of a command that a script reads: a label has at most 200, and quotes and the phone's name stand around it.
const commandMax = 400

// SafeCommand is a verb's next command as a script may read it, false for none. It runs as it is written or it is no use: one that is too long, or
// has a character that a script is not shown, is dropped, never cut or changed. The rest of the rules are SafeNext's.
func SafeCommand(value jsonValue, member bool) (string, bool) {
	line, ok := value.(string)
	if !ok || !nextstep.IsCommand(line) || utf8.RuneCountInString(line) > commandMax || strings.ContainsFunc(line, removedCategory) {
		return "", false
	}
	plain := nfkc(line) // to look at, never to give back
	if hostPathPattern.MatchString(plain) || member && (namesSudo(plain) || namesAdminFlag(plain, AdminOnlyFlags())) {
		return "", false
	}
	return line, true
}

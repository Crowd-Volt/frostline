package logs

import (
	"errors"
	"fmt"
	"regexp"
	"regexp/syntax"
	"strings"

	"frostline/domain/nextstep"
)

// Dialect is how the answer names the pattern language of --grep.
const Dialect = "Go regular expression (RE2): alternation is a|b; \\| is a literal bar; no lookaround and no backreferences"

// PatternError is a --grep pattern the Go regular-expression syntax does not have, said in words.
type PatternError struct {
	Message string
	Step    nextstep.Step
}

func (e *PatternError) Error() string { return e.Message }

// unsupported are the Python-only spellings: what each is called, so the error can name it.
var unsupported = []struct{ spelling, name string }{
	{"(?=", "lookahead"}, {"(?!", "negative lookahead"}, {"(?<=", "lookbehind"}, {"(?<!", "negative lookbehind"},
	{"(?>", "an atomic group"}, {"(?P=", "a named backreference"}, {"(?(", "a conditional group"},
}

// Compile reads a --grep pattern. RE2 has no lookaround and no backreferences, which Python's re does: a pattern that uses one is
// refused with the name of the feature, not with a regexp message about "invalid or unsupported Perl syntax".
func Compile(pattern string) (*regexp.Regexp, error) {
	rx, err := regexp.Compile(pattern)
	if err == nil {
		return rx, nil
	}
	for _, u := range unsupported {
		if strings.Contains(pattern, u.spelling) {
			return nil, &PatternError{Message: fmt.Sprintf("--grep uses %s (%s), which the pattern language here does not have: it is a %s",
				u.name, u.spelling, Dialect), Step: nextstep.Words("match the neighbouring text in the pattern itself, or read more lines with --tail and filter them yourself")}
		}
	}
	var syntaxError *syntax.Error
	if errors.As(err, &syntaxError) && syntaxError.Code == syntax.ErrInvalidEscape && len(syntaxError.Expr) == 2 &&
		syntaxError.Expr[0] == '\\' && syntaxError.Expr[1] >= '1' && syntaxError.Expr[1] <= '9' {
		return nil, &PatternError{Message: fmt.Sprintf("--grep uses a backreference (%s), which the pattern language here does not have: it is a %s",
			syntaxError.Expr, Dialect), Step: nextstep.Words("repeat the group in the pattern, or read more lines with --tail and filter them yourself")}
	}
	return nil, &PatternError{Message: fmt.Sprintf("--grep is not a valid pattern (%s): it is a %s", err, Dialect), Step: nextstep.Help("logs")}
}

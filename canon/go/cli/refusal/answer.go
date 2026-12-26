package refusal

import (
	"encoding/json"
	"fmt"
	"io"
	"unicode"
	"unicode/utf8"

	"frostline/domain/nextstep"
	"frostline/render"
)

// Answer is the front's refusal of a call: the message and its next step on stderr, and for a JSON caller the object on stdout.
type Answer struct {
	Verb, Message string
	Kind          render.ClientErrorKind
	Said          nextstep.Said
	Exit          int
}

// Write prints the refusal.
func (a *Answer) Write(stdout, stderr io.Writer, asJSON bool) error {
	if a.Kind == render.ClientRemoved {
		_, _ = fmt.Fprintf(stderr, "removed: %s\n", a.Message)
	} else {
		first, width := utf8.DecodeRuneInString(a.Message)
		display := a.Message
		if width > 0 {
			display = string(unicode.ToUpper(first)) + a.Message[width:]
		}
		_, _ = fmt.Fprintf(stderr, "x %s\n", display)
	}
	for _, line := range a.Said.Lines() {
		_, _ = fmt.Fprintln(stderr, line)
	}
	if !asJSON {
		return nil
	}
	return json.NewEncoder(stdout).Encode(struct { //nolint:wrapcheck // the caller reports a failed write as it is
		Command string                 `json:"cmd"`
		Error   render.ClientErrorKind `json:"error"`
		Message string                 `json:"message"`
		nextstep.Said
		Exit int  `json:"exit"`
		OK   bool `json:"ok"`
	}{a.Verb, a.Kind, a.Message, a.Said, a.Exit, false})
}

package render

import (
	"encoding/json"
	"fmt"
	"io"
	"unicode"
	"unicode/utf8"
)

// ClientErrorKind identifies a failure produced before dispatch or while publishing output.
type ClientErrorKind string

// The caller-side error kinds in the public JSON envelope.
const (
	ClientUsage       ClientErrorKind = "usage"
	ClientPermission  ClientErrorKind = "permission"
	ClientRemoved     ClientErrorKind = "removed"
	ClientPublication ClientErrorKind = "publication"
	ClientUnreachable ClientErrorKind = "unreachable"
)

// ClientError is the front's refusal of a call: the message and its next step on stderr (a removed name says so alone), and
// for a JSON caller the envelope on stdout.
type ClientError struct {
	Verb, Message, Next string
	Kind                ClientErrorKind
	Exit                int
}

// Write prints the refusal.
func (e *ClientError) Write(stdout, stderr io.Writer, asJSON bool) error {
	if e.Kind == ClientRemoved {
		_, _ = fmt.Fprintf(stderr, "removed: %s\n", e.Message)
	} else {
		first, width := utf8.DecodeRuneInString(e.Message)
		display := e.Message
		if width > 0 {
			display = string(unicode.ToUpper(first)) + e.Message[width:]
		}
		_, _ = fmt.Fprintf(stderr, "x %s\n  Next:  %s\n", display, e.Next)
	}
	if !asJSON {
		return nil
	}
	return json.NewEncoder(stdout).Encode(struct { //nolint:wrapcheck // the caller reports a failed write as it is
		Command string          `json:"cmd"`
		Error   ClientErrorKind `json:"error"`
		Message string          `json:"message"`
		Next    string          `json:"next"`
		Exit    int             `json:"exit"`
		OK      bool            `json:"ok"`
	}{e.Verb, e.Kind, e.Message, e.Next, e.Exit, false})
}

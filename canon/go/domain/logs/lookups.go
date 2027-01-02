package logs

import (
	"bytes"
	"fmt"
	"strings"

	"frostline/domain/lazyre"
)

// iOS looks for its accessibility server when an app moves on the screen, and logs a message of some twenty lines each time there is
// none: a first line, the calls that led to it, one per line, and a ")". A device runs no com.apple.iphone.axserver, so an app's log fills
// with a message that says nothing of the app. A read that leaves the runtime's lines out leaves these messages out too, and counts
// them. Only a whole message is left out: a list of calls the app logged itself, or a message whose start or end the read does not
// have, is shown.
var (
	lookupFirst = lazyre.New(`^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+[+-]\d{4} .+\[\d+:\d+\] \[AXRuntimeCommon\] AX Lookup problem - ` +
		`errorCode:\d+ error:[^:]+ portName:'com\.apple\.iphone\.axserver' PID:\d+ \($`)
	lookupCall = lazyre.New(`^\t\d+ +[^ ].* 0x[0-9a-f]+ .+ \+ \d+$`)
)

const (
	// lookupLines and lookupLine bound what is held of a message until it is known to be one: its calls, and the bytes of each.
	lookupLines = 128
	lookupLine  = 4096
)

func isLookupFirst(line []byte) bool {
	return bytes.HasSuffix(line, []byte(" (")) && len(line) <= lookupLine && lookupFirst.Match(line)
}

func isLookupLast(line []byte) bool { return len(line) == 1 && line[0] == ')' }

func isLookupCall(line []byte) bool {
	return len(line) > 1 && line[0] == '\t' && len(line) <= lookupLine && lookupCall.Match(line)
}

// lookups takes the lines of a log in order, or last to first, and passes on all but the whole messages.
type lookups struct {
	// line takes a line that is shown; false stops the read.
	line func(rawLine) bool
	held []rawLine
	// messages is how many were left out, lines how many lines they had.
	messages, lines int64
	// back says the lines come last to first.
	back bool
}

// push takes the next line; false stops the read.
func (k *lookups) push(l rawLine) bool {
	opens, closes := isLookupFirst, isLookupLast
	if k.back {
		opens, closes = closes, opens
	}
	if len(k.held) != 0 {
		switch {
		case closes(l.text):
			k.messages, k.lines = k.messages+1, k.lines+int64(len(k.held))+1
			k.held = k.held[:0]
			return true
		case len(k.held) <= lookupLines && isLookupCall(l.text):
			k.hold(l)
			return true
		case !k.release():
			return false
		}
	}
	if opens(l.text) {
		k.hold(l)
		return true
	}
	return k.line(l)
}

func (k *lookups) hold(l rawLine) {
	l.text = bytes.Clone(l.text)
	k.held = append(k.held, l)
}

// release shows the held lines: they are no whole message. A read ends with it.
func (k *lookups) release() bool {
	held := k.held
	k.held = nil
	for _, l := range held {
		if !k.line(l) {
			return false
		}
	}
	return true
}

// withoutLookups is lines without the whole messages.
func withoutLookups(lines []string) (kept []string, messages, dropped int64) {
	kept = make([]string, 0, len(lines))
	k := lookups{line: func(l rawLine) bool { kept = append(kept, string(l.text)); return true }}
	for _, line := range lines {
		k.push(rawLine{text: []byte(line)})
	}
	k.release()
	return kept, k.messages, k.lines
}

// HiddenNote says what a read left out: lines is how many, lookups how many of iOS's messages are among them.
func HiddenNote(lines, lookups int64) string {
	var b strings.Builder
	fmt.Fprintf(&b, "%d runtime lines (frostline-*, linux-display, darling: and their dumps) were skipped: --all shows them, --grep RE searches them", lines)
	if lookups != 0 {
		plural := "s"
		if lookups == 1 {
			plural = ""
		}
		fmt.Fprintf(&b, "; among them %d \"AX Lookup problem\" message%s of iOS about com.apple.iphone.axserver, which a device does not run", lookups, plural)
	}
	return b.String()
}

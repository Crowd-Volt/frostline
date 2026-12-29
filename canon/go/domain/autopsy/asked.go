package autopsy

import (
	"fmt"
	"regexp"
	"slices"
	"strings"
)

// startOfExtension is the number behind the log's name of an extension: each start of it writes its own.
var startOfExtension = regexp.MustCompile(`\.[0-9]{1,9}$`)

// askedBy says whether a log is that of a program of iOS which a question starts: a service, or an extension of iOS's own. Such
// a log is a file of its own (frames/<tag>.stderr), so nothing that the app writes into its log is taken for it.
func (e *evidence) askedBy(file string) string {
	tag := startOfExtension.ReplaceAllString(inferProc(file), "")
	if tag == "" || !e.asked[tag] {
		return ""
	}
	return tag
}

// setAsked takes the crashes of those programs out of what the verdict is made from. iOS ends and starts them by itself, on an iPhone too,
// and the app goes on: its autopsy said "crash" for one of them, and stood before a crash of the app itself.
func (e *evidence) setAsked() {
	if len(e.asked) == 0 {
		return
	}
	keep(&e.nativeFaults, func(x *nativeFault) bool { return !e.aside(x.file, x.line, signalName(x.signal)) })
	keep(&e.aborts, func(x *abortEvent) bool { return !e.aside(x.file, x.line, "SIGABRT") })
	keep(&e.exits, func(x *exitEvent) bool {
		if e.askedBy(x.file) == "" {
			return true
		}
		how := x.status.signame
		if x.status.signal == 0 && x.status.exitCode != nil {
			how = fmt.Sprintf("exit status %d", *x.status.exitCode)
		}
		if x.status.failed() {
			e.aside(x.file, x.line, how)
		}
		return false
	})
	keep(&e.abortReasons, func(x *abortReason) bool { return e.askedBy(x.file) == "" })
	keep(&e.fatals, func(x *fatalLine) bool { return !e.aside(x.file, x.line, "a fatal error") })
}

// aside notes how such a program ended, once a program; false for any other log.
func (e *evidence) aside(file string, line int, how string) bool {
	tag := e.askedBy(file)
	if tag == "" {
		return false
	}
	if !slices.ContainsFunc(e.setAside, func(s string) bool { return strings.HasPrefix(s, programName(tag)+" (") }) {
		e.setAside = append(e.setAside, fmt.Sprintf("%s (%s, %s:%d)", programName(tag), how, file, line))
	}
	return true
}

// setAsideCap is how many of them the summary names.
const setAsideCap = 3

// setAsideText tells of them beside the verdict: none of them is the app.
func (e *evidence) setAsideText() string {
	if len(e.setAside) == 0 {
		return ""
	}
	more := ""
	if n := len(e.setAside) - setAsideCap; n > 0 {
		more = fmt.Sprintf(" and %d more", n)
	}
	return "Not the app: iOS's own " + strings.Join(e.setAside[:min(len(e.setAside), setAsideCap)], ", ") + more +
		" ended by itself, after a question had started it."
}

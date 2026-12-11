package observe

import (
	"encoding/json"
	"strings"
	"unicode"
)

// abortReasonRunes bounds an abort's reason as Python's abort_reason does.
const abortReasonRunes = 240

// AbortReason is the reason the supervisor recorded with an app's exit (the session's app_exit: the app's own fatal line before its
// abort, which frostline_runs.abort_reason scrubbed and bounded), or "" when the record names none. The line is the guest's words:
// every control or format character shows as '?' again here and it is cut to 240 characters, as Python does, whatever the record
// holds (density-5, REPRO cv-openlink-exit: a step that met an aborted app says why, the same in Go and Python).
func AbortReason(record []byte) string {
	var exit struct {
		Reason any `json:"abort_reason"`
	}
	if len(record) == 0 || json.Unmarshal(record, &exit) != nil {
		return ""
	}
	text, ok := exit.Reason.(string)
	if !ok {
		return ""
	}
	text = strings.TrimSpace(MarkControls(text))
	if runes := []rune(text); len(runes) > abortReasonRunes {
		text = string(runes[:abortReasonRunes])
	}
	return text
}

// MarkControls shows every control or format character of a guest's text, and the line and paragraph separators, as '?': what
// Python's scrub does to an abort's reason, for any app-chosen text a reply or an autopsy repeats (a log's file name, SEC-2608 F5).
func MarkControls(text string) string {
	return strings.Map(func(r rune) rune {
		if unicode.IsControl(r) || unicode.In(r, unicode.Cf, unicode.Zl, unicode.Zp) {
			return '?'
		}
		return r
	}, text)
}

// quoteEscaper keeps an abort's reason inside its quotes: the app cannot close them and go on in the reply's own voice.
var quoteEscaper = strings.NewReplacer(`\`, `\\`, `"`, `\"`)

// AbortedText says an abort's reason as what it is, the app's own claim in its log, quoted with its own quotes and backslashes
// escaped: "" for no reason.
func AbortedText(reason string) string {
	if reason == "" {
		return ""
	}
	return `its log says it aborted: "` + quoteEscaper.Replace(reason) + `"`
}

// AbortedAlsoText is AbortedText beside another cause the reply names first (the render watchdog's kill).
func AbortedAlsoText(reason string) string {
	if reason == "" {
		return ""
	}
	return `its log also says it aborted: "` + quoteEscaper.Replace(reason) + `"`
}

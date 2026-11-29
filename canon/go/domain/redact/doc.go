// Package redact is the scrubber every log line leaves through: known secret values, the shapes of tokens and keys, key=value
// assignments, the text of secure fields, and (for a report) e-mail addresses and public IP addresses. It is Python's
// frostline_report.scrub_bytes, and a line is scrubbed the same or more: Go's regexp is RE2, which has no lookaround, so the
// patterns that used one check the neighbouring bytes by hand, and the byte classes spell out what Python's bytes patterns match
// (its \s includes the vertical tab).
package redact

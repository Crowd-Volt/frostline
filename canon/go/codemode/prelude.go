package codemode

import (
	"strconv"
	"strings"

	"frostline/schema"
)

// Prelude renders the worker prelude. startedMS is the run's start in Unix milliseconds, the origin of the script's clock.
func (s *Surface) Prelude(startedMS int64) string {
	declarations := &value{kind: kindObject}
	for _, entry := range s.Entries() {
		declarations.members = append(declarations.members, member{
			key:   strings.TrimPrefix(entry.Path, "d."),
			value: &value{kind: kindString, str: entry.Signature},
		})
	}
	return strings.NewReplacer(
		"{{DECLARATIONS}}", declarations.pythonJSON(true),
		"{{NAMESPACES}}", pythonStrings(s.Namespaces()),
		"{{ORIGIN_MS}}", strconv.FormatInt(startedMS, 10),
		"{{REDUCERS}}", strings.TrimSpace(s.reducers),
	).Replace(schema.CodeModePrelude())
}

// GuestBody wraps a script as the body of an async function, so top-level return and await work and a returned value is
// printed. The wrapper adds no line, so line numbers in errors are the script's own.
func GuestBody(script string) string {
	return "(async () => {" + script + "\n})().then(__flValue, __flUncaught);"
}

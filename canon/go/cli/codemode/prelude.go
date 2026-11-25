package codemode

import (
	_ "embed" // the worker prelude template
	"strconv"
	"strings"
)

// preludeTemplate is the JavaScript the worker runs before the script: the checked device API (d), search, the run clock,
// failure handling and fl. Its placeholders are filled from the catalog by Prelude.
//
//go:embed prelude.js
var preludeTemplate string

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
	).Replace(preludeTemplate)
}

// GuestBody wraps a script as the body of an async function, so top-level return and await work and a returned value is
// printed. The wrapper adds no line, so line numbers in errors are the script's own.
func GuestBody(script string) string {
	return "(async () => {" + script + "\n})().then(__flValue, __flUncaught);"
}

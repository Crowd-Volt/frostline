package argparse

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"

	"frostline/schema"
)

// Print is the answer a front gives a usage error: its JSON object on stdout, or its lines on stderr. It returns the exit status.
func (e *UsageError) Print(stdout, stderr io.Writer, asJSON, color bool) int {
	if asJSON {
		_, _ = fmt.Fprint(stdout, e.JSON())
	} else {
		_, _ = fmt.Fprint(stderr, e.Human(color, true))
	}
	return e.ExitCode()
}

// Answer judges argv against the catalog for a command the front answers itself, without the core: a usage error is printed and
// --help is printed, and handled says so (with the exit status). Any other call goes on, to be answered by the front.
func Answer(catalog *schema.Catalog, argv []string, options Options, stdout, stderr io.Writer, color bool) (code int, handled bool) {
	parsed, err := Parse(catalog, argv, options)
	var usage *UsageError
	switch {
	case errors.As(err, &usage):
		return usage.Print(stdout, stderr, parsed.JSON, color), true
	case err == nil && parsed.Help != "":
		_, _ = fmt.Fprint(stdout, parsed.Help)
		return 0, true
	}
	return 0, false
}

// AnswerVersion is Answer for `version`, which the front answers whole: it also says whether --licence was asked. Another
// command is not judged here.
func AnswerVersion(catalog *schema.Catalog, command string, argv []string, options Options, stdout, stderr io.Writer, color bool) (licence bool, code int, handled bool) {
	if command != "version" {
		return false, 0, false
	}
	if code, handled = Answer(catalog, argv, options, stdout, stderr, color); handled {
		return false, code, true
	}
	parsed, err := Parse(catalog, argv, options)
	if err == nil {
		_ = json.Unmarshal(parsed.Args["licence"], &licence) // absent or null: not asked
	}
	return licence, 0, false
}

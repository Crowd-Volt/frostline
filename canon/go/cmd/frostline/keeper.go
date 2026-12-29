package main

import (
	"encoding/json"
	"fmt"
	"os"
	"strings"

	"frostline/cli/frontdocs"
)

var helpRequested = frontdocs.HelpRequested

func (app *frontend) printResult(jsonMode bool, result any, human string) int {
	var err error
	if jsonMode {
		enc := json.NewEncoder(app.stdout)
		enc.SetEscapeHTML(false) // a link is copied out of the answer as it stands: \u0026 for its & leads nowhere
		err = enc.Encode(result)
	} else {
		_, err = fmt.Fprintln(app.stdout, human)
	}
	if err != nil {
		return writeFailure(app.stderr, err)
	}
	return 0
}

// pythonRepr quotes a string as Python's repr does for the plain values a flag holds.
func pythonRepr(text string) string {
	if strings.Contains(text, "'") && !strings.Contains(text, `"`) {
		return `"` + text + `"`
	}
	return "'" + strings.ReplaceAll(strings.ReplaceAll(text, `\`, `\\`), "'", `\'`) + "'"
}

// self is the front's own executable, which session teardown and the keeper run.
func (app *frontend) self() string {
	if app.executable != "" {
		return app.executable
	}
	return selfExecutable()
}

func selfExecutable() string {
	if path, err := os.Executable(); err == nil {
		return path
	}
	return "/usr/local/bin/frostline"
}

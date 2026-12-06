package main

import (
	"encoding/json"
	"fmt"
	"os"
	"strings"
)

// helpRequested is frostline_cliux.help_requested: any help flag before "--".
func helpRequested(args []string) bool {
	for _, arg := range args {
		if arg == "--" {
			return false
		}
		if arg == "-h" || arg == "--help" {
			return true
		}
	}
	return false
}

func (app *frontend) printResult(jsonMode bool, result any, human string) int {
	if jsonMode {
		if err := json.NewEncoder(app.stdout).Encode(result); err != nil {
			return writeFailure(app.stderr, err)
		}
		return 0
	}
	_, _ = fmt.Fprintln(app.stdout, human)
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

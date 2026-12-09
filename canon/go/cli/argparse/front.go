package argparse

import "strings"

// Terminal is the options a front parses with: the terminal's width, JSON as JSONOutput says, and colour (help in bold and
// dim) on a terminal without NO_COLOR.
func Terminal(columns int, stdoutTTY bool, getenv func(string) string) Options {
	return Options{Columns: columns, JSON: JSONOutput(stdoutTTY, getenv("FROSTLINE_OUTPUT")), Color: stdoutTTY && getenv("NO_COLOR") == ""}
}

// JSONOutput reports whether a front answers in JSON: as FROSTLINE_OUTPUT (mode) says, else whenever stdout is not a terminal.
func JSONOutput(stdoutTTY bool, mode string) bool {
	switch strings.ToLower(mode) {
	case "json":
		return true
	case "human", "plain":
		return false
	default:
		return !stdoutTTY
	}
}

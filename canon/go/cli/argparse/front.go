package argparse

import "strings"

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

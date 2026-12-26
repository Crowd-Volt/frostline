package argparse

import (
	"slices"
	"strings"
)

// Terminal is the options a front parses with: the terminal's width, JSON as JSONOutput says, and colour (help in bold and
// dim) on a terminal without NO_COLOR.
func Terminal(columns int, stdoutTTY bool, getenv func(string) string) Options {
	mode := getenv("FROSTLINE_OUTPUT")
	return Options{Columns: columns, JSON: JSONOutput(stdoutTTY, mode), JSONSet: JSONOutput(true, mode), Color: stdoutTTY && getenv("NO_COLOR") == ""}
}

// AskedJSON reports JSON asked for by name: --json before any --, or FROSTLINE_OUTPUT=json. A short answer (version) is text
// unless asked, even off a terminal: agents read it, and its JSON carries the whole source offer.
func (o Options) AskedJSON(argv []string) bool {
	at, dashes := slices.Index(argv, "--json"), slices.Index(argv, "--")
	return o.JSONSet || at >= 0 && (dashes < 0 || at < dashes)
}

// AskedVerbose reports whether the call asks for every field of its answer (--verbose, -v).
func AskedVerbose(argv []string) bool {
	if dashes := slices.Index(argv, "--"); dashes >= 0 {
		argv = argv[:dashes]
	}
	return slices.Contains(argv, "--verbose") || slices.Contains(argv, "-v")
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

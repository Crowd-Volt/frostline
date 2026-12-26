package logs

import (
	"regexp"
	"strings"
)

// Filter is the test of a script's `grep`: the line holds the text. Agents write the pattern that --grep takes, so a text with "|" or ".*"
// in it is that pattern too (Compile); one that is no pattern is only a text. A text without them stays only a text: "save (3)" and
// "[App] ready" mean themselves.
func Filter(grep string) func(line string) bool {
	holds := func(line string) bool { return strings.Contains(line, grep) }
	if !strings.Contains(grep, "|") && !strings.Contains(grep, ".*") {
		return holds
	}
	rx, err := regexp.Compile(grep)
	if err != nil || rx.MatchString("") { // "a|" matches every line: nobody asked for that
		return holds
	}
	return func(line string) bool { return holds(line) || rx.MatchString(line) }
}

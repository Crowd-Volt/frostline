// Package waitcond reads `wait --for` one way: the core's wait verb runs what Parse reads, and serve's token policy judges what
// Parse reads, so a spelling the core accepts (an alias, a `cond:arg` form) is never judged by its first word alone.
package waitcond

import (
	"strings"

	"frostline/domain/observe"
)

// Conditions are the conditions wait knows, in the order its refusals name them.
var Conditions = []string{"first-ui", "ready", "device-gone", "cache-ready", "background-idle", "quiet", "run-done", "file"} //nolint:gochecknoglobals // a constant table

var aliases = map[string]string{"home": "ready", "up": "ready", "down": "device-gone", "gone": "device-gone", "cache": "cache-ready", //nolint:gochecknoglobals // a constant table
	"idle": "background-idle", "job": "run-done", "run": "run-done", "first-frame": "first-ui"}

var aliasNames = []string{"home", "up", "down", "gone", "cache", "idle", "job", "run", "first-frame"} //nolint:gochecknoglobals // a constant table

// Parse is frostline_wait.parse: the condition (an alias resolved to its condition) and its argument; err is the refusal of how
// wait was called, "" when the words name a condition.
func Parse(words []string) (cond, arg string, hasArg bool, err string) {
	if len(words) == 0 {
		return "", "", false, "wait --for needs a condition: " + strings.Join(Conditions, ", ")
	}
	cond = words[0]
	if len(words) > 1 {
		arg, hasArg = words[1], true
	}
	if before, after, found := strings.Cut(cond, ":"); found && !hasArg {
		cond, arg, hasArg = before, after, true
	}
	if to, ok := aliases[cond]; ok {
		cond = to
	}
	if !contains(Conditions, cond) {
		hint := ""
		if near := observe.CloseMatches(cond, append(append([]string{}, Conditions...), aliasNames...), 1, 0.6); len(near) > 0 {
			hint = " (did you mean " + near[0] + "?)"
		}
		return "", "", false, "no condition " + pyRepr(cond) + hint + "; conditions: " + strings.Join(Conditions, ", ")
	}
	needs := map[string]string{"run-done": "NAME", "file": "PATH"}
	if name, ok := needs[cond]; ok && (!hasArg || arg == "") {
		return "", "", false, "wait --for " + cond + " needs " + name + ": frostline wait --for " + cond + " " + name
	}
	if _, ok := needs[cond]; !ok && hasArg && arg != "" {
		return "", "", false, "wait --for " + cond + " takes no argument (got " + pyRepr(arg) + ")"
	}
	if len(words) > 2 {
		return "", "", false, "wait --for takes one condition (got " + strings.Join(words, " ") + ")"
	}
	return cond, arg, hasArg && arg != "", ""
}

func contains(list []string, s string) bool {
	for _, x := range list {
		if x == s {
			return true
		}
	}
	return false
}

// pyRepr is repr() of a str.
func pyRepr(s string) string {
	if strings.Contains(s, "'") && !strings.Contains(s, `"`) {
		return `"` + s + `"`
	}
	return "'" + strings.ReplaceAll(strings.ReplaceAll(s, `\`, `\\`), "'", `\'`) + "'"
}

package codemode

import (
	"encoding/json"
	"regexp"
	"slices"
	"strings"
	"unicode/utf8"

	"frostline/schema"
)

var (
	helperMember = regexp.MustCompile(`^  (\w+)[<(]`)
	literalAlias = regexp.MustCompile(`^type (\w+) = (?:"|\d)`)
)

// MethodPaths lists the documented device methods: tap, motion.stop, ...
func (s *Surface) MethodPaths() []string {
	documented := s.documented()
	paths := make([]string, 0, len(documented))
	for _, m := range documented {
		paths = append(paths, m.key)
	}
	return paths
}

// HelperNames lists the members of fl.
func (s *Surface) HelperNames() []string {
	var names []string
	inside := false
	for _, line := range s.contract.strings("reducers") {
		switch {
		case line == helpersOpen:
			inside = true
		case inside && strings.HasPrefix(line, "}"):
			inside = false
		case inside:
			if match := helperMember.FindStringSubmatch(line); match != nil {
				names = append(names, match[1])
			}
		}
	}
	return names
}

// LiteralTypes are the named types that are unions of literals.
func (s *Surface) LiteralTypes() []string {
	var names []string
	for _, m := range s.catalog.get("types").members {
		if len(m.value.items) > 0 && !slices.ContainsFunc(m.value.items, func(item *value) bool {
			return item.kind != kindString || !strings.HasPrefix(item.str, `"`) && strings.Trim(item.str, "0123456789") != ""
		}) {
			names = append(names, m.key)
		}
	}
	for _, line := range s.catalog.strings("replies") {
		if match := literalAlias.FindStringSubmatch(line); match != nil {
			names = append(names, match[1])
		}
	}
	return append(names, deviceNameType)
}

// signature is the typed signature of one documented device method, as the worker's own refusal prints it, or "".
func (s *Surface) signature(path string) string {
	for _, m := range s.documented() {
		if m.key == path {
			return declaration(m.key, m.value, "d.")
		}
	}
	return ""
}

// Meant is the call a wrong name most likely meant and that method's typed signature, as the worker's own refusal
// suggests them: namespace "" is d, "fl" the helpers (which have no signature), any other one of d's namespaces. Both
// are "" when nothing is near.
func (s *Surface) Meant(namespace, name string) (call, accepted string) {
	if namespace == "fl" {
		if near := nearestNames(name, s.HelperNames()); len(near) > 0 {
			return "fl." + near[0], ""
		}
		return "", ""
	}
	prefix := ""
	if namespace != "" {
		prefix = namespace + "."
	}
	if m, ok := s.methods.lookup(prefix + name); ok && m.text("custom") == "machine" {
		if tool := m.text("tool"); tool != "" {
			return "MCP tool " + tool + " (runs on your machine, not in a script)", ""
		}
	}
	if now := renamed("code_mode", prefix+name); strings.HasPrefix(now, "frostline ") {
		return now, "" // removed from Code Mode; the CLI command does its job
	} else if now != "" {
		return "d." + now, s.signature(now)
	}
	wanted := simplified(name)
	if namespace == "" {
		for _, guess := range s.catalog.get("guesses").items {
			if len(guess.items) == 3 && slices.Contains(strings.Fields(guess.items[0].str), wanted) {
				return guess.items[1].str, s.signature(guess.items[2].str)
			}
		}
	}
	var scope []string
	for _, path := range s.MethodPaths() {
		if strings.HasPrefix(path, prefix) {
			scope = append(scope, path)
		}
	}
	near := nearestNames(name, scope)
	if len(near) == 0 {
		return "", ""
	}
	accepted = s.signature(near[0])
	for i := range near {
		near[i] = "d." + near[i]
	}
	return strings.Join(near, " or "), accepted
}

func simplified(name string) string {
	return strings.NewReplacer("-", "", "_", "").Replace(strings.ToLower(name))
}

// nearestNames are the paths (at most three) whose last name is spelled nearest to name, if any is near enough.
func nearestNames(name string, paths []string) []string {
	wanted := simplified(name)
	allowed := max(2, len(wanted)/3)
	if len(wanted) < 4 {
		allowed = 1
	}
	var near []string
	best := allowed + 1
	for _, path := range paths {
		last := path[strings.LastIndex(path, ".")+1:]
		switch score := Distance(wanted, strings.ToLower(last)); {
		case score < best:
			best, near = score, []string{path}
		case score == best && best <= allowed && len(near) < 3:
			near = append(near, path)
		}
	}
	return near
}

// Nearest is the candidate a mistyped name most likely meant, or "".
func Nearest(name string, candidates []string) string {
	best, score := "", max(1, utf8.RuneCountInString(name)/3)+1
	for _, candidate := range candidates {
		if d := Distance(name, candidate); d < score {
			best, score = candidate, d
		}
	}
	return best
}

// Distance is the Levenshtein distance between two ASCII names.
func Distance(a, b string) int {
	row := make([]int, len(b)+1)
	for i := range row {
		row[i] = i
	}
	for i := 1; i <= len(a); i++ {
		previous := row[0]
		row[0] = i
		for j := 1; j <= len(b); j++ {
			current, substitute := row[j], previous
			if a[i-1] != b[j-1] {
				substitute++
			}
			row[j] = min(row[j]+1, row[j-1]+1, substitute)
			previous = current
		}
	}
	return row[len(b)]
}

// renamed is what removed_verbs.json's section says does the job of an old name, or "".
func renamed(section, name string) string {
	var tables map[string]json.RawMessage
	var names map[string]*string
	if json.Unmarshal(schema.RemovedNames(), &tables) != nil || json.Unmarshal(tables[section], &names) != nil || names[name] == nil {
		return ""
	}
	return *names[name]
}

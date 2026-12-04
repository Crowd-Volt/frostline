package codemode

import (
	"encoding/json"
	"strconv"
	"strings"

	"frostline/schema"
)

// Prelude renders the worker prelude. startedMS is the run's start in Unix milliseconds, the origin of the script's clock.
func (s *Surface) Prelude(startedMS int64) string {
	declarations := &value{kind: kindObject}
	for _, entry := range s.Entries() {
		declarations.members = append(declarations.members, member{
			key:   strings.TrimPrefix(entry.Path, "d."),
			value: &value{kind: kindString, str: entry.Signature},
		})
	}
	machine := &value{kind: kindObject}
	for _, m := range s.documented() { // a method the catalog marks `tool` is run by that MCP tool, on the agent's machine
		if tool := m.value.text("tool"); tool != "" {
			machine.members = append(machine.members, member{key: m.key, value: &value{kind: kindString, str: tool}})
		}
	}
	var fanout []string
	for _, m := range s.documented() { // a method the catalog marks fanout runs on every member of a group (d.all)
		if flag := m.value.get("fanout"); flag.kind == kindBool && flag.boolean {
			fanout = append(fanout, m.key)
		}
	}
	return strings.NewReplacer(
		"{{DECLARATIONS}}", declarations.pythonJSON(true),
		"{{MACHINE}}", machine.pythonJSON(true),
		"{{FANOUT}}", pythonStrings(fanout),
		"{{MEANT}}", s.catalog.get("guesses").pythonJSON(true),
		"{{NAMESPACES}}", pythonStrings(s.Namespaces()),
		"{{RENAMED}}", renamedNames("code_mode"),
		"{{FLRENAMED}}", renamedNames("fl"),
		"{{ORIGIN_MS}}", strconv.FormatInt(startedMS, 10),
		"{{REDUCERS}}", strings.TrimSpace(s.reducers),
	).Replace(schema.CodeModePrelude())
}

// GuestBody wraps a script as the body of an async function, so top-level return and await work and a returned value is
// printed. The wrapper adds no line, so line numbers in errors are the script's own.
func GuestBody(script string) string {
	return "(async () => {" + script + "\n})().then(__flValue, __flUncaught);"
}

// renamedNames is one table of removed_verbs.json (code_mode or fl) as a JavaScript object: an old name and what does its job
// now, or null.
func renamedNames(section string) string {
	var tables map[string]json.RawMessage
	var names map[string]*string
	if err := json.Unmarshal(schema.RemovedNames(), &tables); err != nil || json.Unmarshal(tables[section], &names) != nil || names == nil {
		return "{}"
	}
	out, err := json.Marshal(names)
	if err != nil {
		return "{}"
	}
	return string(out)
}

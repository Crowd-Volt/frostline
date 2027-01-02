package nextstep

import (
	"bytes"
	"encoding/json"
	"regexp"
	"slices"
)

const jsonText = `"(?:[^"\\]|\\.)*"`

//nolint:gochecknoglobals // compiled once
var (
	// jsonStep is a member of an answer that holds a command, jsonSteps one that holds a list of them.
	jsonStep  = regexp.MustCompile(`"(?:next|[a-z_]+_next)":\s*(` + jsonText + `)`)
	jsonSteps = regexp.MustCompile(`"(?:or|[a-z_]+_or|next_options)":\s*(\[\s*` + jsonText + `(?:\s*,\s*` + jsonText + `)*\s*\])`)
	// lineStep is a command at the end of a line for a person, behind the word that says it is one. A terminal's colours may stand around both.
	lineStep = regexp.MustCompile(`(?:^|[\s.m])(?:Next|Or|Run|Command):?(?:\x1b\[[0-9;]*m)*\s+(?:\x1b\[[0-9;]*m)*([^\x1b\s](?:[^\x1b]*[^\x1b\s])?)(?:\x1b\[[0-9;]*m)*\s*$`)
)

// InAnswer is one line of a written answer with change applied to each command in it: a JSON object's members, or a line that shows a step to a
// person. Everything else in the line stays as it is, letter by letter.
func InAnswer(line []byte, change func(command string) string) []byte {
	start := bytes.TrimLeft(line, " \t")
	if len(start) == 0 {
		return line
	}
	if start[0] != '{' && start[0] != '"' {
		return replaceGroup(lineStep, line, func(command []byte) []byte { return []byte(change(string(command))) })
	}
	line = replaceGroup(jsonStep, line, func(raw []byte) []byte {
		var step string
		if json.Unmarshal(raw, &step) != nil || change(step) == step {
			return raw
		}
		return jsonOf(raw, change(step))
	})
	return replaceGroup(jsonSteps, line, func(raw []byte) []byte {
		var steps []string
		if json.Unmarshal(raw, &steps) != nil {
			return raw
		}
		changed := slices.Clone(steps)
		for i := range changed {
			changed[i] = change(changed[i])
		}
		if slices.Equal(steps, changed) {
			return raw
		}
		return jsonOf(raw, changed)
	})
}

// jsonOf is v as JSON, with the letters of a shell as they are; raw where that fails.
func jsonOf(raw []byte, v any) []byte {
	var out bytes.Buffer
	enc := json.NewEncoder(&out)
	enc.SetEscapeHTML(false)
	if enc.Encode(v) != nil {
		return raw
	}
	return bytes.TrimSpace(out.Bytes())
}

// replaceGroup puts what change gives in the place of the pattern's first group, wherever the pattern stands.
func replaceGroup(pattern *regexp.Regexp, text []byte, change func([]byte) []byte) []byte {
	found := pattern.FindAllSubmatchIndex(text, -1)
	if found == nil {
		return text
	}
	var out []byte
	last := 0
	for _, at := range found {
		out = append(append(out, text[last:at[2]]...), change(text[at[2]:at[3]])...)
		last = at[3]
	}
	return append(out, text[last:]...)
}

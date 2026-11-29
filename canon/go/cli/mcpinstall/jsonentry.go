package mcpinstall

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"reflect"
	"slices"
	"strings"
)

// The JSON formats, Claude Code's .claude.json and Cursor's mcp.json, both keep servers under "mcpServers". Only the bytes
// of the one entry are touched: everything else in the file (Claude Code keeps its whole state there) stays as it was.
const serversKey = "mcpServers"

// transportKeys are the keys of a server entry that say how to reach it. They are this command's to set; any other key of
// an existing entry (a timeout, a disabled flag) is the user's and is kept.
var transportKeys = []string{"type", "command", "args", "env", "envFile", "cwd", "url", "headers", "headersHelper", "oauth"}

// member is one "key": value of a JSON object, at byte offsets in the file.
type member struct {
	key        string
	start, end int // of the value
}

// members reads the object that starts at data[at:] and returns its members and the offset of its closing brace. data is
// valid JSON.
func members(data []byte, at int) ([]member, int, error) {
	dec := json.NewDecoder(bytes.NewReader(data[at:]))
	if open, err := dec.Token(); err != nil || open != json.Delim('{') {
		return nil, 0, errors.New("is not a JSON object")
	}
	var found []member
	for dec.More() {
		token, err := dec.Token()
		key, isKey := token.(string)
		if err != nil || !isKey {
			return nil, 0, errors.New("cannot be read")
		}
		var value json.RawMessage
		if err = dec.Decode(&value); err != nil {
			return nil, 0, fmt.Errorf("cannot be read: %w", err)
		}
		end := at + int(dec.InputOffset())
		found = append(found, member{key: key, start: end - len(value), end: end})
	}
	if _, err := dec.Token(); err != nil {
		return nil, 0, fmt.Errorf("cannot be read: %w", err)
	}
	return found, at + int(dec.InputOffset()) - 1, nil
}

// only is the one member named key, or nil. A key written twice has no single meaning, so nothing is changed.
func only(found []member, key string) (*member, error) {
	var hit *member
	for i := range found {
		if found[i].key == key {
			if hit != nil {
				return nil, fmt.Errorf("has the key %q twice", key)
			}
			hit = &found[i]
		}
	}
	return hit, nil
}

// editJSON returns data with the server entry set under mcpServers, with the entry's old and new text for the diff. An
// entry that already says the same is left byte for byte.
func editJSON(data []byte, want *entry) (change, error) {
	if len(bytes.TrimSpace(data)) == 0 {
		data = []byte("{}\n")
	}
	if !json.Valid(data) {
		return change{}, errors.New("is not plain JSON (comments or a trailing comma?)")
	}
	unit := indentUnit(data)
	// What this adds ends its lines as the file does. A JSON string holds no raw newline, so only line ends change.
	lineEnds := func(text string) []byte {
		if bytes.Contains(data, []byte("\r\n")) {
			text = strings.ReplaceAll(text, "\n", "\r\n")
		}
		return []byte(text)
	}
	top, topEnd, err := members(data, len(data)-len(bytes.TrimLeft(data, " \t\r\n")))
	if err != nil {
		return change{}, err
	}
	servers, err := only(top, serversKey)
	if err != nil {
		return change{}, err
	}
	if servers == nil {
		text, renderErr := renderJSON(want, nil, unit+unit, unit)
		if renderErr != nil {
			return change{}, renderErr
		}
		object := "{\n" + unit + unit + quoteJSON(serverName) + ": " + text + "\n" + unit + "}"
		member := lineEnds(newMember(len(top) == 0, quoteJSON(serversKey)+": "+object, unit, ""))
		return change{data: appendMember(data, topEnd, member), added: text}, nil
	}
	inner, innerEnd, err := members(data, servers.start)
	if err != nil {
		return change{}, fmt.Errorf("has a %q that %w", serversKey, err)
	}
	old, err := only(inner, serverName)
	if err != nil {
		return change{}, err
	}
	if old == nil {
		text, renderErr := renderJSON(want, nil, unit+unit, unit)
		if renderErr != nil {
			return change{}, renderErr
		}
		member := lineEnds(newMember(len(inner) == 0, quoteJSON(serverName)+": "+text, unit+unit, unit))
		return change{data: appendMember(data, innerEnd, member), added: text}, nil
	}
	before := data[old.start:old.end]
	var fields map[string]json.RawMessage
	if json.Unmarshal(before, &fields) != nil {
		fields = nil // not an object: replaced whole
	}
	kept := map[string]json.RawMessage{}
	for key, value := range fields {
		if !slices.Contains(transportKeys, key) {
			kept[key] = value
		}
	}
	text, err := renderJSON(want, kept, unit+unit, unit)
	if err != nil {
		return change{}, err
	}
	if sameEntry(before, []byte(text)) {
		return change{data: data, unchanged: true}, nil
	}
	out := slices.Concat(data[:old.start], lineEnds(text), data[old.end:])
	return change{data: out, removed: hideJSON(before, unit+unit, unit), added: text}, nil
}

// sameEntry compares two entries by what they say. An empty env (Claude Code writes one) is the same as none.
func sameEntry(a, b []byte) bool {
	read := func(raw []byte) any {
		dec := json.NewDecoder(bytes.NewReader(raw))
		dec.UseNumber()
		var value any
		if dec.Decode(&value) != nil {
			return nil
		}
		if object, ok := value.(map[string]any); ok {
			if env, isObject := object["env"].(map[string]any); isObject && len(env) == 0 {
				delete(object, "env")
			}
		}
		return value
	}
	return reflect.DeepEqual(read(a), read(b))
}

// newMember is what goes before an object's closing brace to add a member to it. indent is the new member's, closing the
// brace's.
func newMember(empty bool, text, indent, closing string) string {
	comma := ","
	if empty {
		comma = ""
	}
	return comma + "\n" + indent + text + "\n" + closing
}

// appendMember puts a new member before the closing brace at end.
func appendMember(data []byte, end int, member []byte) []byte {
	return slices.Concat(slices.Clip(bytes.TrimRight(data[:end], " \t\r\n")), member, data[end:])
}

// renderJSON is the entry's text, to stand at indent: type, command, args and env first, then the kept keys by name.
func renderJSON(want *entry, kept map[string]json.RawMessage, indent, unit string) (string, error) {
	var out bytes.Buffer
	out.WriteString("{")
	add := func(key string, value any) error {
		encoded, err := marshalIndent(value, indent+unit, unit)
		if err != nil {
			return err
		}
		if out.Len() > 1 {
			out.WriteString(",")
		}
		out.WriteString("\n" + indent + unit + quoteJSON(key) + ": " + encoded)
		return nil
	}
	errs := []error{add("type", "stdio"), add("command", want.command), add("args", want.args)}
	if len(want.env) > 0 {
		errs = append(errs, add("env", want.env))
	}
	for _, key := range slices.Sorted(maps.Keys(kept)) {
		errs = append(errs, add(key, kept[key]))
	}
	if err := errors.Join(errs...); err != nil {
		return "", err
	}
	out.WriteString("\n" + indent + "}")
	return out.String(), nil
}

func marshalIndent(value any, prefix, unit string) (string, error) {
	var out bytes.Buffer
	enc := json.NewEncoder(&out)
	enc.SetEscapeHTML(false)
	enc.SetIndent(prefix, unit)
	if err := enc.Encode(value); err != nil {
		return "", fmt.Errorf("write the entry: %w", err)
	}
	return strings.TrimSuffix(out.String(), "\n"), nil
}

func quoteJSON(s string) string {
	text, err := marshalIndent(s, "", "")
	if err != nil {
		return `""` // a string always encodes
	}
	return text
}

// indentUnit is the indentation of the file's first indented line, else two spaces.
func indentUnit(data []byte) string {
	for line := range bytes.Lines(data) {
		trimmed := bytes.TrimLeft(line, " \t")
		if n := len(line) - len(trimmed); n > 0 && len(bytes.TrimSpace(trimmed)) > 0 {
			return string(line[:n])
		}
	}
	return "  "
}

// hideJSON is an old entry for the diff. It was written by someone else and may hold keys, and a diff ends up in terminals
// and agent transcripts: only the command line and the user's own settings are shown.
func hideJSON(raw []byte, indent, unit string) string {
	var fields map[string]any
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	if dec.Decode(&fields) != nil {
		return `"` + hidden + `"`
	}
	for key, value := range fields {
		switch key {
		case "env", "headers":
			if object, ok := value.(map[string]any); ok {
				for name := range object {
					if name != configEnv {
						object[name] = hidden
					}
				}
				continue
			}
			fields[key] = hidden
		case "url", "oauth", "headersHelper":
			fields[key] = hidden
		}
	}
	text, err := marshalIndent(fields, indent, unit)
	if err != nil {
		return `"` + hidden + `"`
	}
	return text
}

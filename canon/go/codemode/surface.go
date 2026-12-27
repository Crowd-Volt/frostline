// Package codemode renders the Code Mode surface from the verb catalog: the device declarations, the search corpus,
// the TypeScript declarations (fl.d.ts) and the worker prelude. The MCP server and the broker read it from here.
package codemode

import (
	"errors"
	"fmt"
	"slices"
	"strings"

	"frostline/schema"
)

// Capability is a core capability that enables optional device methods (for example network-tape).
type Capability string

// Surface is the Code Mode contract of one kit.
type Surface struct {
	contract     *value // verbs.json code_mode
	catalog      *value // code_mode.surface
	methods      *value
	devices      *[]string // the caller's, when they were listed (WithDevices)
	reducers     string    // fl.js
	capabilities []Capability
}

// Entry is one documented device method, as search and the MCP tool description list it.
type Entry struct {
	Path        string `json:"path"`
	Description string `json:"description"`
	Signature   string `json:"signature"`
	Group       string `json:"group,omitempty"`
	Types       string `json:"types,omitempty"` // in a search reply: the declarations of the types the query named
}

var errContract = errors.New("the code mode contract is incomplete")

// Load reads the generated contract for a kit with the given core capabilities.
func Load(capabilities []Capability) (*Surface, error) {
	return load(schema.CodeModeContract(), schema.CodeModeReducers(), capabilities)
}

func load(contract []byte, reducers string, capabilities []Capability) (*Surface, error) {
	root, err := decodeOrdered(contract)
	if err != nil {
		return nil, err
	}
	catalog := root.get("surface")
	methods := catalog.get("methods")
	if methods.kind != kindObject || !catalog.has("namespaces") || !catalog.has("types") {
		return nil, errContract
	}
	return &Surface{contract: root, catalog: catalog, methods: methods, reducers: reducers, capabilities: slices.Clone(capabilities)}, nil
}

// Namespaces lists the device namespaces (d.frame, d.state, ...) in catalog order.
func (s *Surface) Namespaces() []string {
	namespaces := s.catalog.get("namespaces")
	result := make([]string, 0, len(namespaces.members))
	for _, m := range namespaces.members {
		result = append(result, m.key)
	}
	return result
}

func (s *Surface) namespaceDescription(name string) string {
	return s.catalog.get("namespaces").text(name)
}

// documented is documented_methods: every script-callable method whose capability, if any, the kit's core declares.
// Methods marked custom:"machine" (like net.forward) run as MCP tools on the agent's machine, not in a script,
// so they are omitted from fl.d.ts and agent-api.md to avoid tricking agents into calling them in scripts.
func (s *Surface) documented() []member {
	result := make([]member, 0, len(s.methods.members))
	for _, m := range s.methods.members {
		if m.value.text("custom") == "machine" {
			continue
		}
		capability, gated := m.value.lookup("capability")
		if !gated || slices.Contains(s.capabilities, Capability(capability.str)) {
			result = append(result, m)
		}
	}
	return result
}

// typescript renders a catalog shape as a TypeScript type.
func typescript(shape *value) string {
	switch shape.kind {
	case kindArray:
		parts := make([]string, 0, len(shape.items))
		for _, item := range shape.items {
			parts = append(parts, typescript(item))
		}
		return strings.Join(parts, " | ")
	case kindObject:
		if len(shape.members) == 0 {
			return "Record<string, never>"
		}
		parts := make([]string, 0, len(shape.members))
		for _, m := range shape.members {
			parts = append(parts, m.key+": "+typescript(m.value))
		}
		return "{ " + strings.Join(parts, "; ") + " }"
	case kindString:
		if shape.str == "integer" {
			return "number"
		}
		return shape.str
	case kindNull, kindBool, kindNumber:
		return shape.pythonJSON(true)
	}
	return ""
}

// declaration renders one method's signature.
func declaration(path string, method *value, prefix string) string {
	args := method.get("args")
	params := ""
	if leading := method.text("leading"); leading != "" {
		options := &value{kind: kindObject}
		for _, m := range args.members {
			if m.key != leading {
				options.members = append(options.members, m)
			}
		}
		params = leading + ": " + typescript(args.get(leading)) + ", options?: " + typescript(options)
	} else if truthy(args) {
		optional := ""
		if flag := method.get("optional"); flag.kind == kindBool && flag.boolean {
			optional = "?"
		}
		params = "options" + optional + ": " + typescript(args)
	}
	return fmt.Sprintf("%s%s(%s): %s", prefix, path, params, method.text("reply"))
}

// description is the method's documentation followed by one line per example, a script line as the catalog writes it.
func description(method *value) string {
	lines := []string{method.text("description")}
	for _, example := range method.get("examples").items {
		lines = append(lines, "Example: "+example.str)
	}
	return strings.Join(lines, "\n")
}

// truthy is Python truthiness for the JSON values examples hold.
func truthy(v *value) bool {
	switch v.kind {
	case kindNull:
		return false
	case kindBool:
		return v.boolean
	case kindNumber:
		return strings.Trim(v.str, "0.-+eE") != ""
	case kindString:
		return v.str != ""
	case kindArray:
		return len(v.items) > 0
	case kindObject:
		return len(v.members) > 0
	}
	return false
}

// Entries lists the documented device methods in catalog order.
func (s *Surface) Entries() []Entry {
	documented := s.documented()
	result := make([]Entry, 0, len(documented))
	for _, m := range documented {
		result = append(result, entryOf(m))
	}
	return result
}

func entryOf(m member) Entry {
	return Entry{
		Path:        "d." + m.key,
		Description: description(m.value),
		Signature:   declaration(m.key, m.value, "d."),
		Group:       m.value.text("group"),
	}
}

// ExecuteDescription is the MCP execute tool's description.
func (s *Surface) ExecuteDescription() string {
	available := s.Entries()
	lines := []string{
		"Run a contained JavaScript or TypeScript check. Device calls finish synchronously.",
		s.catalog.text("saved_check_lifecycle"),
		"Core device methods (search declares every option):",
	}
	for _, entry := range available {
		if strings.Count(entry.Path, ".") == 1 && entry.Group != "advanced" { // an advanced one is named on the last line only
			lines = append(lines, Brief(entry.Signature, briefMembers))
		}
	}
	lines = append(lines, s.catalog.text("several_devices"), s.catalog.text("two_builds"),
		`Use search({namespace}) or search("query") in the script, or the MCP search tool:`)
	for _, namespace := range s.Namespaces() {
		count := 0
		for _, entry := range available {
			if strings.HasPrefix(entry.Path, "d."+namespace+".") {
				count++
			}
		}
		lines = append(lines, fmt.Sprintf("d.%s (%d) · %s", namespace, count, s.namespaceDescription(namespace)))
	}
	var advanced []string
	for _, entry := range available {
		if entry.Group == "advanced" {
			advanced = append(advanced, entry.Path)
		}
	}
	if len(advanced) > 0 {
		lines = append(lines, "Advanced device methods: "+strings.Join(advanced, ", "))
	}
	return strings.Join(lines, "\n")
}

// PathOf is the Code Mode path of a catalog path: the words joined by dots, a multiword leaf camelCased
// (`device open-url` is `device.openUrl`, `state push` is `state.push`).
func PathOf(path string) string {
	words := strings.Fields(path)
	for i, word := range words {
		parts := strings.Split(word, "-")
		for j := 1; j < len(parts); j++ {
			if parts[j] != "" {
				parts[j] = strings.ToUpper(parts[j][:1]) + parts[j][1:]
			}
		}
		words[i] = strings.Join(parts, "")
	}
	return strings.Join(words, ".")
}

// briefMembers is how many members of an options object the execute description shows; the rest are counted.
const briefMembers = 4

// Brief shortens each options object of a TypeScript signature to its first KEEP members (and any required one after them),
// then "… N more": the execute description stays small while search and fl.d.ts declare every option.
func Brief(signature string, keep int) string {
	var out strings.Builder
	depth, open := 0, -1
	for i := 0; i < len(signature); i++ {
		switch signature[i] {
		case '{':
			depth++
			if depth == 1 {
				open = i
				continue
			}
		case '}':
			depth--
			if depth == 0 {
				out.WriteString(briefObject(signature[open+1:i], keep))
				open = -1
				continue
			}
		}
		if open < 0 {
			out.WriteByte(signature[i])
		}
	}
	return out.String()
}

// briefObject is one object type's members ("a?: T; b: U", no braces), at most KEEP of them shown.
func briefObject(body string, keep int) string {
	var members []string
	depth, start := 0, 0
	for i := 0; i < len(body); i++ {
		switch body[i] {
		case '{', '(', '[', '<':
			depth++
		case '}', ')', ']', '>':
			depth--
		case ';':
			if depth == 0 {
				members, start = append(members, strings.TrimSpace(body[start:i])), i+1
			}
		}
	}
	members = append(members, strings.TrimSpace(body[start:]))
	shown, hidden := []string{}, 0
	for index, m := range members {
		name, _, _ := strings.Cut(m, ":")
		if index < keep || !strings.HasSuffix(name, "?") { // a member a call must pass is always shown
			shown = append(shown, m)
		} else {
			hidden++
		}
	}
	if hidden > 0 {
		shown = append(shown, fmt.Sprintf("… %d more", hidden))
	}
	return "{ " + strings.Join(shown, "; ") + " }"
}

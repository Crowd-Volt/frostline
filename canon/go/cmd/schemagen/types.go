package main

import (
	"cmp"
	"encoding/json"
	"fmt"
	"maps"
	"slices"
	"strings"
	"unicode"
)

type argument struct {
	Nargs  any
	Name   string
	Type   string
	Action string
}

type verbSource struct {
	Name    string
	Grammar *struct {
		Arguments []argument
	}
	Inherits string
}

func exported(value string) string {
	words := strings.FieldsFunc(value, func(r rune) bool {
		return !unicode.IsLetter(r) && !unicode.IsDigit(r)
	})
	for i, word := range words {
		name := []rune(word)
		name[0] = unicode.ToUpper(name[0])
		words[i] = string(name)
	}
	return strings.Join(words, "")
}

func typeName(name string) string {
	if name == "run -" {
		return "RunStdinArgs"
	}
	prefix := ""
	if strings.HasPrefix(name, "_") {
		prefix = "Internal"
	}
	return prefix + exported(name) + "Args"
}

func fieldType(a argument) string {
	var scalar string
	switch a.Action {
	case "storetrue", "storefalse":
		return "*bool"
	case "orderedarg":
		return "[]LaunchArg"
	}
	switch a.Type {
	case "str", "status_bar_time":
		scalar = "*string"
	case "int", "minutes", "<lambda>":
		scalar = "*int64"
	case "float":
		scalar = "*float64"
	case "coord_or_ref", "dur_syntax", "dur_ms":
		scalar = "*NumberOrText"
	case "_rect_arg":
		scalar = "[]int64"
	default:
		scalar = "json.RawMessage"
	}
	if a.Action == "append" || a.Nargs != nil && a.Nargs != "?" && a.Action != "subparsers" {
		return "[]" + strings.TrimPrefix(scalar, "*")
	}
	return scalar
}

func renderTypes(verbs map[string]json.RawMessage, uncatalogued json.RawMessage) (string, error) {
	sources := make(map[string]verbSource, len(verbs))
	for name, data := range verbs {
		var source verbSource
		if err := json.Unmarshal(data, &source); err != nil {
			return "", err
		}
		sources[name] = source
	}

	// Extra parsers such as exec are in the root grammar because the legacy
	// manifest has no entry for them.
	var extras map[string]struct{ Arguments []argument }
	if err := json.Unmarshal(uncatalogued, &extras); err != nil {
		return "", err
	}
	for name, grammar := range extras {
		sources[name] = verbSource{Name: name, Grammar: &grammar}
	}

	var out strings.Builder
	out.WriteString("import \"encoding/json\"\n")
	names := slices.Sorted(maps.Keys(sources))
	types := make(map[string]string)
	for _, name := range names {
		source := sources[name]
		typeID := typeName(name)
		if previous, exists := types[typeID]; exists {
			return "", fmt.Errorf("argument type collision: %q and %q", previous, name)
		}
		types[typeID] = name
		if source.Grammar == nil && source.Inherits != "" {
			fmt.Fprintf(&out, "type %s = %s\n", typeID, typeName(source.Inherits))
			continue
		}

		fields := make(map[string]string)
		fieldNames := make(map[string]string)
		args := []argument(nil)
		if source.Grammar != nil {
			args = source.Grammar.Arguments
			parent, _, _ := strings.Cut(name, " ")
			// A nested parser starts with its parent's options. A separately
			// dispatched parser, such as test --headless, defines its own.
			if parent != name && !strings.Contains(name, " --") {
				if outer := sources[parent]; outer.Grammar != nil {
					args = append(slices.Clone(outer.Grammar.Arguments), args...)
				}
			}
		}
		for _, a := range args {
			if a.Action == "help" || a.Name == "==SUPPRESS==" {
				continue
			}
			field := exported(a.Name)
			if previous, found := fieldNames[field]; found && previous != a.Name {
				return "", fmt.Errorf("duplicate field %s in %s", field, typeID)
			}
			fieldNames[field] = a.Name
			fields[a.Name] = fieldType(a)
		}
		fmt.Fprintf(&out, "type %s struct {\n", typeID)
		orderedFields := slices.Sorted(maps.Keys(fieldNames))
		slices.SortStableFunc(orderedFields, func(a, b string) int {
			// A slice stores a pointer followed by two scalar words.
			score := func(field string) int {
				if strings.HasPrefix(fields[fieldNames[field]], "*") {
					return 0
				}
				return 1
			}
			return cmp.Compare(score(a), score(b))
		})
		for _, field := range orderedFields {
			key := fieldNames[field]
			fmt.Fprintf(&out, "%s %s `json:\"%s,omitempty\"`\n", field, fields[key], key)
		}
		out.WriteString("}\n")
		fmt.Fprintf(&out, "func (*%s) decodedArgs() {}\n", typeID)
	}

	out.WriteString("func newArgs(verb string) Arguments {\nswitch verb {\n")
	for _, name := range names {
		fmt.Fprintf(&out, "case %q: return new(%s)\n", name, typeName(name))
	}
	out.WriteString("default: return nil\n}\n}\n")
	return out.String(), nil
}

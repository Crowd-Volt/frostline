package codemode

import (
	"errors"
	"fmt"
	"regexp"
	"slices"
	"strings"
	"unicode"
)

// fl.check.d.ts is the surface of fl.d.ts without its prose and with one signature per method, for the pre-run type
// check. Against overloads TypeScript says only that no overload matches and often blames the wrong argument; against one
// signature it names the misspelled option. Each parameter is the union of what the catalog's signatures accept there.

const (
	deviceNameType = "DeviceName"          // session.d.ts declares it for each run
	helpersOpen    = "declare const fl: {" // the reducers' declaration of fl
	helpersType    = "FrostlineHelpers"    // so a wrong fl member is named as one
)

// checkGlobals are what a script can name besides d, fl and search: the worker's console and print, and the two timers it
// defines to say they are unavailable.
var checkGlobals = []string{
	"declare const console: { log(...values: unknown[]): void; info(...values: unknown[]): void; warn(...values: unknown[]): void; " +
		"error(...values: unknown[]): void; debug(...values: unknown[]): void };",
	"declare function print(...values: unknown[]): void;",
	"declare function setTimeout(...values: unknown[]): never;",
	"declare function setInterval(...values: unknown[]): never;",
}

var errSignature = errors.New("the code mode contract has a signature the check declarations cannot merge")

var typedName = regexp.MustCompile(`^(\w+)(\?)?\s*:\s*((?s:.+))$`)

// parameter is one name of a parameter list, or one member of an object type.
type parameter struct {
	name     string
	kind     string
	optional bool
}

// workerAliases are the spellings the worker's prelude renames before a call (its alias() lines), so the check accepts
// them: one signature each, merged with the method's own. fl.d.ts does not teach them.
var workerAliases = map[string][]string{
	"wait": {"label: { for: string; orAfter?: number; gone?: boolean; contains?: boolean; timeout?: number } | " +
		"{ text: string; gone?: boolean; contains?: boolean; timeout?: number }, options?: { or_after?: number }"},
	"type": {"text: string, options?: { field?: string }", "options: { value: string; field?: string; into?: string }"},
	"logs": {"options?: { since_last?: boolean }"},
}

// CheckTypes renders the declarations the pre-run type check reads (testdata/fl.check.d.ts holds the full kit's). It
// leaves DeviceName to the run's session.d.ts.
func (s *Surface) CheckTypes() (string, error) {
	var options []string
	var failure error
	members := func(path, name string, method *value) []string {
		declared, lines, err := checkLines(path, name, method)
		if err != nil {
			failure = errors.Join(failure, fmt.Errorf("d.%s: %w", path, err))
		}
		options = append(options, declared...)
		return lines
	}
	interfaces := s.interfaces(members, members)
	header := []string{
		"// Generated from verbs.json for the pre-run type check: one signature per method. fl.d.ts is the documented surface.",
	}
	text := s.declarations(header, append(options, ""), interfaces, deviceNameType)
	before, helpers, found := strings.Cut(text, "\n"+helpersOpen+"\n")
	body, after, closed := strings.Cut(helpers, "\n};\n")
	if !found || !closed {
		return "", errors.Join(failure, fmt.Errorf("%w: the reducers do not declare fl", errSignature))
	}
	lines := []string{before, "interface " + helpersType + " {", body, "}", "declare const fl: " + helpersType + ";"}
	return strings.Join(append(lines, checkGlobals...), "\n") + "\n" + after, failure
}

// checkLines is one method's option types and interface members. The catalog's "apart" lists the signatures that stay
// their own: merged with the rest they would accept calls neither accepts.
func checkLines(path, name string, method *value) (declared, lines []string, err error) {
	own := declaration(name, method, "")
	primary := own[len(name)+1 : strings.LastIndex(own, "): ")]
	signatures := append([]string{primary}, method.strings("overloads")...)
	apart := method.strings("apart")
	for _, one := range apart {
		if !slices.Contains(signatures, one) {
			return nil, nil, fmt.Errorf("%w: apart signature %q is not one of its signatures", errSignature, one)
		}
	}
	together := slices.DeleteFunc(slices.Clone(signatures), func(one string) bool { return slices.Contains(apart, one) })
	together = append(together, workerAliases[strings.TrimPrefix(path, "group.")]...) // a group shapes a call as d does
	var alias strings.Builder
	for word := range strings.SplitSeq(path, ".") {
		alias.WriteString(capitalized(word))
	}
	declared, merged, err := mergeSignatures(alias.String(), together)
	if err != nil {
		return nil, nil, err
	}
	for _, params := range append(slices.Clone(apart), merged) {
		lines = append(lines, "  "+name+"("+params+"): "+method.text("reply")+";")
	}
	return declared, lines, nil
}

// mergeSignatures is the one parameter list that accepts what any of the signatures accepts, and the option types it
// names. The first argument keeps its distinct shapes; an option bag after it becomes one object type, so a misspelled
// key gets a suggestion.
func mergeSignatures(method string, signatures []string) (declared []string, merged string, err error) {
	lists := make([][]parameter, 0, len(signatures))
	width := 0
	for _, signature := range signatures {
		list, parseErr := parameters(signature)
		if parseErr != nil {
			return nil, "", parseErr
		}
		lists = append(lists, list)
		width = max(width, len(list))
	}
	if width == 0 { // a method without arguments takes the empty options object too
		return nil, "options?: Record<string, never>", nil
	}
	params := make([]string, 0, width)
	optional := false
	for position := range width {
		var present []parameter
		for _, list := range lists {
			if position < len(list) {
				present = append(present, list[position])
			}
		}
		if len(present) == 0 {
			return nil, "", fmt.Errorf("%w: no signature has an argument %d", errSignature, position)
		}
		optional = optional || len(present) < len(lists) || slices.ContainsFunc(present, func(p parameter) bool { return p.optional })
		name := present[0].name
		if position == 0 {
			if named := slices.IndexFunc(present, func(p parameter) bool { return p.name != "options" }); named >= 0 {
				name = present[named].name
			}
		}
		var alternatives []string
		for _, p := range present {
			alternatives = append(alternatives, splitTop(p.kind, '|')...)
		}
		alternatives = distinct(alternatives)
		objects := slices.DeleteFunc(slices.Clone(alternatives), func(kind string) bool { return !isObject(kind) })
		if len(objects) > 0 && (position > 0 || len(objects) == 1) {
			alias := method + "Arguments"
			if position > 0 || name == "options" {
				alias = method + "Options"
			}
			bag := objects[0]
			if len(objects) > 1 {
				if bag, err = mergeObjects(objects); err != nil {
					return nil, "", err
				}
			}
			declared = append(declared, "type "+alias+" = "+bag+";")
			alternatives = append([]string{alias}, slices.DeleteFunc(alternatives, isObject)...)
		}
		mark := ""
		if optional {
			mark = "?"
		}
		params = append(params, name+mark+": "+union(alternatives))
	}
	return declared, strings.Join(params, ", "), nil
}

// mergeObjects is one object type that accepts every key any of the option bags accepts.
func mergeObjects(shapes []string) (string, error) {
	bags := make([][]parameter, 0, len(shapes))
	var names []string
	for _, shape := range shapes {
		members, err := parameters(shape[1 : len(shape)-1])
		if err != nil {
			return "", err
		}
		bags = append(bags, members)
		for _, m := range members {
			names = append(names, m.name)
		}
	}
	var members []string
	for _, name := range distinct(names) {
		optional := false
		var kinds []string
		for _, bag := range bags {
			at := slices.IndexFunc(bag, func(p parameter) bool { return p.name == name })
			if at < 0 {
				optional = true
				continue
			}
			optional = optional || bag[at].optional
			kinds = append(kinds, splitTop(bag[at].kind, '|')...)
		}
		mark := ""
		if optional {
			mark = "?"
		}
		members = append(members, name+mark+": "+union(distinct(kinds)))
	}
	return "{ " + strings.Join(members, "; ") + " }", nil
}

// parameters reads a parameter list, or the body of an object type, as the catalog writes them.
func parameters(text string) ([]parameter, error) {
	separator := byte(',')
	if len(splitTop(text, ';')) > 1 {
		separator = ';'
	}
	parts := splitTop(text, separator)
	result := make([]parameter, 0, len(parts))
	for _, part := range parts {
		match := typedName.FindStringSubmatch(part)
		if match == nil {
			return nil, fmt.Errorf("%w: %q is not a typed name", errSignature, part)
		}
		result = append(result, parameter{name: match[1], optional: match[2] != "", kind: match[3]})
	}
	return result, nil
}

// splitTop splits at the separators outside every bracket (the > of an arrow is not one), dropping empty parts.
func splitTop(text string, separator byte) []string {
	var parts []string
	depth, last := 0, 0
	add := func(end int) {
		if part := strings.TrimSpace(text[last:end]); part != "" {
			parts = append(parts, part)
		}
	}
	for i := range len(text) {
		switch c := text[i]; {
		case c == '{' || c == '(' || c == '[' || c == '<':
			depth++
		case c == '}' || c == ')' || c == ']' || c == '>' && (i == 0 || text[i-1] != '='):
			depth--
		case c == separator && depth == 0:
			add(i)
			last = i + 1
		}
	}
	add(len(text))
	return parts
}

// union joins alternatives; a function type among several needs its parentheses.
func union(kinds []string) string {
	if len(kinds) > 1 {
		kinds = slices.Clone(kinds)
		for i, kind := range kinds {
			if strings.HasPrefix(kind, "(") {
				kinds[i] = "(" + kind + ")"
			}
		}
	}
	return strings.Join(kinds, " | ")
}

func isObject(kind string) bool { return strings.HasPrefix(kind, "{") && strings.HasSuffix(kind, "}") }

// distinct keeps the first of each value, in order.
func distinct(values []string) []string {
	var result []string
	for _, v := range values {
		if !slices.Contains(result, v) {
			result = append(result, v)
		}
	}
	return result
}

func capitalized(word string) string {
	for i, r := range word {
		return string(unicode.ToUpper(r)) + word[i+len(string(r)):]
	}
	return word
}

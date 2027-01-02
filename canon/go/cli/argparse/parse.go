// Package argparse parses the Frostline CLI grammar and renders its diagnostics.
package argparse

import (
	"encoding/json"
	"fmt"
	"regexp"
	"slices"
	"strconv"
	"strings"

	"frostline/domain/lazyre"
	"frostline/domain/nextstep"
	"frostline/schema"
)

// Options selects the display mode and terminal width.
type Options struct {
	Device   string // the phone the call named, for the next step of a usage error
	Columns  int
	JSON     bool
	JSONSet  bool // JSON asked for by name (FROSTLINE_OUTPUT=json), not by stdout being no terminal
	Advanced bool
	Color    bool // help in bold and dim: stdout is a terminal and NO_COLOR is unset
}

// Result holds the selected command, its arguments, and any help output.
type Result struct {
	DevOverlay string
	Verb       string
	Args       schema.RawArgs
	Help       string
	JSON       bool
	Verbose    bool
	Quiet      bool
}

// UsageError describes a command line the parser rejected.
type UsageError struct {
	Message     string
	Usage       string
	Verb        string
	device      string // the phone the call named
	Next        nextstep.Step
	Suggestions []Suggestion
}

// Said is the next step as the answer says it, for the phone the call named. A line that has none of its own is told where the verb's options are.
func (e *UsageError) Said() nextstep.Said {
	if e.Next.IsZero() {
		return nextstep.Help(e.Verb).Said(e.device)
	}
	return e.Next.Said(e.device)
}

// Suggestion offers a replacement for an unknown flag.
type Suggestion struct {
	Flag string
	Hint string
}

func (e *UsageError) Error() string { return e.Message }

// ExitCode returns the legacy status for a usage error.
func (e *UsageError) ExitCode() int { return 2 }

type parseError struct {
	parser  *schema.Grammar
	message string
}

const rootUsage = "usage: frostline VERB [options]   (frostline help; frostline help --json)"

type parser struct {
	catalog *schema.Catalog
	// tapWord is tap's first positional as typed: a lone number is a label, and "007" must stay "007"
	tapWord string
	result  Result
	options Options
}

// Parse resolves a command and converts its arguments. Help is returned as a
// successful result, and invalid arguments produce a UsageError.
func Parse(catalog *schema.Catalog, argv []string, options Options) (Result, error) {
	p := parser{catalog: catalog, options: options, result: Result{JSON: options.JSON}}
	args := make([]string, 0, len(argv))
	literal := false
	for _, token := range argv {
		if token == "--" {
			literal = true
		}
		if !literal {
			switch token {
			case "--json":
				p.result.JSON = true
				continue
			case "--verbose", "-v":
				p.result.Verbose = true
				continue
			case "--quiet", "-q":
				p.result.Quiet = true
				continue
			case "--help-all":
				options.Advanced = true
				token = "--help"
			}
		}
		args = append(args, token)
	}
	p.options = options
	name := ""
	if len(args) > 0 && catalog.Parser(args[0]) != nil && !isRootCommand(&catalog.Root, args[0]) {
		name, args = args[0], args[1:]
	}
	if len(args) > 1 && args[0] == "test" && args[1] == "xctest" && slices.Contains(args, "--headless") {
		name, args = "test xctest --headless", args[2:]
	}
	g := catalog.Parser(name)
	if g == nil {
		return p.result, fmt.Errorf("missing grammar for %q", name)
	}
	values, extra, failure := p.parse(g, name, args)
	if failure == nil && p.result.Help == "" && len(extra) > 0 {
		failure = &parseError{g, "unrecognized arguments: " + strings.Join(extra, " ")}
	}
	if overlay, ok := values["dev_overlay"].(string); ok {
		p.result.DevOverlay = overlay
	}
	delete(values, "dev_overlay")
	delete(values, "cmd")
	if failure != nil {
		return p.result, p.diagnostic(failure, args)
	}
	// a point is two numbers: one number alone, with no --text, is the label to tap (`tap 1` on a PIN pad)
	if _, number := values["x"].(float64); number && values != nil && p.tapWord != "" && values["y"] == nil && values["text"] == nil {
		values["x"] = p.tapWord
	}
	p.result.Args = make(schema.RawArgs, len(values))
	for name, value := range values {
		raw, err := json.Marshal(value)
		if err != nil {
			return p.result, p.diagnostic(&parseError{g, fmt.Sprintf("argument %s: %v", name, err)}, args)
		}
		p.result.Args[name] = raw
	}
	return p.result, nil
}

func isRootCommand(g *schema.Grammar, name string) bool {
	for _, a := range g.Arguments {
		if a.Action == "subparsers" && hasChoice(a, name) {
			return true
		}
	}
	return false
}

type optional struct {
	flag     string
	value    string
	index    int
	attached bool
}

var negative = lazyre.New(`^-(?:\d+|\d*\.\d+)$`)

func option(token string, g *schema.Grammar) (optional, []string, bool) {
	if token == "-" || !strings.HasPrefix(token, "-") {
		return optional{}, nil, false
	}
	flag, value, attached := strings.Cut(token, "=")
	for i, a := range g.Arguments {
		if slices.Contains(a.Flags, flag) {
			return optional{flag: flag, value: value, index: i, attached: attached}, nil, true
		}
	}
	var names []string
	match := optional{index: -1, flag: flag}
	for i, a := range g.Arguments {
		for _, candidate := range a.Flags {
			switch {
			case strings.HasPrefix(flag, "--") && g.AllowAbbrev && strings.HasPrefix(candidate, flag):
				names = append(names, candidate)
				match = optional{flag: candidate, value: value, index: i, attached: attached}
			case !strings.HasPrefix(flag, "--") && len(candidate) == 2 && strings.HasPrefix(token, candidate):
				names = append(names, candidate)
				match = optional{flag: candidate, value: token[len(candidate):], index: i, attached: true}
			}
		}
	}
	if len(names) == 1 {
		return match, nil, true
	}
	if negative.MatchString(token) || strings.ContainsRune(token, ' ') {
		return optional{}, nil, false
	}
	return match, names, true
}

func nargsPattern(a *schema.Argument, positional bool) string {
	var pattern string
	switch a.Nargs.Pattern {
	case "":
		pattern = "-*A-*"
	case "fixed":
		pattern = "-*" + strings.TrimSuffix(strings.Repeat("A-*", a.Nargs.Count), "-*") + "-*"
	case "?":
		pattern = "-*A?-*"
	case "*":
		pattern = "-*[A-]*"
	case "+":
		pattern = "-*A[A-]*"
	case "...":
		pattern = "[-AO]*"
	case "A...":
		pattern = "-*A[-AO]*"
	case schema.Suppress:
		pattern = "-*-*"
	}
	if !positional {
		pattern = strings.ReplaceAll(strings.ReplaceAll(pattern, "-*", ""), "-", "")
	}
	return "(" + pattern + ")"
}

func matchPositionals(g *schema.Grammar, remaining []int, pattern string) []int {
	for count := len(remaining); count > 0; count-- {
		var regex strings.Builder
		regex.WriteByte('^')
		for _, index := range remaining[:count] {
			regex.WriteString(nargsPattern(g.Arguments[index], true))
		}
		groups := regexp.MustCompile(regex.String()).FindStringSubmatch(pattern)
		if groups != nil {
			result := make([]int, 0, count)
			for _, group := range groups[1:] {
				result = append(result, len(group))
			}
			return result
		}
	}
	return nil
}

func missingValue(a *schema.Argument) string {
	switch a.Nargs.Pattern {
	case "":
		return "expected one argument"
	case "?":
		return "expected at most one argument"
	case "+":
		return "expected at least one argument"
	}
	return fmt.Sprintf("expected %d arguments", a.Nargs.Count)
}

func (p *parser) parse(g *schema.Grammar, name string, args []string) (map[string]any, []string, *parseError) {
	syntax := func(message string) (map[string]any, []string, *parseError) {
		return nil, nil, &parseError{g, message}
	}
	values := make(map[string]any, len(g.Arguments))
	positionals := make([]int, 0, len(g.Arguments))
	for i, a := range g.Arguments {
		if len(a.Flags) == 0 {
			positionals = append(positionals, i)
		}
		value := literal(a.Default)
		if value != schema.Suppress {
			if _, found := values[a.Name]; !found {
				values[a.Name] = value
			}
		}
	}
	for key, value := range g.Defaults {
		if _, found := values[key]; !found {
			values[key] = literal(value)
		}
	}
	opts := make(map[int]optional)
	pattern := make([]byte, len(args))
	literal := false
	for i, token := range args {
		pattern[i] = 'A'
		if literal {
			continue
		}
		if token == "--" {
			pattern[i], literal = '-', true
			continue
		}
		if opt, ambiguous, ok := option(token, g); ok {
			if len(ambiguous) > 1 {
				return syntax(fmt.Sprintf("ambiguous option: %s could match %s", token, strings.Join(ambiguous, ", ")))
			}
			pattern[i], opts[i] = 'O', opt
		}
	}

	var extras []string
	seen := make(map[int]bool)
	present := make(map[int]bool)
	take := func(index int, raw []string, flag string) string {
		a := g.Arguments[index]
		if a.Action == "help" {
			p.result.Help = Help(g, p.options.Columns, p.options.Advanced, p.options.Color)
			return ""
		}
		value, problem := convert(a, raw)
		if a.Type == "tap_target" && len(raw) > 0 {
			p.tapWord = raw[0]
		}
		if problem != "" {
			return "argument " + a.DisplayName() + ": " + problem
		}
		seen[index] = true
		if len(raw) > 0 || len(a.Flags) > 0 {
			for _, group := range g.Mutex {
				if slices.Contains(group.Members, index) {
					for _, other := range group.Members {
						if other != index && present[other] {
							return "argument " + a.DisplayName() + ": not allowed with argument " + g.Arguments[other].DisplayName()
						}
					}
				}
			}
			present[index] = true
		}
		if value == schema.Suppress {
			return ""
		}
		switch a.Action {
		case "append", "orderedarg":
			if flag == "--secret-arg" {
				value = map[string]any{"secret": value}
			}
			prior, _ := values[a.Name].([]any)
			values[a.Name] = append(slices.Clone(prior), value)
		default:
			values[a.Name] = value
		}
		return ""
	}

	for i := 0; ; {
		opt, hasOption := opts[i]
		if hasOption {
			if opt.index < 0 {
				extras = append(extras, args[i])
				i++
				continue
			}
			i++
			for {
				a := g.Arguments[opt.index]
				re := regexp.MustCompile("^" + nargsPattern(a, false))
				var raw []string
				if opt.attached {
					count := len(re.FindString("A"))
					switch {
					case count == 1:
						raw = []string{opt.value}
					case count == 0 && a.Nargs.Pattern == "fixed" && a.Nargs.Count == 0 && len(opt.flag) == 2 && !strings.HasPrefix(opt.value, "="):
						next, _, ok := option("-"+opt.value, g)
						if !ok || next.index < 0 || strings.HasPrefix(opt.value, "-") {
							return syntax("argument " + a.DisplayName() + ": ignored explicit argument " + repr(opt.value))
						}
						if problem := take(opt.index, nil, opt.flag); problem != "" {
							return syntax(problem)
						}
						if p.result.Help != "" {
							return values, nil, nil
						}
						opt = next
						continue
					default:
						return syntax("argument " + a.DisplayName() + ": ignored explicit argument " + repr(opt.value))
					}
				} else {
					match := re.FindSubmatch(pattern[i:])
					if match == nil {
						return syntax("argument " + a.DisplayName() + ": " + missingValue(a))
					}
					count := len(match[1])
					raw = args[i : i+count]
					i += count
				}
				if problem := take(opt.index, raw, opt.flag); problem != "" {
					return syntax(problem)
				}
				break
			}
			if p.result.Help != "" {
				return values, nil, nil
			}
			continue
		}

		counts := matchPositionals(g, positionals, string(pattern[i:]))
		start := i
		for offset, count := range counts {
			index := positionals[offset]
			a := g.Arguments[index]
			raw := args[i : i+count]
			i += count
			if a.Nargs.Pattern != "..." && a.Nargs.Pattern != "A..." {
				raw = withoutSeparator(raw)
			}
			if a.Action == "subparsers" && len(raw) > 0 {
				child := raw[0]
				if !hasChoice(a, child) {
					return syntax("argument " + a.DisplayName() + ": " + invalidChoice(a, child))
				}
				path := strings.TrimSpace(name + " " + child)
				childGrammar := p.catalog.Parser(path)
				if childGrammar == nil {
					return syntax("missing grammar for " + path)
				}
				p.result.Verb = path
				seen[index], present[index] = true, true
				values[a.Name] = child
				childValues, childExtra, failure := p.parse(childGrammar, path, raw[1:])
				if failure != nil {
					return nil, nil, failure
				}
				for key, value := range childValues {
					values[key] = value
				}
				extras = append(extras, childExtra...)
				continue
			}
			if problem := take(index, raw, ""); problem != "" {
				return syntax(problem)
			}
		}
		positionals = positionals[len(counts):]
		if i == len(args) || p.result.Help != "" {
			break
		}
		if start == i {
			extras = append(extras, args[i])
			i++
		}
	}
	if p.result.Help != "" {
		return values, nil, nil
	}
	var required []string
	for index, a := range g.Arguments {
		if !seen[index] && a.Required {
			required = append(required, a.DisplayName())
		}
	}
	if len(required) > 0 {
		return syntax("the following arguments are required: " + strings.Join(required, ", "))
	}
	for _, group := range g.Mutex {
		if !group.Required {
			continue
		}
		if slices.ContainsFunc(group.Members, func(index int) bool { return present[index] }) {
			continue
		}
		var names []string
		for _, member := range group.Members {
			a := g.Arguments[member]
			if !hidden(a, p.options.Advanced) {
				names = append(names, a.DisplayName())
			}
		}
		return syntax("one of the arguments " + strings.Join(names, " ") + " is required")
	}
	if p.result.Verb == "" && name != "" {
		p.result.Verb = name
	}
	return values, extras, nil
}

func withoutSeparator(raw []string) []string {
	for i, value := range raw {
		if value == "--" {
			return append(slices.Clone(raw[:i]), raw[i+1:]...)
		}
	}
	return raw
}

func repr(value any) string {
	s, ok := value.(string)
	if !ok {
		return fmt.Sprint(value)
	}
	if strings.ContainsRune(s, '\'') && !strings.ContainsRune(s, '"') {
		return strconv.Quote(s)
	}
	s = strconv.Quote(s)
	s = strings.ReplaceAll(s[1:len(s)-1], "\\\"", "\"")
	return "'" + strings.ReplaceAll(s, "'", "\\'") + "'"
}

func hasChoice(a *schema.Argument, value any) bool {
	return slices.ContainsFunc(a.Choices, func(raw json.RawMessage) bool {
		choice := literal(raw)
		if value, ok := value.(int64); ok {
			number, numeric := choice.(float64)
			return numeric && number == float64(value)
		}
		return choice == value
	})
}

func invalidChoice(a *schema.Argument, value any) string {
	choices := make([]string, len(a.Choices))
	for i, choice := range a.Choices {
		choices[i] = repr(literal(choice))
	}
	return fmt.Sprintf("invalid choice: %s (choose from %s)", repr(value), strings.Join(choices, ", "))
}

func literal(raw json.RawMessage) any {
	var value any
	if len(raw) != 0 && json.Unmarshal(raw, &value) == nil {
		return value
	}
	return nil
}

package argparse

import (
	"encoding/json"
	"fmt"
	"slices"
	"sort"
	"strings"
	"unicode"
	"unicode/utf16"
	"unicode/utf8"

	"frostline/domain/lazyre"
	"frostline/domain/nextstep"
	"frostline/schema"
)

func (p *parser) publicVerbs() []string {
	var names []string
	for _, a := range p.catalog.Root.Arguments {
		if a.Action != "subparsers" {
			continue
		}
		suppressed := make(map[string]bool)
		for _, choice := range a.ChoiceHelp {
			suppressed[choice.Name] = choice.Help != nil && *choice.Help == schema.Suppress
		}
		for _, choice := range a.Choices {
			name, ok := literal(choice).(string)
			if !ok {
				continue
			}
			if !strings.HasPrefix(name, "_") && !suppressed[name] {
				names = append(names, name)
			}
		}
	}
	sort.Strings(names)
	return names
}

func flags(g *schema.Grammar, advanced, includeHidden bool) []string {
	var names []string
	if g != nil {
		for _, a := range g.Arguments {
			if !includeHidden && hidden(a, advanced) {
				continue
			}
			for _, flag := range a.Flags {
				if strings.HasPrefix(flag, "--") {
					names = append(names, flag)
				}
			}
		}
	}
	return names
}

func discover() nextstep.Step {
	return nextstep.Frostline("help").Hint("every verb; with --json for agents")
}

var (
	ourName  = lazyre.New(`\bfrostline (-|[a-z])`)
	plainRE  = lazyre.New(`^[a-z]+$`)
	endsWork = map[string]bool{"down": true} // the next step of a guess never ends a phone: a call that names none can end one another agent works on
)

// withoutOurName is a line of the catalog as words for a person: a command in a hint would be one that nobody puts a phone in.
func withoutOurName(text string) string { return ourName.ReplaceAllString(text, "$1") }

// guessed is the catalog's line for a guessed verb as a next step: the command when it is whole, else the help of its verb, with the line as the
// hint (frostline_cliux._guessed is the same for the Python front).
func (p *parser) guessed(verbs []string, line string) nextstep.Step {
	command, remark, _ := strings.Cut(line, "   (")
	var words, path []string
	if strings.HasPrefix(command, "frostline ") {
		words = strings.Fields(command)[1:]
	}
	for _, word := range words {
		if !slices.Contains(verbs, strings.Join(append(slices.Clone(path), word), " ")) && (len(path) == 0 || !plainRE.MatchString(word)) {
			break
		}
		path = append(path, word)
	}
	switch {
	case len(path) == 0:
		return nextstep.Frostline("help").Hint(withoutOurName(line))
	case len(path) < len(words) || endsWork[path[0]] || p.wantsMore(path[0]):
		return nextstep.Help(path[0]).Hint(withoutOurName(line))
	case remark != "":
		return nextstep.Frostline(path...).Hint(withoutOurName(strings.TrimSuffix(remark, ")")))
	}
	return nextstep.Frostline(path...)
}

// rnWords are words of the project that `rn` opens, which people and agents try as a verb. They stand here and not in the catalog, whose table
// the installed tools hold: those know no framework by name (tests/test_rn_core_boundary.py). rn has a parser of its own, too.
var rnWords = []string{"expo", "metro", "react-native", "reactnative"}

// NamesRN reports a word that is no verb and means rn.
func NamesRN(word string) bool { return slices.Contains(rnWords, word) }

// hinted is the way on for a word that is no verb and that the table knows.
func (p *parser) hinted(verbs []string, word string) (step nextstep.Step, ok bool) {
	if NamesRN(word) {
		return nextstep.Help("rn").Hint("React Native and Expo: rn up opens the project of this folder, rn reload shows an edit"), true
	}
	if line := p.catalog.Root.VerbHints[word]; line != "" {
		return p.guessed(verbs, line), true
	}
	return nextstep.Step{}, false
}

// wantsMore says that a verb does not run without an argument.
func (p *parser) wantsMore(verb string) bool {
	g := p.catalog.Parser(verb)
	return g != nil && slices.ContainsFunc(g.Arguments, func(a *schema.Argument) bool { return a.Required })
}

func (p *parser) diagnostic(failure *parseError, args []string) *UsageError {
	result := &UsageError{Message: failure.message, Usage: rootUsage, device: p.options.Device}
	verbs := p.publicVerbs()
	first := ""
	for _, arg := range args {
		if !strings.HasPrefix(arg, "-") {
			first = arg
			break
		}
	}
	verb := first
	if failure.parser != &p.catalog.Root {
		verb = strings.TrimPrefix(failure.parser.Prog, "frostline ")
	}
	if _, found := sort.Find(len(verbs), func(i int) int { return strings.Compare(verb, verbs[i]) }); found {
		result.Verb = verb
		if spec := p.catalog.Parser(verb); spec != nil {
			result.Usage = Usage(spec, p.options.Columns, p.options.Advanced)
		}
	}
	if hint := p.guessedFlag(failure.parser, args); hint != nil {
		// an option of another name leaves its value behind as a word, and the parser may complain of that word first
		result.Suggestions = []Suggestion{*hint}
		result.Message, result.Next = "unrecognized arguments: "+hint.Flag+": "+hint.Hint, nextstep.Frostline("--help")
		if result.Verb != "" {
			result.Next = nextstep.Help(result.Verb)
		}
		result.Next = result.Next.Hint(withoutOurName(hint.Hint))
		return result
	}
	switch {
	case strings.HasPrefix(failure.message, "argument cmd: invalid choice:"):
		name := first
		result.Message = "no verb " + repr(name)
		if step, ok := p.hinted(verbs, name); ok {
			result.Next = step
		} else {
			choices := make([]string, 0, len(verbs)+len(p.catalog.Root.ExtraVerbs))
			choices = append(choices, verbs...)
			choices = append(choices, p.catalog.Root.ExtraVerbs...)
			if nearby := closest(name, choices, 3); len(nearby) > 0 {
				result.Message += "; did you mean " + strings.Join(nearby, " or ") + "?"
				result.Next = nextstep.Help(nearby[0])
			} else {
				result.Next = discover()
			}
		}
	case verb == "swipe" && strings.HasPrefix(failure.message, "argument x1: "):
		if side := p.sideMeant(args); side != "" {
			result.Message = "swipe takes points, and a side as an option: did you mean --toward " + side + "?"
			result.Next = nextstep.Frostline("swipe", "--toward", side).Hint(wayOfTheFinger)
		}
	case failure.message == "the following arguments are required: cmd":
		result.Message = "no verb given"
		result.Next = discover()
	case strings.HasPrefix(failure.message, "unrecognized arguments:"):
		if word := strings.TrimSpace(strings.TrimPrefix(failure.message, "unrecognized arguments:")); verb == "look" && !strings.HasPrefix(word, "-") && slices.Contains(args, word) {
			// look saved a file once; the Python front said where that went and this front must too
			result.Message = "look no longer saves a file; use `frostline look --out PATH` (or `look --image` for inline JSON)"
			result.Next = nextstep.Frostline("look", "--out", word)
			break
		}
		if name := strings.TrimSpace(strings.TrimPrefix(failure.message, "unrecognized arguments:")); slices.Contains(onOneDevice, verb) && slices.Equal(words(args), []string{verb, name}) && deviceName(name) {
			result.Next, result.Message = p.nameAfterVerb(verb, name)
			break
		}
		result.Suggestions = p.flagSuggestions(verbs, first, strings.TrimPrefix(failure.message, "unrecognized arguments:"))
		result.Next = nextstep.Frostline("help")
		if result.Verb != "" {
			result.Next = nextstep.Help(result.Verb)
		}
		if len(result.Suggestions) > 0 {
			hints := make([]string, len(result.Suggestions))
			for i, suggestion := range result.Suggestions {
				hints[i] = suggestion.Hint
			}
			result.Message += ": " + strings.Join(hints, "; ")
			if result.Verb == "" {
				result.Next = nextstep.Frostline("--help")
			}
			result.Next = result.Next.Hint(withoutOurName(hints[0]))
		}
	}
	return result
}

// wayOfTheFinger says what a side means (frostline_cliux.WAY_OF_THE_FINGER).
const wayOfTheFinger = "the way the finger goes: up scrolls down"

// sideMeant is the side of the screen in `frostline swipe up`, which `d.swipe("up")` takes in a script: "" where the first word is none that
// --toward takes (frostline_cliux._side_meant).
func (p *parser) sideMeant(args []string) string {
	given, spec := words(args), p.catalog.Parser("swipe")
	if len(given) < 2 || spec == nil {
		return ""
	}
	for _, a := range spec.Arguments {
		if slices.Contains(a.Flags, "--toward") && slices.ContainsFunc(a.Choices, func(choice json.RawMessage) bool { return literal(choice) == given[1] }) {
			return given[1]
		}
	}
	return ""
}

// onOneDevice are the verbs that work on one device and take no word of their own (frostline_cliux.ON_ONE_DEVICE). `gc all` means no device.
var onOneDevice = []string{"autopsy", "down", "logs", "relaunch", "report", "status"}

// nameAfterVerb is the command that somebody meant who typed `frostline down phone1`, and why this one was refused: the words before
// told nobody how to name a device. `frostline down all` is the verb's own option and no device called all: no device would end.
func (p *parser) nameAfterVerb(verb, name string) (next nextstep.Step, message string) {
	var options []*schema.Argument
	if spec := p.catalog.Parser(verb); spec != nil {
		options = spec.Arguments
	}
	for _, a := range options {
		if !slices.Contains(a.Flags, "--"+name) || hidden(a, p.options.Advanced) {
			continue
		}
		next = nextstep.Frostline(verb, "--"+name)
		if a.Action == "store" || endsWork[verb] { // it wants a value, or it ends devices that others may work on (down --all)
			next = nextstep.Help(verb)
		}
		return next, verb + " takes no name (" + name + "): did you mean --" + name + "?"
	}
	return nextstep.Frostline("--device", name, verb), verb + " takes no name (" + name + "): a device is named before the verb. " +
		"`frostline " + verb + "` alone means the one you started without a name"
}

// words are the arguments that are no flags.
func words(args []string) []string {
	return slices.DeleteFunc(slices.Clone(args), func(arg string) bool { return strings.HasPrefix(arg, "-") })
}

// deviceName reports a word that can name a device (frostline_names.DEVICE_RE).
func deviceName(word string) bool {
	for i, r := range word {
		alnum := r >= 'a' && r <= 'z' || r >= 'A' && r <= 'Z' || r >= '0' && r <= '9'
		if !alnum && (i == 0 || r != '-') {
			return false
		}
	}
	return word != "" && len(word) <= 16
}

// guessedFlag is the catalog's word for the first option in args that the command does not have but somebody may write (flag_guesses), or nil.
func (p *parser) guessedFlag(command *schema.Grammar, args []string) *Suggestion {
	if command == nil || command == &p.catalog.Root { // the root complains of a word that no command took
		given := words(args)
		for n := min(2, len(given)); n > 0 && (command == nil || command == &p.catalog.Root); n-- {
			command = p.catalog.Parser(strings.Join(given[:n], " "))
		}
		if command == nil {
			return nil
		}
	}
	verb, own := strings.TrimPrefix(command.Prog, "frostline "), flags(command, true, true)
	for _, arg := range args {
		flag, _, _ := strings.Cut(arg, "=")
		if hint := p.catalog.Root.FlagHints[verb+" "+flag]; strings.HasPrefix(flag, "--") && hint != "" && !slices.Contains(own, flag) {
			return &Suggestion{Flag: flag, Hint: hint}
		}
	}
	return nil
}

func (p *parser) flagSuggestions(verbs []string, verb, unknown string) []Suggestion {
	var spec *schema.Grammar
	for _, name := range verbs {
		if name == verb {
			spec = p.catalog.Parser(verb)
			break
		}
	}
	seen := make(map[string]bool)
	var result []Suggestion
	for _, word := range strings.Fields(unknown) {
		flag, _, _ := strings.Cut(word, "=")
		if !strings.HasPrefix(flag, "-") || seen[flag] {
			continue
		}
		seen[flag] = true
		hint := p.catalog.Root.FlagHints[verb+" "+flag]
		if hint == "" {
			hint = p.catalog.Root.FlagHints["* "+flag]
		}
		if hint != "" {
			label := verb
			if label == "" {
				label = "VERB"
			}
			hint = strings.ReplaceAll(hint, "%(verb)s", label)
		} else if nearby := closest(flag, flags(spec, p.options.Advanced, true), 2); len(nearby) > 0 {
			hint = "did you mean " + strings.Join(nearby, " or ") + "?"
		} else {
			var owners []string
			for _, name := range verbs {
				for _, option := range flags(p.catalog.Parser(name), p.options.Advanced, false) {
					if option == flag {
						owners = append(owners, name)
						break
					}
				}
			}
			if len(owners) > 0 {
				hint = flag + " is an option of: " + strings.Join(owners[:min(6, len(owners))], ", ")
			} else if spec != nil {
				own := strings.Join(flags(spec, p.options.Advanced, false), " ")
				if own == "" {
					own = "(none)"
				}
				hint = verb + " has no " + flag + "; its options: " + own
			}
		}
		if hint != "" {
			result = append(result, Suggestion{Flag: flag, Hint: hint})
		}
	}
	return result
}

func matches(a, b []rune) int {
	lengths := make([]int, len(b)+1)
	best, ia, ib := 0, 0, 0
	for i, x := range a {
		last := 0
		for j, y := range b {
			previous := lengths[j+1]
			if x == y {
				lengths[j+1] = last + 1
				if last+1 > best {
					best = last + 1
					ia, ib = i-last, j-last
				}
			} else {
				lengths[j+1] = 0
			}
			last = previous
		}
	}
	if best == 0 {
		return 0
	}
	return best + matches(a[:ia], b[:ib]) + matches(a[ia+best:], b[ib+best:])
}

func closest(word string, choices []string, count int) []string {
	type scored struct {
		word  string
		score float64
	}
	found := make([]scored, 0, len(choices))
	target := []rune(word)
	for _, name := range choices {
		candidate := []rune(name)
		score := 2 * float64(matches(candidate, target)) / float64(len(candidate)+len(target))
		if score >= 0.6 {
			found = append(found, scored{name, score})
		}
	}
	sort.Slice(found, func(i, j int) bool {
		if found[i].score == found[j].score {
			return found[i].word > found[j].word
		}
		return found[i].score > found[j].score
	})
	result := make([]string, 0, count)
	for _, pair := range found[:min(count, len(found))] {
		result = append(result, pair.word)
	}
	return result
}

func pyJSON(value string) string {
	var b strings.Builder
	b.WriteByte('"')
	for _, r := range value {
		switch r {
		case '"', '\\':
			b.WriteByte('\\')
			b.WriteRune(r)
		case '\b':
			b.WriteString(`\b`)
		case '\f':
			b.WriteString(`\f`)
		case '\n':
			b.WriteString(`\n`)
		case '\r':
			b.WriteString(`\r`)
		case '\t':
			b.WriteString(`\t`)
		default:
			switch {
			case r <= 0x1f || r >= 0x7f && r <= 0xffff:
				fmt.Fprintf(&b, `\u%04x`, r)
			case r > 0xffff:
				high, low := utf16.EncodeRune(r)
				fmt.Fprintf(&b, `\u%04x\u%04x`, high, low)
			default:
				b.WriteRune(r)
			}
		}
	}
	b.WriteByte('"')
	return b.String()
}

// JSON renders the legacy usage envelope, including its field order.
func (e *UsageError) JSON() string {
	var fields []string
	if len(e.Suggestions) > 0 {
		options := make([]string, 0, len(e.Suggestions))
		for _, s := range e.Suggestions {
			options = append(options, `{"flag": `+pyJSON(s.Flag)+`, "hint": `+pyJSON(s.Hint)+`}`)
		}
		fields = append(fields, `"did_you_mean": [`+strings.Join(options, ", ")+"]")
	}
	if !e.Next.IsZero() {
		said := e.Said()
		if said.Next != "" {
			fields = append(fields, `"next": `+pyJSON(said.Next))
		}
		if said.Hint != "" {
			fields = append(fields, `"hint": `+pyJSON(said.Hint))
		}
	}
	fields = append(fields, `"ok": false`, `"error": "usage"`, `"message": `+pyJSON(e.Message), `"usage": `+pyJSON(e.Usage))
	if e.Verb != "" {
		fields = append(fields, `"cmd": `+pyJSON(e.Verb))
	}
	return "{" + strings.Join(fields, ", ") + "}\n"
}

// Human renders the stderr diagnostic, with terminal styling controlled by the caller.
func (e *UsageError) Human(color, unicodeOutput bool) string {
	style := func(code, text string) string {
		if !color {
			return text
		}
		return "\x1b[" + code + "m" + text + "\x1b[0m"
	}
	message := strings.TrimSpace(e.Message)
	first, size := utf8.DecodeRuneInString(message)
	if size > 0 {
		message = string(unicode.ToUpper(first)) + message[size:]
	}
	if message == "" || !strings.ContainsRune(".?!)", rune(message[len(message)-1])) {
		message += "."
	}
	said := e.Said()
	mark := "x"
	if unicodeOutput {
		mark = "✗"
	}
	text := style("31", mark) + " " + style("1", message) + "\n"
	if said.Next != "" {
		text += "  " + style("2", "Next:") + "  " + style("1", said.Next) + "\n"
	}
	if said.Hint != "" {
		text += "  " + style("2", "Hint:") + "  " + said.Hint + "\n"
	}
	return text + e.Usage + "\n"
}

package argparse

import (
	"fmt"
	"regexp"
	"strings"
	"unicode/utf8"

	"frostline/schema"
)

var usageParts = regexp.MustCompile(`\(.*?\)+(?:\s|$)|\[.*?\]+(?:\s|$)|\S+`)
var whitespace = regexp.MustCompile(`[\t\n\r\f\v ]+`)
var usageOpen = regexp.MustCompile(`([\[(]) `)
var usageClose = regexp.MustCompile(` ([\])])`)
var usageEmpty = regexp.MustCompile(`[\[(] *[\])]`)

func width(columns int) int {
	if columns <= 0 {
		columns = 80
	}
	return max(1, columns-2)
}

func length(value string) int {
	return utf8.RuneCountInString(value)
}

func spaces(n int) string {
	return strings.Repeat(" ", max(0, n))
}

func metavar(a *schema.Argument) string {
	if len(a.Metavar) > 0 {
		return a.Metavar[0]
	}
	if len(a.Choices) > 0 {
		names := make([]string, len(a.Choices))
		for i, choice := range a.Choices {
			names[i] = fmt.Sprint(literal(choice))
		}
		return "{" + strings.Join(names, ",") + "}"
	}
	if len(a.Flags) > 0 {
		return strings.ToUpper(a.Name)
	}
	return a.Name
}

func argumentUsage(a *schema.Argument) string {
	label := metavar(a)
	switch a.Nargs.Pattern {
	case "?":
		return "[" + label + "]"
	case "*":
		return "[" + label + " ...]"
	case "+":
		return label + " [" + label + " ...]"
	case "...":
		return "..."
	case "A...":
		return label + " ..."
	case schema.Suppress:
		return ""
	case "fixed":
		names := make([]string, a.Nargs.Count)
		for i := range names {
			names[i] = label
			if len(a.Metavar) > i {
				names[i] = a.Metavar[i]
			}
		}
		return strings.Join(names, " ")
	}
	return label
}

func hidden(action *schema.Argument, advanced bool) bool {
	help := action.HelpText(advanced)
	return help != nil && *help == schema.Suppress
}

func formatUsageActions(g *schema.Grammar, indices []int, advanced bool) string {
	inserts := make(map[int]string)
	inGroup := make(map[int]bool)
	for _, group := range g.Mutex {
		for start, index := range indices {
			if len(group.Members) == 0 || group.Members[0] != index || len(group.Members) > len(indices)-start {
				continue
			}
			exposed := 0
			for offset, member := range group.Members {
				if indices[start+offset] != member {
					exposed = -1
					break
				}
				if !hidden(g.Arguments[member], advanced) {
					exposed++
				}
			}
			if exposed < 0 {
				continue
			}
			for _, member := range group.Members {
				inGroup[member] = true
			}
			if exposed == 0 {
				continue
			}
			end := start + len(group.Members)
			if !group.Required {
				inserts[start] += "["
				inserts[end] += "]"
			} else if exposed > 1 {
				inserts[start] += "("
				inserts[end] += ")"
			}
			for i := start + 1; i < end; i++ {
				inserts[i] = "|"
			}
		}
	}
	parts := make([]string, len(indices))
	for i, index := range indices {
		a := g.Arguments[index]
		if hidden(a, advanced) {
			if inserts[i] == "|" {
				delete(inserts, i)
			} else if inserts[i+1] == "|" {
				delete(inserts, i+1)
			}
			continue
		}
		part := argumentUsage(a)
		if len(a.Flags) == 0 {
			if inGroup[index] && strings.HasPrefix(part, "[") && strings.HasSuffix(part, "]") {
				part = part[1 : len(part)-1]
			}
		} else {
			if part == "" {
				part = a.Flags[0]
			} else {
				part = a.Flags[0] + " " + part
			}
			if !a.Required && !inGroup[index] {
				part = "[" + part + "]"
			}
		}
		parts[i] = part
	}
	var formatted []string
	for i, part := range parts {
		if insert := inserts[i]; insert != "" {
			formatted = append(formatted, insert)
		}
		if part != "" {
			formatted = append(formatted, part)
		}
	}
	if insert := inserts[len(parts)]; insert != "" {
		formatted = append(formatted, insert)
	}
	result := strings.Join(formatted, " ")
	result = usageOpen.ReplaceAllString(result, "${1}")
	result = usageClose.ReplaceAllString(result, "${1}")
	return strings.TrimSpace(usageEmpty.ReplaceAllString(result, ""))
}

func usageLines(parts []string, indent, firstColumn, columns int) []string {
	var lines []string
	var line []string
	column := firstColumn
	for _, part := range parts {
		part = strings.TrimSpace(part)
		if column+length(part) > columns && len(line) > 0 {
			lines = append(lines, spaces(firstColumn)+strings.Join(line, " "))
			firstColumn = indent
			column = indent
			line = line[:0]
		}
		line = append(line, part)
		column += length(part) + 1
	}
	if len(line) > 0 {
		lines = append(lines, spaces(firstColumn)+strings.Join(line, " "))
	}
	return lines
}

// Usage returns one argparse usage block without a trailing newline.
func Usage(g *schema.Grammar, columns int, advanced bool) string {
	const prefix = "usage: "
	if g.Usage != nil {
		return prefix + strings.ReplaceAll(*g.Usage, "%(prog)s", g.Prog)
	}
	var options, positionals []int
	for index, a := range g.Arguments {
		if len(a.Flags) > 0 {
			options = append(options, index)
		} else {
			positionals = append(positionals, index)
		}
	}
	summary := formatUsageActions(g, append(append([]int(nil), options...), positionals...), advanced)
	full := strings.TrimRight(prefix+g.Prog+" "+summary, " ")
	columns = width(columns)
	if length(full) <= columns || summary == "" {
		return full
	}
	opt := usageParts.FindAllString(formatUsageActions(g, options, advanced), -1)
	pos := usageParts.FindAllString(formatUsageActions(g, positionals, advanced), -1)
	base := length(prefix + g.Prog)
	if base*4 <= columns*3 {
		indent := base + 1
		if len(opt) == 0 {
			opt, pos = pos, nil
		}
		lines := usageLines(append([]string{g.Prog}, opt...), indent, len(prefix), columns)
		if len(lines) == 0 {
			return full
		}
		lines[0] = prefix + strings.TrimLeft(lines[0], " ")
		lines = append(lines, usageLines(pos, indent, indent, columns)...)
		return strings.Join(lines, "\n")
	}
	lines := usageLines(append(append([]string(nil), opt...), pos...), len(prefix), len(prefix), columns)
	if len(lines) > 1 {
		lines = append(usageLines(opt, len(prefix), len(prefix), columns), usageLines(pos, len(prefix), len(prefix), columns)...)
	}
	return strings.Join(append([]string{prefix + g.Prog}, lines...), "\n")
}

func invocation(a *schema.Argument) string {
	if len(a.Flags) == 0 {
		return metavar(a)
	}
	value := argumentUsage(a)
	parts := make([]string, len(a.Flags))
	for i, flag := range a.Flags {
		parts[i] = strings.TrimRight(flag+" "+value, " ")
	}
	return strings.Join(parts, ", ")
}

func wrap(text string, columns int) []string {
	words := strings.Split(strings.TrimSpace(whitespace.ReplaceAllString(text, " ")), " ")
	var lines []string
	line := ""
	for _, word := range words {
		if line != "" && length(line)+1+length(word) > columns {
			lines = append(lines, line)
			line = ""
		}
		if line != "" {
			line += " "
		}
		line += word
	}
	if line != "" {
		lines = append(lines, line)
	}
	return lines
}

// Help renders the selected grammar at the supplied terminal width.
func Help(g *schema.Grammar, columns int, advanced bool) string {
	usage := Usage(g, columns, advanced)
	columns = width(columns)
	helpPosition := 0
	for _, a := range g.Arguments {
		if hidden(a, advanced) {
			continue
		}
		helpPosition = max(helpPosition, length(invocation(a))+4)
		for _, choice := range a.ChoiceHelp {
			helpPosition = max(helpPosition, length(choice.Metavar)+6)
		}
	}
	helpPosition = min(helpPosition, 24, max(2, columns-20))
	sections := []string{usage}
	formatText := func(text string) string {
		if g.Formatter == "RawDescriptionHelpFormatter" {
			return text
		}
		return strings.Join(wrap(text, columns), "\n")
	}
	if g.Description != "" {
		sections = append(sections, formatText(g.Description))
	}
	entry := func(label string, help *string, indent int) []string {
		header := spaces(indent) + label
		if help == nil || *help == "" {
			return []string{header}
		}
		lines := wrap(strings.ReplaceAll(*help, "%%", "%"), max(11, columns-helpPosition))
		if len(lines) == 0 {
			return []string{header}
		}
		if length(header)+2 <= helpPosition {
			lines[0] = header + spaces(helpPosition-length(header)) + lines[0]
		} else {
			lines[0] = spaces(helpPosition) + lines[0]
			lines = append([]string{header}, lines...)
		}
		for i := 1; i < len(lines); i++ {
			if i > 1 || lines[0] != header {
				lines[i] = spaces(helpPosition) + lines[i]
			}
		}
		return lines
	}
	for _, group := range g.Groups {
		var lines []string
		if group.Description != nil {
			lines = append(lines, spaces(2)+formatText(*group.Description), "")
		}
		for _, index := range group.Members {
			a := g.Arguments[index]
			if hidden(a, advanced) {
				continue
			}
			text := a.HelpText(advanced)
			if text != nil {
				value := literal(a.Default)
				defaultValue := fmt.Sprint(value)
				switch value {
				case nil:
					defaultValue = "None"
				case true:
					defaultValue = "True"
				case false:
					defaultValue = "False"
				}
				expanded := strings.NewReplacer("%(prog)s", g.Prog, "%(default)s", defaultValue,
					"%(dest)s", a.Name, "%(type)s", a.Type).Replace(*text)
				text = &expanded
			}
			lines = append(lines, entry(invocation(a), text, 2)...)
			for _, choice := range a.ChoiceHelp {
				lines = append(lines, entry(choice.Metavar, choice.Help, 4)...)
			}
		}
		if len(lines) > 0 {
			sections = append(sections, group.Title+":\n"+strings.Join(lines, "\n"))
		}
	}
	epilog := g.Epilog
	if advanced && g.AdvancedEpilog != nil {
		epilog = *g.AdvancedEpilog
	}
	if epilog != "" {
		sections = append(sections, formatText(epilog))
	}
	return strings.Join(sections, "\n\n") + "\n"
}

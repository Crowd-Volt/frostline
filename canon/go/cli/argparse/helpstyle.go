package argparse

import (
	"fmt"
	"regexp"
	"slices"
	"strings"

	"frostline/schema"
)

// The one style of Frostline's human help: every human help page is rendered here, by the front (Python answers only
// help --json and the guides). A summary, Usage, Commands, Arguments, Flags (and any titled group), Examples and See also,
// in one column computed from the widest cell, wrapped to the terminal (at most 100 columns), with no argparse
// boilerplate. parity_test.go holds that every flag argparse would show is on the page.
const (
	maxHelpWidth = 100
	minHelpWidth = 40
	labelCap     = 28
	minText      = 24 // the narrowest text column worth a second column
)

var (
	epilogSection = regexp.MustCompile(`(?i)^(examples|see also):\s*$`)
	remarkGap     = regexp.MustCompile(`\s{2,}`)
	paragraphGap  = regexp.MustCompile(`\n\s*\n`)
	groupTitles   = map[string]string{"positional arguments": "Arguments", "options": "Flags", "optional arguments": "Flags"}
)

// HelpWidth is the text width help wraps to at a terminal of this many columns.
func HelpWidth(columns int) int {
	if columns <= 0 {
		columns = 80
	}
	return max(minHelpWidth, min(columns, maxHelpWidth)-2)
}

// Wrap fills words into lines of at most columns runes (a longer word stands alone).
func Wrap(text string, columns int) []string {
	var lines []string
	line := ""
	for _, word := range strings.Fields(text) {
		if line != "" && length(line)+1+length(word) > columns {
			lines = append(lines, line)
			line = ""
		}
		if line != "" {
			line += " " + word
		} else {
			line = word
		}
	}
	if line != "" {
		lines = append(lines, line)
	}
	return lines
}

// Style paints headings bold and remarks dim, on a terminal that takes colour.
type Style struct{ Color bool }

// Heading is a section title.
func (s Style) Heading(text string) string {
	if s.Color {
		return "\033[1m" + text + "\033[0m"
	}
	return text
}

// Dim is a remark.
func (s Style) Dim(text string) string {
	if s.Color {
		return "\033[2m" + text + "\033[0m"
	}
	return text
}

// Row is one line of a two-column table.
type Row struct{ Label, Text string }

// Table renders rows in two columns: a label wider than the column gets its text on the next line, never glued to it. On a
// terminal too narrow for two columns every label gets its own line, the text under it.
func Table(rows []Row, labelWidth, columns int) []string {
	indent := 2 + labelWidth + 2
	stacked := columns-indent < minText
	if stacked {
		indent = 6
	}
	textWidth := max(minText, columns-indent)
	var out []string
	for _, row := range rows {
		lines := Wrap(row.Text, textWidth)
		if stacked || length(row.Label) > labelWidth || len(lines) == 0 {
			out = append(out, "  "+row.Label)
			for _, line := range lines {
				out = append(out, spaces(indent)+line)
			}
			continue
		}
		out = append(out, "  "+row.Label+spaces(labelWidth-length(row.Label))+"  "+lines[0])
		for _, line := range lines[1:] {
			out = append(out, spaces(indent)+line)
		}
	}
	return out
}

// LabelWidth is the label column: the widest label that fits the cap.
func LabelWidth(labels []string) int {
	widest := 0
	for _, label := range labels {
		if n := length(label); n <= labelCap && n > widest {
			widest = n
		}
	}
	return widest
}

func visible(a *schema.Argument, advanced bool) bool {
	return a.Action != "help" && !hidden(a, advanced)
}

func isSubcommands(a *schema.Argument) bool {
	return a.Action == "subparsers" || a.Action == "parsers"
}

func choiceNames(a *schema.Argument) []string {
	names := make([]string, len(a.Choices))
	for i, choice := range a.Choices {
		names[i] = fmt.Sprint(literal(choice))
	}
	return names
}

func flagMetavar(a *schema.Argument) string {
	if len(a.Metavar) > 0 && a.Metavar[0] != "" {
		return a.Metavar[0]
	}
	if len(a.Choices) > 0 {
		return "{" + strings.Join(choiceNames(a), ",") + "}"
	}
	if unit, ok := unitMetavars[a.Name]; ok {
		return unit
	}
	return strings.ToUpper(a.Name)
}

// unitMetavars names a value by its unit where the flag sets no metavar: `--expect-timeout SECONDS`, not EXPECT_TIMEOUT.
var unitMetavars = map[string]string{
	"timeout": "SECONDS", "expect_timeout": "SECONDS", "settle_timeout": "SECONDS", "ui_timeout": "SECONDS", "wait": "SECONDS",
	"hold": "SECONDS", "since": "SECONDS", "seconds": "SECONDS", "test_hang": "SECONDS", "stall": "SECONDS",
	"ms": "MS", "hold_ms": "MS", "max_mb": "MB", "mb": "MB", "min_free_gb": "GB",
	"count": "N", "limit": "N", "frames": "N", "layers": "N", "every": "N", "shots": "N", "tail": "N", "head": "N",
	"max_iterations": "N", "out_tokens": "N", "hz": "N", "index": "N", "offset": "BYTES", "length": "BYTES",
	"app_arg": "ARG", "app_id": "BUNDLE-ID", "cache_dir": "DIR", "import_from": "PATH", "runtime_tools_dmg": "DMG",
	"target_name": "TARGET", "xctest_platform": "PATH", "xctestrun": "FILE", "junit": "FILE", "log": "FILE", "redact": "FILE",
	"plot": "PNG",
}

func flagValue(a *schema.Argument) string {
	label := flagMetavar(a)
	switch a.Nargs.Pattern {
	case "?":
		return "[" + label + "]"
	case "*":
		return "[" + label + "...]"
	case "+":
		return label + "..."
	case "fixed":
		if a.Nargs.Count > 1 {
			if len(a.Metavar) == a.Nargs.Count {
				return strings.Join(a.Metavar, " ")
			}
			names := make([]string, a.Nargs.Count)
			for i := range names {
				names[i] = label
			}
			return strings.Join(names, " ")
		}
	}
	return label
}

func takesValue(a *schema.Argument) bool {
	return a.Nargs.Pattern != "fixed" || a.Nargs.Count != 0
}

func flagLabel(a *schema.Argument) string {
	flags := strings.Join(a.Flags, ", ")
	if takesValue(a) {
		return flags + " " + flagValue(a)
	}
	return flags
}

func positionalLabel(a *schema.Argument) string {
	if len(a.Metavar) > 0 && strings.Join(a.Metavar, "") != "" {
		return strings.Join(a.Metavar, " ")
	}
	return strings.ToUpper(a.Name)
}

func positionalUsage(a *schema.Argument) string {
	label := positionalLabel(a)
	switch a.Nargs.Pattern {
	case "?":
		return "[" + label + "]"
	case "*":
		return "[" + label + "...]"
	case "+", "A...", "...":
		return label + "..."
	}
	return label
}

func expand(text, prog string, a *schema.Argument) string {
	value := literal(a.Default)
	shown := fmt.Sprint(value)
	switch value {
	case nil:
		shown = "None"
	case true:
		shown = "True"
	case false:
		shown = "False"
	}
	return strings.NewReplacer("%(prog)s", prog, "%(default)s", shown, "%(dest)s", a.Name, "%(type)s", a.Type, "%%", "%").Replace(text)
}

func epilogParts(epilog string) (examples, see, notes []string) {
	const toNotes, toExamples, toSee = 0, 1, 2
	into := toNotes
	for _, line := range strings.Split(epilog, "\n") {
		if m := epilogSection.FindStringSubmatch(strings.TrimSpace(line)); m != nil {
			into = toSee
			if strings.EqualFold(m[1], "examples") {
				into = toExamples
			}
			continue
		}
		if into != toNotes && line != "" && line[0] != ' ' && line[0] != '\t' {
			into = toNotes
		}
		switch {
		case into == toNotes:
			notes = append(notes, strings.TrimRight(line, " \t\r"))
		case strings.TrimSpace(line) == "":
		case into == toExamples:
			examples = append(examples, strings.TrimSpace(line))
		default:
			see = append(see, strings.TrimSpace(line))
		}
	}
	for len(notes) > 0 && strings.TrimSpace(notes[len(notes)-1]) == "" {
		notes = notes[:len(notes)-1]
	}
	for len(notes) > 0 && strings.TrimSpace(notes[0]) == "" {
		notes = notes[1:]
	}
	return examples, see, notes
}

func paragraphs(text string, raw bool, columns int) []string {
	var out []string
	if raw { // the author's lines; on a narrower terminal each item (a line and its deeper continuation lines) is rewrapped
		lines := strings.Split(strings.Trim(text, "\n"), "\n")
		for i := range lines {
			lines[i] = strings.ReplaceAll(strings.TrimRight(lines[i], " \t\r"), "\t", "    ")
		}
		if slices.IndexFunc(lines, func(line string) bool { return length(line) > columns }) < 0 {
			return lines
		}
		depth := func(line string) int { return length(line) - length(strings.TrimLeft(line, " ")) }
		for i := 0; i < len(lines); {
			lead, item := depth(lines[i]), strings.TrimSpace(lines[i])
			if item == "" {
				out = append(out, "")
				i++
				continue
			}
			heading, hang := strings.HasSuffix(item, ":"), 0
			for i++; !heading && i < len(lines) && strings.TrimSpace(lines[i]) != "" && depth(lines[i]) > lead; i++ {
				item += " " + strings.TrimSpace(lines[i])
			}
			if lead > 0 {
				hang = 2
			}
			for n, part := range Wrap(item, max(minText, columns-lead-hang)) {
				out = append(out, spaces(lead+hang*min(n, 1))+part)
			}
		}
		return out
	}
	for _, paragraph := range paragraphGap.Split(strings.TrimSpace(text), -1) {
		if len(out) > 0 {
			out = append(out, "")
		}
		out = append(out, Wrap(paragraph, columns)...)
	}
	return out
}

func indented(lines []string) []string {
	out := make([]string, len(lines))
	for i, line := range lines {
		out[i] = "  " + line
	}
	return out
}

type helpBlock struct {
	title string
	about *string
	rows  []Row
}

// Help renders the selected grammar at the supplied terminal width (colour only when asked).
func Help(g *schema.Grammar, columns int, advanced, color bool) string {
	style := Style{Color: color}
	columns = HelpWidth(columns)
	path := strings.TrimSpace(strings.TrimPrefix(g.Prog, "frostline"))
	index := schema.HelpIndex()
	raw := strings.HasPrefix(g.Formatter, "Raw")
	description := strings.TrimSpace(g.Description)
	var sections [][]string
	if summary := index.Summaries[path]; summary != "" {
		sections = append(sections, []string{capitalized(summary)})
	}
	if description != "" {
		sections = append(sections, paragraphs(description, false, columns))
	}

	usage := ""
	if g.Usage != nil {
		usage = strings.TrimSpace(strings.ReplaceAll(*g.Usage, "%(prog)s", g.Prog))
	}
	if usage == "" {
		parts := []string{g.Prog}
		var flags bool
		var positionals []string
		var commands bool
		for _, a := range g.Arguments {
			switch {
			case !visible(a, advanced):
			case isSubcommands(a):
				commands = true
			case len(a.Flags) > 0:
				flags = true
			default:
				positionals = append(positionals, positionalUsage(a))
			}
		}
		if commands {
			parts = append(parts, "COMMAND")
		}
		if flags {
			parts = append(parts, "[flags]")
		}
		usage = strings.Join(append(parts, positionals...), " ")
	}
	sections = append(sections, append([]string{style.Heading("Usage")}, indented(Wrap(usage, columns-2))...))
	epilog := g.Epilog
	if advanced && g.AdvancedEpilog != nil {
		epilog = *g.AdvancedEpilog
	}
	examples, see, notes := epilogParts(epilog)
	if len(examples) > 0 { // examples first: most readers copy one and stop there
		sections = append(sections, exampleLines(style, examples, columns))
	}

	var blocks []helpBlock
	for _, a := range g.Arguments {
		if !isSubcommands(a) {
			continue
		}
		var rows []Row
		for _, choice := range a.ChoiceHelp {
			if choice.Help != nil && *choice.Help == schema.Suppress {
				continue
			}
			text := index.Summaries[strings.TrimSpace(path+" "+choice.Name)]
			if text == "" && choice.Help != nil {
				text = strings.Join(strings.Fields(*choice.Help), " ")
			}
			rows = append(rows, Row{choice.Name, text})
		}
		if len(rows) > 0 {
			blocks = append(blocks, helpBlock{title: "Commands", rows: rows})
		}
	}
	shortened := false
	for _, group := range g.Groups {
		var rows []Row
		for _, member := range group.Members {
			a := g.Arguments[member]
			if isSubcommands(a) || !visible(a, advanced) {
				continue
			}
			text := ""
			if help := a.HelpText(advanced); help != nil {
				text = strings.Join(strings.Fields(expand(*help, g.Prog, a)), " ")
			}
			key := a.Name
			if len(a.Flags) > 0 {
				key = a.Flags[len(a.Flags)-1]
			}
			if short := index.Flags[path+" "+key]; short != "" && !advanced { // --help-all and help --json keep the full text
				shortened = true
				if a.Required {
					short += " (required)"
				}
				label := positionalLabel(a)
				if len(a.Flags) > 0 {
					label = flagLabel(a)
				}
				rows = append(rows, Row{label, short})
				continue
			}
			if len(a.Flags) > 0 {
				if a.Required {
					text = strings.TrimSpace(text + " (required)")
				}
				rows = append(rows, Row{flagLabel(a), text})
			} else {
				if len(a.Choices) > 0 && len(a.Metavar) == 0 {
					text = strings.TrimSpace(text + " One of: " + strings.Join(choiceNames(a), ", ") + ".")
				}
				rows = append(rows, Row{positionalLabel(a), text})
			}
			for _, choice := range a.ChoiceHelp {
				if choice.Help != nil && *choice.Help != "" && *choice.Help != schema.Suppress {
					rows = append(rows, Row{"  " + choice.Metavar, strings.Join(strings.Fields(*choice.Help), " ")})
				}
			}
		}
		if len(rows) > 0 {
			title, ok := groupTitles[group.Title]
			if !ok {
				title = capitalized(group.Title)
			}
			blocks = append(blocks, helpBlock{title: title, about: group.Description, rows: rows})
		}
	}
	var labels []string
	for _, block := range blocks {
		for _, row := range block.rows {
			labels = append(labels, row.Label)
		}
	}
	column := LabelWidth(labels)
	for _, block := range blocks {
		lines := []string{style.Heading(block.title)}
		if block.about != nil && *block.about != "" {
			lines = append(lines, indented(Wrap(*block.about, columns-2))...)
		}
		sections = append(sections, append(lines, Table(block.rows, column, columns)...))
	}

	if len(notes) > 0 {
		sections = append(sections, paragraphs(strings.Join(notes, "\n"), raw, columns))
	}
	see = append(see, index.SeeAlso[path]...)
	if shortened {
		see = append(see, g.Prog+" --help-all (every flag in full)")
	}
	if len(see) > 0 {
		sections = append(sections, seeAlsoLines(style, see))
	}
	return joinSections(sections)
}

// exampleLines: an example's remark (after two spaces, in parentheses or not) goes on a dim # line above it.
// exampleLines puts each remark above its command, wrapped to the terminal; a command is never wrapped, so it stays copyable.
func exampleLines(style Style, examples []string, columns int) []string {
	lines := []string{style.Heading("Examples")}
	for _, example := range examples {
		parts := remarkGap.Split(example, 2)
		if len(parts) == 2 {
			note := strings.TrimSpace(parts[1])
			if strings.HasPrefix(note, "(") && strings.HasSuffix(note, ")") {
				note = note[1 : len(note)-1]
			}
			for _, part := range Wrap(note, max(minText, columns-4)) {
				lines = append(lines, "  "+style.Dim("# "+part))
			}
		}
		lines = append(lines, "  "+parts[0])
	}
	return lines
}

func seeAlsoLines(style Style, see []string) []string {
	lines := []string{style.Heading("See also")}
	seen := map[string]bool{}
	for _, line := range see {
		if !seen[line] {
			seen[line] = true
			lines = append(lines, "  "+line)
		}
	}
	return lines
}

func joinSections(sections [][]string) string {
	joined := make([]string, len(sections))
	for i, lines := range sections {
		joined[i] = strings.Join(lines, "\n")
	}
	return strings.Join(joined, "\n\n") + "\n"
}

// Section is one titled part of a Page: a table of rows, or text (wrapped by paragraph).
type Section struct {
	Title string
	Text  string
	Rows  []Row
}

// Page is a help page the front writes by hand (mcp, compare, rn, login, context), in the same style as a verb's.
type Page struct {
	Summary  string
	Usage    []string
	Body     string
	Sections []Section
	Examples []string
	SeeAlso  []string
}

// Render lays the page out at the terminal's width, in colour when asked.
func (p *Page) Render(columns int, color bool) string {
	style := Style{Color: color}
	columns = HelpWidth(columns)
	var sections [][]string
	if p.Summary != "" {
		sections = append(sections, []string{p.Summary})
	}
	if p.Body != "" {
		sections = append(sections, paragraphs(p.Body, false, columns))
	}
	usage := []string{style.Heading("Usage")}
	for _, line := range p.Usage {
		usage = append(usage, indented(Wrap(line, columns-2))...)
	}
	sections = append(sections, usage)
	if len(p.Examples) > 0 {
		sections = append(sections, exampleLines(style, p.Examples, columns))
	}
	var labels []string
	for _, section := range p.Sections {
		for _, row := range section.Rows {
			labels = append(labels, row.Label)
		}
	}
	column := LabelWidth(labels)
	for _, section := range p.Sections {
		lines := []string{style.Heading(section.Title)}
		if section.Text != "" {
			lines = append(lines, indented(paragraphs(section.Text, false, columns-2))...)
		}
		sections = append(sections, append(lines, Table(section.Rows, column, columns)...))
	}
	if len(p.SeeAlso) > 0 {
		sections = append(sections, seeAlsoLines(style, p.SeeAlso))
	}
	return joinSections(sections)
}

// Top is `frostline --help` in the one style: the title, a few examples to copy, the newcomer's commands (help_index.json
// start), then where everything else is (help --all). verbs holds the commands this caller can run (nil = all); laptop puts
// the front's own commands first, as through a context.
func Top(verbs map[string]bool, columns int, color bool, _, footer []string, laptop bool) string {
	style := Style{Color: color}
	columns = HelpWidth(columns)
	index := schema.HelpIndex()
	groups := []schema.HelpGroup{index.Start}
	if laptop {
		groups = append([]schema.HelpGroup{index.LaptopGroup}, groups...)
	}
	blocks, labels := helpGroups(groups, verbs, laptop)
	column := LabelWidth(labels)
	lines := []string{style.Heading("frostline") + "  " + index.Title, ""}
	if !laptop && len(index.Try) > 0 { // through a context the box's examples may not run from here
		lines = append(append(lines, exampleLines(style, index.Try, columns)...), "")
	}
	for _, b := range blocks {
		lines = append(append(append(lines, style.Heading(b.title)), Table(b.rows, column, columns)...), "")
	}
	more := "More: " + strings.Join(index.More, " · ") // the kit's extensions are listed in help --all
	for _, line := range append([]string{more}, footer...) {
		for _, part := range Wrap(line, columns) {
			lines = append(lines, style.Dim(part))
		}
	}
	return strings.Join(lines, "\n") + "\n"
}

type helpGroupBlock struct {
	title string
	rows  []Row
}

// helpGroups is each group's rows of commands this caller can run (verbs nil = all; the first group is the laptop's own
// when laptop), a command listed once, in the first group that names it; and every label, for the column width.
func helpGroups(groups []schema.HelpGroup, verbs map[string]bool, laptop bool) (blocks []helpGroupBlock, labels []string) {
	index := schema.HelpIndex()
	seen := map[string]bool{}
	for number, group := range groups {
		own := laptop && number == 0
		var rows []Row
		for _, verb := range group.Verbs {
			if seen[verb] || (!own && verbs != nil && !verbs[verb]) {
				continue
			}
			seen[verb] = true
			rows = append(rows, Row{verb, index.Summaries[verb]})
			labels = append(labels, verb)
		}
		if len(rows) > 0 {
			blocks = append(blocks, helpGroupBlock{group.Title, rows})
		}
	}
	return blocks, labels
}

// capitalized is text with its first letter upper case (by rune; empty stays empty).
func capitalized(text string) string {
	for i, r := range text {
		return strings.ToUpper(string(r)) + text[i+len(string(r)):]
	}
	return text
}

// All is `frostline help --all`: every command help_index.json names (one word) under the groups of help_index.json, the
// rest under "More commands", then the kit's extensions. verbs holds the commands this caller can run (nil = all); the
// laptop's own commands are always listed, first, and footer follows the last line.
func All(verbs map[string]bool, extensions []Row, footer []string, columns int, color bool) string {
	style := Style{Color: color}
	columns = HelpWidth(columns)
	index := schema.HelpIndex()
	listed := map[string]bool{}
	for name := range index.Summaries {
		laptop := verbs != nil && slices.Contains(index.LaptopGroup.Verbs, name)
		if laptop || (!strings.Contains(name, " ") && (verbs == nil || verbs[name])) {
			listed[name] = true
		}
	}
	groups := slices.Clone(index.Groups)
	if verbs != nil {
		groups = append([]schema.HelpGroup{index.LaptopGroup}, groups...)
	}
	for i := range groups { // a group lists only what this caller has
		groups[i].Verbs = slices.DeleteFunc(slices.Clone(groups[i].Verbs), func(verb string) bool { return !listed[verb] })
	}
	blocks, labels := helpGroups(groups, nil, false)
	var rest []Row
	grouped := map[string]bool{}
	for _, label := range labels {
		grouped[label] = true
	}
	for name := range listed {
		if !grouped[name] {
			rest = append(rest, Row{name, index.Summaries[name]})
		}
	}
	slices.SortFunc(rest, func(a, b Row) int { return strings.Compare(a.Label, b.Label) })
	if len(rest) > 0 {
		blocks = append(blocks, helpGroupBlock{"More commands", rest})
	}
	for _, row := range append(slices.Clone(rest), extensions...) {
		labels = append(labels, row.Label)
	}
	column := LabelWidth(labels)
	lines := []string{style.Heading("frostline") + fmt.Sprintf("  every command (%d)", len(listed)), ""}
	for _, b := range blocks {
		lines = append(append(append(lines, style.Heading(b.title)), Table(b.rows, column, columns)...), "")
	}
	if len(extensions) > 0 {
		lines = append(append(append(lines, style.Heading("Extensions")), Table(extensions, column, columns)...), "")
	}
	for _, line := range append([]string{"More: frostline COMMAND --help · agents: frostline help --json"}, footer...) {
		for _, part := range Wrap(line, columns) {
			lines = append(lines, style.Dim(part))
		}
	}
	return strings.Join(lines, "\n") + "\n"
}

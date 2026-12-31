package frontdocs

import (
	"slices"
	"sort"
	"strings"

	"frostline/cli/argparse"
	"frostline/schema"
)

// ReferenceFile is the public page of every command, in the repository's docs folder.
const ReferenceFile = "docs/reference/cli.md"

// referenceColumns is the width the pages are rendered at: the widest a help page gets in a terminal.
const referenceColumns = 120

// NotInReference are commands help_index.json lists that the reference leaves out, with the reason.
var NotInReference = map[string]string{ //nolint:gochecknoglobals // a fixed table
	"live":           "serves a browser page that is not in a release yet",
	"scene":          "streams the scene for a drawn viewer that is not in a release yet",
	"device hold":    "a person takes a device over from a viewer that is not in a release yet",
	"device release": "ends a hold (device hold)",
}

// referenceNotes are lines the reference adds under a command's page: what its help does not say about using it today.
var referenceNotes = map[string]string{ //nolint:gochecknoglobals // a fixed table
	"device posture": "Needs a phone that folds: `--device-type iphone-duo`, on the iOS made for it ([how](../compatibility.md#iphone-duo)).",
}

// Reference renders docs/reference/cli.md: the `--help` page of every public command and subcommand, grouped as `help --all`
// groups them, then the kit's extensions (name and description; their pages are their own). It is generated from the same
// catalog, help index and front pages the CLI prints, so it cannot drift from them (go test ./cli/frontdocs -run
// ReferenceFile -update, in canon/go).
func Reference(catalog *schema.Catalog, extensions []argparse.Row) string {
	index := schema.HelpIndex()
	var top []string
	for name := range index.Summaries {
		if !strings.Contains(name, " ") && NotInReference[name] == "" {
			top = append(top, name)
		}
	}
	sort.Strings(top)
	groups := make([]schema.HelpGroup, 0, len(index.Groups)+2)
	grouped := map[string]bool{}
	for _, g := range index.Groups {
		groups = append(groups, g)
		for _, verb := range g.Verbs {
			grouped[verb] = true
		}
	}
	more := schema.HelpGroup{Title: "More commands"}
	for _, name := range top {
		if !grouped[name] {
			more.Verbs = append(more.Verbs, name)
		}
	}
	groups = append(groups, more)

	lines := []string{
		"# Command reference",
		"",
		"<!-- Generated from the catalog by `go test ./cli/frontdocs -run ReferenceFile -update` in canon/go. Do not edit by hand. -->",
		"",
		"Every `frostline` command, with the page `frostline help COMMAND` prints. Run the commands on the box. Most print JSON when",
		"piped or with `--json`, and take `--device NAME` to pick a device. [What you can do](../features.md) groups them by task,",
		"with examples.",
		"",
	}
	for _, g := range groups {
		lines = append(lines, "- ["+g.Title+"](#"+anchor(g.Title)+"): "+strings.Join(g.Verbs, ", "))
	}
	lines = append(lines, "- [Kit extensions](#kit-extensions)", "")
	for _, g := range groups {
		lines = append(lines, "## "+g.Title, "")
		for _, name := range g.Verbs {
			lines = append(lines, commandSection("###", name, page(catalog, name))...)
			for _, sub := range subcommands(index, name) {
				if text := catalogPage(catalog, sub); text != "" && NotInReference[sub] == "" {
					lines = append(lines, commandSection("####", sub, text)...)
				}
			}
		}
	}
	lines = append(lines, "## Kit extensions", "", "Commands the kit adds as extensions. Each prints its own page: `frostline NAME --help`.", "")
	sorted := slices.Clone(extensions)
	slices.SortFunc(sorted, func(a, b argparse.Row) int { return strings.Compare(a.Label, b.Label) })
	for _, e := range sorted {
		lines = append(lines, "- `frostline "+e.Label+"`: "+e.Text)
	}
	return strings.Join(lines, "\n") + "\n"
}

// page is the help page of a top-level command: the front's own page when it writes one, else the catalog's.
func page(catalog *schema.Catalog, name string) string {
	if p := Front(name); p != nil {
		return p.Render(referenceColumns, false)
	}
	return catalogPage(catalog, name)
}

func catalogPage(catalog *schema.Catalog, name string) string {
	if g := catalog.Parser(name); g != nil {
		return argparse.Help(g, referenceColumns, false, false)
	}
	return ""
}

// subcommands are the "NAME SUB" entries of the help index, sorted.
func subcommands(index *schema.HelpIndexData, name string) []string {
	var subs []string
	for key := range index.Summaries {
		if strings.HasPrefix(key, name+" ") {
			subs = append(subs, key)
		}
	}
	sort.Strings(subs)
	return subs
}

func commandSection(level, name, text string) []string {
	lines := []string{level + " `frostline " + name + "`", "", "```text", strings.TrimRight(text, "\n"), "```", ""}
	if note := referenceNotes[name]; note != "" {
		lines = append(lines, note, "")
	}
	return lines
}

// anchor is the heading id GitHub gives a title: lower case, spaces as hyphens, other punctuation dropped.
func anchor(title string) string {
	var b strings.Builder
	for _, r := range strings.ToLower(title) {
		switch {
		case r == ' ':
			b.WriteRune('-')
		case r == '-' || r == '_' || r >= 'a' && r <= 'z' || r >= '0' && r <= '9':
			b.WriteRune(r)
		}
	}
	return b.String()
}

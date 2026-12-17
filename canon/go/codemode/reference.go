package codemode

import "strings"

// ReferenceFile is the public page of every documented device call, in the repository's docs folder.
const ReferenceFile = "docs/reference/agent-api.md"

// Reference renders docs/reference/agent-api.md: every documented d.* call with its signature and its documentation,
// grouped as fl.d.ts groups them. It is generated, so it lists exactly what search and fl.d.ts list (go test ./codemode
// -run ReferenceFile -update, in canon/go).
func (s *Surface) Reference() string {
	sections := map[string][]Entry{}
	for _, e := range s.Entries() {
		sections[referenceSection(e.Path)] = append(sections[referenceSection(e.Path)], e)
	}
	order := append([]string{""}, s.Namespaces()...)
	lines := []string{
		"# Agent API reference",
		"",
		"<!-- Generated from the catalog by `go test ./codemode -run ReferenceFile -update` in canon/go. Do not edit by hand. -->",
		"",
		"Every call a script can make on its device `d`, with its type. A script runs with `frostline run FILE.ts` or the MCP tool",
		"`execute`. Calls are synchronous; a call that fails throws a `FrostlineError` with a `code` and the fix. The types the",
		"calls return are in [fl.d.ts](../../canon/stack/tools/fl.d.ts), which an agent reads as `frostline://run/fl.d.ts`.",
		"[What you can do](../features.md#let-an-agent-do-it) has worked examples.",
		"",
		"Calls marked *advanced* are for rarer jobs; an agent finds them with `search`.",
		"",
	}
	for _, name := range order {
		if len(sections[name]) == 0 {
			continue
		}
		lines = append(lines, "- ["+s.sectionTitle(name)+"](#"+anchor(s.sectionTitle(name))+")")
	}
	lines = append(lines, "")
	for _, name := range order {
		entries := sections[name]
		if len(entries) == 0 {
			continue
		}
		lines = append(lines, "## "+s.sectionTitle(name), "")
		if name != "" {
			lines = append(lines, s.namespaceDescription(name)+".", "")
		}
		for _, e := range entries {
			heading := "### `" + e.Path + "`"
			if e.Group != "" {
				heading += " (" + e.Group + ")"
			}
			lines = append(lines, heading, "", "```ts", e.Signature, "```", "", strings.TrimSpace(e.Description), "")
		}
	}
	return strings.Join(lines, "\n")
}

// referenceSection is the namespace of d.NAMESPACE.call, or "" for a call on d itself.
func referenceSection(path string) string {
	parts := strings.Split(strings.TrimPrefix(path, "d."), ".")
	if len(parts) < 2 {
		return ""
	}
	return parts[0]
}

func (*Surface) sectionTitle(name string) string {
	if name == "" {
		return "d"
	}
	return "d." + name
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

package argparse

import (
	"maps"
	"regexp"
	"slices"
	"strings"
	"testing"

	"frostline/schema"
)

// A value the help names SECONDS is never called S in its text ("up to S app seconds", "wall:S"), and its text says it is
// seconds ("wait, default 240" did not): the unit metavars renamed the value, so the copy says the same name.
func TestSecondsValuesAreNamedSecondsInTheirText(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	bareS := regexp.MustCompile(`(^|[^A-Za-z0-9_])S([^A-Za-z0-9_]|$)`)
	index := schema.HelpIndex()
	checked := 0
	for _, verb := range slices.Sorted(maps.Keys(catalog.Verbs)) {
		grammar := catalog.Parser(verb)
		if grammar == nil {
			continue
		}
		for _, a := range grammar.Arguments {
			if len(a.Flags) == 0 || a.Nargs.Pattern == "fixed" && a.Nargs.Count == 0 || a.Help == nil || *a.Help == "" || *a.Help == schema.Suppress || flagMetavar(a) != "SECONDS" {
				continue
			}
			checked++
			help := *a.Help
			texts := []string{help}
			for _, flag := range a.Flags {
				if line, ok := index.Flags[verb+" "+flag]; ok {
					texts = append(texts, line)
				}
			}
			for _, text := range texts {
				if bareS.MatchString(text) {
					t.Errorf("%s %s SECONDS: its text calls the value S: %q", verb, a.Flags[0], text)
				}
			}
			if !strings.Contains(strings.ToLower(help), "second") {
				t.Errorf("%s %s SECONDS: its text does not say seconds: %q", verb, a.Flags[0], help)
			}
		}
	}
	if checked == 0 {
		t.Fatal("no value is named SECONDS")
	}
}

package typecheck

import (
	"strings"
	"testing"

	"frostline/codemode"
)

// withoutExample are the documented calls that have no example in the catalog, with the reason. The list only shrinks.
var withoutExample = map[string]string{ //nolint:gochecknoglobals // a fixed table
	"d.net.forward": "it runs as the MCP tool net, not in a script",
}

// Every example the catalog gives a call (verbs.json agent.examples, which search, fl.d.ts and docs/reference/agent-api.md
// show) passes the pre-run type check, and every documented call has one: an example that no longer fits its call fails here.
func TestEveryCatalogExamplePasses(t *testing.T) {
	tsc := compiler(t)
	loaded, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	surface := kitSurface(t)
	for _, entry := range loaded.Entries() {
		var examples []string
		for _, line := range strings.Split(entry.Description, "\n") {
			if example, ok := strings.CutPrefix(line, "Example: "); ok {
				examples = append(examples, example)
			}
		}
		_, exempt := withoutExample[entry.Path]
		switch {
		case len(examples) == 0 && !exempt:
			t.Errorf("%s has no example: add one to its agent block in verbs.json", entry.Path)
		case len(examples) > 0 && exempt:
			t.Errorf("%s has an example now: take it out of withoutExample", entry.Path)
		}
		for _, example := range examples {
			report := checkScript(t, surface, tsc, "ts", example+";", "buyer", "seller")
			if report.Verdict != Passed || len(report.Diagnostics)+len(report.Warnings) != 0 {
				t.Errorf("%s example %q: %s %s, refused %+v, warned %+v", entry.Path, example, report.Verdict, report.Reason,
					report.Diagnostics, report.Warnings)
			}
		}
	}
}

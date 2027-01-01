package schema

import "testing"

// TestHelpIndexParses holds the embedded help_index.json whole: HelpIndex falls back to an empty index on a bad file.
func TestHelpIndexParses(t *testing.T) {
	index := HelpIndex()
	if index.Title == "" || len(index.Groups) == 0 || len(index.Summaries) == 0 || len(index.Flags) == 0 {
		t.Fatalf("help_index.json did not load: title %q, %d groups, %d summaries, %d flags",
			index.Title, len(index.Groups), len(index.Summaries), len(index.Flags))
	}
}

// A help page lists the options that its groups name by their place. One that no group names, for instance because others were put before it, would be known to nobody.
func TestEveryVisibleOptionIsInItsHelpPage(t *testing.T) {
	catalog, err := Commands()
	if err != nil {
		t.Fatal(err)
	}
	seen := 0
	for name := range catalog.Verbs {
		g := catalog.Parser(name)
		if g == nil || len(g.Groups) == 0 {
			continue
		}
		listed := map[int]bool{}
		for _, group := range g.Groups {
			for _, member := range group.Members {
				listed[member] = true
			}
		}
		for i, a := range g.Arguments {
			if seen++; !listed[i] && (a.Help == nil || *a.Help != Suppress) {
				t.Errorf("%s: %s is in no group of its help page", name, a.Name)
			}
		}
	}
	if seen < 300 {
		t.Errorf("only %d options were looked at", seen)
	}
}

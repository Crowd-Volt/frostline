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

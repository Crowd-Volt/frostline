package argparse

import (
	"slices"
	"strings"
	"testing"

	"frostline/schema"
)

// TestRawTextRewrapsByItem: an author's pre-wrapped block is kept as written when it fits; on a narrower terminal each item
// (a line and its deeper continuation lines) is rewrapped under a hanging indent, while a blank line, a heading ending in ":"
// and a tab-indented line keep their place.
func TestRawTextRewrapsByItem(t *testing.T) {
	text := "who it reaches:\n  public hosts the app has already reached,\n    with no setup at all.\n\n  never: metadata\n\tthe box itself\nlast line"
	if got := paragraphs(text, true, 80); len(got) != 7 || got[1] != "  public hosts the app has already reached," {
		t.Fatalf("a block that fits changed: %q", got)
	}
	got := paragraphs(text, true, 30)
	want := []string{
		"who it reaches:",
		"  public hosts the app has",
		"    already reached, with no",
		"    setup at all.",
		"",
		"  never: metadata the box",
		"    itself",
		"last line",
	}
	if !slices.Equal(got, want) {
		t.Fatalf("rewrapped:\n%q\nwant\n%q", got, want)
	}
}

// TestNarrowTableStacks: two columns while the text column keeps minText; narrower, each label gets its own line.
func TestNarrowTableStacks(t *testing.T) {
	rows := []Row{{Label: "--deadline SECONDS", Text: "give up after this many seconds of app time"}}
	if got := Table(rows, 18, 80); len(got) != 1 {
		t.Fatalf("80 columns: %q", got)
	}
	got := Table(rows, 18, 40)
	if len(got) < 2 || got[0] != "  --deadline SECONDS" || got[1][:6] != "      " {
		t.Fatalf("40 columns: %q", got)
	}
	for _, line := range got {
		if length(line) > 40 {
			t.Fatalf("40 columns overrun: %q", line)
		}
	}
}

// `key --help` gives --allow-occluded its short line, and --help-all the full text that says what the reply carries.
func TestKeyHelpShowsAllowOccluded(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	g := catalog.Verbs["key"].Grammar()
	if g == nil {
		t.Fatal("key has no grammar")
	}
	if page := Help(g, 80, false, false); !strings.Contains(page, "--allow-occluded") ||
		!strings.Contains(page, "with back: tap a covered back control anyway") {
		t.Fatalf("key --help:\n%s", page)
	}
	if page := strings.Join(strings.Fields(Help(g, 200, true, false)), " "); !strings.Contains(page, "the reply says what covered it") {
		t.Fatalf("key --help-all:\n%s", page)
	}
}

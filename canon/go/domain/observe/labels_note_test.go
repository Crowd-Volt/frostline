package observe

import (
	"strings"
	"testing"
)

// A default look says what it left out and how to list it; one that left nothing out says nothing.
func TestLookNoiseNoteNamesWhatWasLeftOut(t *testing.T) {
	t.Parallel()
	if got := NoiseNote(map[string]int{"duplicate": 3, "not_visible": 9}); got != "" {
		t.Fatalf("a repeat and an invisible node are not noise to announce: %q", got)
	}
	got := NoiseNote(map[string]int{"covered": 38, "keyboard_key": 66, "identifier_only": 2, "repeated": 3})
	want := "Left out: 38 covered by a sheet or another view, 66 keyboard keys, 2 text that is only an identifier, 3 repeats of a text already listed. Pass --raw to list them."
	if got != want {
		t.Fatalf("note %q, want %q", got, want)
	}
}

// look --only keeps its refs in rows and also lists the same screen's labels, filtered to the scope, so one shape serves every look.
func TestLookOnlyKeepsTheLabelsOfItsScope(t *testing.T) {
	t.Parallel()
	all := []LabelRow{{Label: "Sign in", Role: "button"}, {Label: "Email", Role: "field"}, {Label: "Welcome", Role: "text"}, {Label: "Home", Role: "tab"}}
	for scope, want := range map[string][]string{
		"buttons": {"Sign in", "Home"}, "fields": {"Email"}, "text": {"Welcome"}, "all": {"Sign in", "Email", "Welcome", "Home"},
	} {
		summary := LabelSummary{Labels: append([]LabelRow(nil), all...), LabelCount: len(all)}
		summary.KeepRoles(scope, nil)
		var got []string
		for _, row := range summary.Labels {
			got = append(got, row.Label)
		}
		if strings.Join(got, "|") != strings.Join(want, "|") || summary.LabelCount != len(want) {
			t.Errorf("%s: kept %q (count %d), want %q", scope, got, summary.LabelCount, want)
		}
	}
}

// The scope is chosen from the whole screen and then cut to the limit: labels_total is the screen's count of the scope, so a field past
// the first labels is counted, and the "N of M labels shown" note has something to say.
func TestLookOnlyCountsTheScreenNotTheSample(t *testing.T) {
	t.Parallel()
	var all []LabelRow
	for range 3 {
		all = append(all, LabelRow{Label: "Email", Role: "field"}, LabelRow{Label: "Welcome", Role: "text"})
	}
	summary := LabelSummary{Labels: all, LabelCount: len(all)}
	limit := 2
	summary.KeepRoles("fields", &limit)
	if summary.LabelCount != 3 || len(summary.Labels) != 2 || summary.Hidden["over_limit"] != 1 {
		t.Fatalf("count %d, listed %d, hidden %v; want 3 fields on the screen, 2 listed, 1 over the limit", summary.LabelCount, len(summary.Labels), summary.Hidden)
	}
}

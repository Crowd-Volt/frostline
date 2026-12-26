package observe_test

import (
	"testing"

	"frostline/domain/observe"
)

func TestMatchLabelsVisibilityAndSecureNames(t *testing.T) {
	visible, hidden := true, false
	nodes := []observe.Node{
		{ID: 1, Label: "Let’s\u00a0go", Visible: &visible, Center: []float64{1, 2}},
		{ID: 2, Text: "secret", Secure: true, Visible: &visible, Center: []float64{1, 2}},
		{ID: 3, Text: "let's go", Visible: &hidden, Center: []float64{1, 2}},
	}
	opts := observe.LabelOptions{}
	hits := observe.MatchLabels(nodes, " LET'S GO ", false, opts)
	if len(hits) != 1 || hits[0].ID != 1 {
		t.Fatalf("visible label: %+v", hits)
	}
	hits[0].Center[0] = 9
	if nodes[0].Center[0] != 1 {
		t.Fatal("results exposed mutable node geometry")
	}
	if hits = observe.MatchLabels(nodes, "secret", true, opts); len(hits) != 0 {
		t.Fatalf("secure text matched: %+v", hits)
	}
	hits = observe.MatchLabels(nodes, "<secure field>", false, opts)
	if len(hits) != 1 || hits[0].Label != "<secure field>" {
		t.Fatalf("secure placeholder: %+v", hits)
	}
}

// A label with no exact match finds a longer name only as whole words: a tap on "Play" before the item's Play button loaded pressed
// the header's "SyncPlay" (Streamyfin, 3 of 30 fresh logins). --contains still takes any substring.
func TestALabelWithoutContainsFindsALongerNameOnlyAsWholeWords(t *testing.T) {
	on := true
	named := func(names ...string) []observe.Node {
		out := make([]observe.Node, 0, len(names))
		var id observe.NodeID
		for _, name := range names {
			id++
			out = append(out, observe.Node{ID: id, Label: name, Visible: &on, Center: []float64{1, 2}})
		}
		return out
	}
	for _, c := range []struct {
		label string
		names []string
		want  []int
	}{
		{"Play", []string{"SyncPlay", "Display", "Playlist", "replay"}, nil},
		{"Play", []string{"SyncPlay", "Play button"}, []int{1}},
		{"Play", []string{"▶ Play", "Play, 1h 35m"}, []int{0, 1}},
		{"Log in", []string{"Log in with email", "Login"}, []int{0}},
		{"Play", []string{"SyncPlay", "Play"}, []int{1}},
		{"- 1", []string{"Page - 12", "Page - 1"}, []int{1}},
		{"Pla", []string{"Play"}, nil},
	} {
		got := observe.MatchWithSubstring(named(c.names...), c.label, false)
		if len(got) != len(c.want) || len(got) != 0 && got[0] != c.want[0] || len(got) == 2 && got[1] != c.want[1] {
			t.Errorf("%q in %q: matched %v, want %v", c.label, c.names, got, c.want)
		}
	}
	if got := observe.MatchWithSubstring(named("SyncPlay"), "Play", true); len(got) != 1 {
		t.Errorf("--contains: matched %v, want the substring", got)
	}
}

// An icon button named only by its identifier keeps its camel-case words: "Settings" finds "settingsButton", "Play" finds
// "playButton", while a label spelled the same way ("SyncPlay") stays one word.
func TestAnIdentifiersCamelCaseHumpsAreWords(t *testing.T) {
	on := true
	ids := []observe.Node{
		{ID: 1, Identifier: "settingsButton", Visible: &on, Center: []float64{1, 2}},
		{ID: 2, Identifier: "syncPlayOpen", Visible: &on, Center: []float64{1, 2}},
		{ID: 3, Label: "SyncPlay", Visible: &on, Center: []float64{1, 2}},
	}
	if got := observe.MatchWithSubstring(ids, "Settings", false); len(got) != 1 || got[0] != 0 {
		t.Errorf("Settings: matched %v, want the settingsButton identifier", got)
	}
	if got := observe.MatchWithSubstring(ids, "Play", false); len(got) != 1 || got[0] != 1 {
		t.Errorf("Play: matched %v, want only the syncPlayOpen identifier, never the SyncPlay label", got)
	}
	if got := observe.MatchWithSubstring(ids[2:], "Play", false); len(got) != 0 {
		t.Errorf("Play in the label SyncPlay: matched %v", got)
	}
}

// An Expo template's title is "Welcome to\u00a0Expo". A wait typed with a plain space matches it, and a miss offers spellings a
// person can paste: plain spaces, never the \u00a0 escape that, pasted into a shell, misses again (EAS simulator build, 12-18).
func TestWaitMatchesAndHintsANoBreakSpaceAsAPlainSpace(t *testing.T) {
	visible := true
	nodes := []observe.Node{
		{ID: 1, Label: "Welcome to\u00a0Expo", Visible: &visible, Center: []float64{1, 2}},
		{ID: 2, Label: "5:55\u202fPM", Visible: &visible, Center: []float64{1, 3}},
	}
	if hits := observe.MatchNodes(nodes, "Welcome to Expo", false); len(hits) != 1 || hits[0] != 0 {
		t.Fatalf("a plain space did not match the no-break space: %v", hits)
	}
	if hits := observe.MatchNodes(nodes, "5:55 PM", false); len(hits) != 1 || hits[0] != 1 {
		t.Fatalf("a plain space did not match the narrow no-break space: %v", hits)
	}
	near, next := observe.LabelHints(nodes, "Welcome", false)
	if len(near) != 1 || near[0] != "Welcome to Expo" || next.Said("").Next != `frostline wait Welcome --contains` {
		t.Fatalf("extension hint: %q %+v", near, next)
	}
	near, next = observe.LabelHints(nodes, "Welcome to Expoo", false)
	if len(near) != 1 || near[0] != "Welcome to Expo" || next.Said("").Next != `frostline wait 'Welcome to Expo'` {
		t.Fatalf("close spelling hint: %q %+v", near, next)
	}
	if hits := observe.MatchNodes(nodes, near[0], false); len(hits) != 1 {
		t.Fatalf("the offered spelling %q does not match", near[0])
	}
}

package observe

import (
	"encoding/json"
	"testing"
)

// The examples of hidden nodes explain an empty look; a look that shows labels leaves them out.
func TestHiddenExamplesAreGivenOnlyWhenNoLabelIsShown(t *testing.T) {
	t.Parallel()
	hidden := false
	gone := Node{ID: 1, Parent: -1, Class: "Label", Label: "Gone", Visible: &hidden, Center: []float64{10, 40}}
	shown := Node{ID: 2, Parent: -1, Class: "Label", Label: "Shown", Center: []float64{10, 80}}
	opts := LabelOptions{Width: 402, Height: 874}
	if got := SummarizeLabels([]Node{gone}, opts); len(got.Labels) != 0 || len(got.Examples) != 1 || got.Examples[0].Reason != "not_visible" {
		t.Errorf("a look with no label does not say what it hid: %+v", got)
	}
	if got := SummarizeLabels([]Node{gone, shown}, opts); len(got.Labels) != 1 || got.Examples != nil || got.Hidden["not_visible"] != 1 {
		t.Errorf("a look with a label: %+v", got)
	}
}

// Only a bar's controls and a system alert's buttons keep their place in a limited look: an ordinary button is one label among the
// others, and so is plain text inside a bar.
func TestOnlyBarControlsAndAlertButtonsOutrankOtherLabelsUnderALimit(t *testing.T) {
	t.Parallel()
	one := 1
	first := Node{ID: 0, Parent: -1, Class: "Label", Label: "First", Center: []float64{10, 20}}
	for name, c := range map[string]struct {
		want  string
		nodes []Node
	}{
		"an ordinary button": {"First", []Node{first, {ID: 1, Parent: -1, Class: "Button", Label: "Later", Button: true, Center: []float64{10, 200}}}},
		"a bar's text": {"First", []Node{first, {ID: 1, Parent: -1, Class: "NavigationBar"},
			{ID: 2, Parent: 1, Class: "Label", Label: "Later", Center: []float64{10, 200}}}},
		"a bar's button": {"Later", []Node{first, {ID: 1, Parent: -1, Class: "NavigationBar"},
			{ID: 2, Parent: 1, Class: "Button", Label: "Later", Button: true, Center: []float64{10, 200}}}},
		"an alert's button": {"Later", []Node{first,
			{ID: 1, Parent: -1, Class: "Button", Label: "Later", Button: true, Synthetic: "system-alert", Center: []float64{10, 200}}}},
	} {
		if got := SummarizeLabels(c.nodes, LabelOptions{Width: 402, Height: 874, Limit: &one}); len(got.Labels) != 1 || got.Labels[0].Label != c.want {
			t.Errorf("%s: kept %+v, want %s", name, got.Labels, c.want)
		}
	}
}

// Of two entries of one text, one holding the other, the first in tree order is kept when neither does more than the other.
func TestOfTwoEqualRepeatsTheFirstInTreeOrderIsKept(t *testing.T) {
	t.Parallel()
	for name, button := range map[string]bool{"texts": false, "buttons": true} {
		outer := Node{ID: 1, Parent: -1, Class: "Cell", Label: "Same", Button: button, Center: []float64{100, 100}, Frame: []float64{0, 0, 200, 200}}
		inner := Node{ID: 2, Parent: 1, Class: "Cell", Label: "Same", Button: button, Center: []float64{40, 40}, Frame: []float64{30, 30, 20, 20}}
		got := SummarizeLabels([]Node{outer, inner}, LabelOptions{Width: 402, Height: 874})
		if len(got.Labels) != 1 || got.Labels[0].X != 100 || got.Hidden["repeated"] != 1 {
			t.Errorf("%s: %+v, hidden %v", name, got.Labels, got.Hidden)
		}
	}
}

// A scroll report names its view's id when the view has one, and only then.
func TestAScrollReportCarriesTheViewsIDOnlyWhenItHasOne(t *testing.T) {
	t.Parallel()
	report := ScrollReport{Pages: 1, Stopped: "found", Requested: 3, HasAxis: true, Container: "List", Axis: "y", Offset: "0", Min: "0", Max: "900"}
	for id, want := range map[string]bool{"": false, `"feed"`: true} {
		report.ID = json.RawMessage(id)
		raw, err := json.Marshal(&report)
		if err != nil {
			t.Fatalf("id %q: %v", id, err)
		}
		var got map[string]json.RawMessage
		if err := json.Unmarshal(raw, &got); err != nil {
			t.Fatal(err)
		}
		if have, ok := got["id"]; ok != want || string(have) != id {
			t.Errorf("id %q: report %s", id, raw)
		}
	}
}

// exact-joined is a word OCR split into more pieces than the target has words; as many words with the letters divided another way
// spell something else.
func TestOnlyASplitWordMatchesByItsJoinedLetters(t *testing.T) {
	t.Parallel()
	line := func(words ...string) []OCRLine {
		var l OCRLine
		for i, w := range words {
			x := float64(40 * i)
			l.Words = append(l.Words, OCRWord{Text: w, Box: [4]float64{x, 0, x + 30, 10}, Conf: 90})
		}
		return []OCRLine{l}
	}
	joined := func(lines []OCRLine, target string) bool {
		for _, m := range OCRFind(lines, target, false) {
			if m.How == "exact-joined" {
				return true
			}
		}
		return false
	}
	if !joined(line("Set", "tings"), "Settings") {
		t.Error("a word split in two was not found by its letters")
	}
	if joined(line("nowhere", "at"), "now hereat") {
		t.Error("two words divided another way matched as a split word")
	}
}

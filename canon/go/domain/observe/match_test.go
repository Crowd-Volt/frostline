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

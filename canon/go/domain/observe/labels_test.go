package observe_test

import (
	"slices"
	"testing"

	"frostline/domain/model"
	"frostline/domain/observe"
)

func TestSummarizeLabelsReservesRoomForBarControls(t *testing.T) {
	limit := 2
	invisible := false
	nodes := []observe.Node{
		{ID: 0, Parent: -1, Class: "Label", Label: "Header", Center: []float64{10, 20}},
		{ID: 1, Parent: -1, Class: "Label", Label: "Content", Center: []float64{10, 50}},
		{ID: 2, Parent: -1, Class: "NavigationBar"},
		{ID: 3, Parent: 2, Class: "Button", Label: "Done", Button: true, Center: []float64{20, 60}},
		{ID: 4, Parent: -1, Class: "Label", Label: "Hidden", Visible: &invisible, Center: []float64{10, 40}},
		{ID: 5, Parent: -1, Class: "Label", Label: "Header", Center: []float64{10.1, 20.1}},
	}
	got := observe.SummarizeLabels(nodes, observe.LabelOptions{Width: 402, Height: 874, Limit: &limit})
	if got.LabelCount != 3 || len(got.Labels) != 2 || got.Labels[0].Label != "Header" || got.Labels[1].Label != "Done" {
		t.Fatalf("summary: %+v", got)
	}
	if got.Hidden["not_visible"] != 1 || got.Hidden["duplicate"] != 1 || got.Hidden["over_limit"] != 1 {
		t.Fatalf("hidden counts: %+v", got.Hidden)
	}
}

func TestSummarizeLabelsRedactsSecureFields(t *testing.T) {
	nodes := []observe.Node{{ID: 5, Parent: -1, Class: "TextField", Label: "Password",
		Identifier: "secret", Center: []float64{10, 20}, Secure: true}}
	got := observe.SummarizeLabels(nodes, observe.LabelOptions{Width: 402, Height: 874})
	if len(got.Labels) != 1 {
		t.Fatalf("summary: %+v", got)
	}
	row := &got.Labels[0]
	if row.Label != "<secure field>" || row.Identifier != "" || row.Role != "field" {
		t.Fatalf("secure row: %+v", row)
	}
}

func TestSummarizeLabelsUsesInterfaceGeometry(t *testing.T) {
	node := observe.Node{Label: "Done", Parent: -1, Center: []float64{30, 600}, Frame: []float64{20, 590, 20, 20}}
	got := observe.SummarizeLabels([]observe.Node{node}, observe.LabelOptions{
		Width: 402, Height: 874, Orientation: model.LandscapeRight,
	})
	if len(got.Labels) != 1 || got.Labels[0].X != 600 || got.Labels[0].Y != 372 ||
		!slices.Equal(got.Labels[0].Frame, []observe.PyFloat{590, 362, 20, 20}) {
		t.Fatalf("landscape summary: %+v", got)
	}
	if !slices.Equal(node.Center, []float64{30, 600}) {
		t.Fatalf("original display coordinates changed: %v", node.Center)
	}
}

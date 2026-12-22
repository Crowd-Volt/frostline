package inputverbs

import (
	"context"
	"slices"
	"testing"

	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/ports"
)

// unasked is a device no hit test may be sent to.
type unasked struct {
	ports.Observer
	t *testing.T
}

func (u unasked) Hits(context.Context, []observe.NodeID) (map[observe.NodeID]ports.Hit, error) {
	u.t.Error("the device was asked for a hit test")
	return map[observe.NodeID]ports.Hit{}, nil
}

// While a system alert is up, a label it shares with the app behind it is the alert's button: not the alert's own text of the same
// words, and not the app's button, which no touch reaches.
func TestALabelSharedWithASystemAlertIsTheAlertsButton(t *testing.T) {
	node := func(id observe.NodeID, class, synthetic string, y float64) observe.Node {
		return observe.Node{ID: id, Label: "Allow", Class: class, Synthetic: synthetic, Button: class == "UIButton",
			Center: []float64{200, y}, Frame: []float64{180, y - 10, 40, 20}}
	}
	view := func(nodes ...observe.Node) *labelView {
		return viewOf(&ports.Screen{Nodes: nodes, Orientation: model.Portrait,
			Geometry: model.Geometry{Width: 402, Height: 874, Orientation: model.Portrait}})
	}
	app, text, alert := node(1, "UIButton", "", 700), node(2, "UILabel", "system-alert", 300), node(3, "UIButton", "system-alert", 400)
	for name, c := range map[string]struct {
		nodes []observe.Node
		want  []int
	}{
		"the alert's button":              {[]observe.Node{app, text, alert}, []int{2}},
		"no alert":                        {[]observe.Node{app}, []int{0}},
		"an alert with nothing to act on": {[]observe.Node{app, text}, []int{0, 1}},
	} {
		w := view(c.nodes...)
		for i := range w.up { // every node's hit is known, so nothing is asked of the device
			reached := true
			w.up[i].Hit = &reached
		}
		hits := make([]int, len(c.nodes))
		for i := range hits {
			hits[i] = i
		}
		got := (&labelCall{label: "Allow"}).candidates(t.Context(), unasked{t: t}, w, hits, &choice{skipped: map[string]bool{}})
		if !slices.Equal(got, c.want) {
			t.Errorf("%s: candidates %v, want %v", name, got, c.want)
		}
	}
}

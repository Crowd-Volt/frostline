package main

import (
	"encoding/json"
	"testing"

	"frostline/domain/observe"
)

// #3029: a hosted node the full tree marks not visible is printed vis false, whatever the guest wrote. A keyboard the app
// does not show (no occluder) was printed with the guest's vis true, so a look listed its keys and a tap there typed nothing.
func TestAHostedNodeTheTreeHidesIsPrintedNotVisible(t *testing.T) {
	hidden, shown, wi := false, true, 0
	for _, c := range []struct {
		occluded string
		node     observe.Node
		vis      bool
	}{
		{"", observe.Node{Visible: &hidden}, false},
		{`"app"`, observe.Node{Visible: &hidden, Occluded: true, OccludedBy: "app"}, false},
		{"", observe.Node{Visible: &shown}, true},
	} {
		n := c.node
		n.Raw = json.RawMessage(`{"i":3,"p":-1,"cls":"UIButton","label":"kb-h","f":[225.3,58.7,40.3,46.3],"c":[245.5,81.8],"vis":true,"wi":0}`)
		n.Synthetic, n.Process, n.PID, n.WindowIndex = "hosted", "Keyboard", 7, &wi
		var got map[string]json.RawMessage
		if err := json.Unmarshal(nodeRecord(&n, false), &got); err != nil {
			t.Fatal(err)
		}
		var vis bool
		if err := json.Unmarshal(got["vis"], &vis); err != nil || vis != c.vis || string(got["occluded"]) != c.occluded {
			t.Errorf("%+v: printed vis %s occluded %s, want %v %q", c.node.Visible != nil && *c.node.Visible, got["vis"], got["occluded"], c.vis, c.occluded)
		}
	}
}

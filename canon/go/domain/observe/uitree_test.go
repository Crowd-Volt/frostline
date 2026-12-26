package observe_test

import (
	"encoding/json"
	"fmt"
	"slices"
	"strings"
	"testing"

	"frostline/domain/nextstep"
	"frostline/domain/observe"
)

func named(id observe.NodeID, label string, x, y float64) observe.Node {
	visible := true
	return observe.Node{ID: id, Label: label, Class: "UILabel", Center: []float64{x, y},
		Frame: []float64{x - 10, y - 5, 20, 10}, Visible: &visible}
}

func TestCompactKeepsVisibleNamedNodesAndWhatTakesAMissedTouch(t *testing.T) {
	hidden := named(1, "Hidden", 1, 1)
	*hidden.Visible = false
	text := named(2, "", 5, 50)
	text.Text = "from text"
	identified := named(3, "", 5, 20)
	identified.Identifier = "from.id"
	missed := named(4, "Covered", 90, 300)
	no := false
	missed.Hit = &no
	missed.Raw = json.RawMessage(`{"hit":false,"hit_by":7,"hit_by_cls":"UIView"}`)
	rows := observe.Compact([]observe.Node{hidden, text, identified, named(5, "", 1, 1), missed})
	observe.SortCompact(rows)
	got, err := json.Marshal(rows)
	if err != nil {
		t.Fatal(err)
	}
	want := `[{"label":"from.id","c":[5,20],"f":[-5,15,20,10],"i":3,"button":false},` +
		`{"label":"from text","c":[5,50],"f":[-5,45,20,10],"i":2,"button":false},` +
		`{"hit":false,"hit_by":7,"hit_by_cls":"UIView","label":"Covered","c":[90,300],"f":[80,295,20,10],"i":4,"button":false}]`
	if string(got) != want {
		t.Fatalf("got  %s\nwant %s", got, want)
	}
}

func TestRowsReadInOrderOnceAndSayTheCut(t *testing.T) {
	button := named(1, "Done", 300, 101)
	button.Button = true
	twin := named(2, "Done", 300.4, 101.4) // the control and its label at one point
	left := named(3, "Cancel", 20, 103)    // the same 8-point row, further left
	long := named(4, strings.Repeat("x", 40), 10, 400)
	hostile := named(5, "a\x1b[31mred", 10, 500)
	got := observe.Rows([]observe.Node{hostile, long, button, twin, left}, "the read was cut", nextstep.Said{Next: "frostline look"})
	want := []string{
		`4 labelled elements on screen  (tap one: frostline tap "NAME"; all: --json)`,
		"  the read was cut", "  Next:  frostline look",
		"  Cancel                                    20,103",
		"  Done                               button 300,101",
		"  " + strings.Repeat("x", 34) + "        10,400",
	}
	if len(got) != 7 || !slices.Equal(got[:6], want) {
		t.Fatalf("rows %q", got)
	}
	if strings.ContainsRune(got[6], 0x1b) {
		t.Fatalf("an escape reached the terminal: %q", got[6])
	}
}

func TestRowsStopAtSixty(t *testing.T) {
	nodes := make([]observe.Node, 65)
	for i := range nodes {
		nodes[i] = named(0, fmt.Sprintf("row %d", i), 10, float64(20*i))
	}
	got := observe.Rows(nodes, "", nextstep.Said{})
	if len(got) != 62 || got[61] != "  ... 5 more (--json for all)" || !strings.HasPrefix(got[0], "65 labelled elements") {
		t.Fatalf("%d lines, last %q", len(got), got[len(got)-1])
	}
}

func TestDiffPairsByNameClassAndOccurrenceAndIgnoresOnePoint(t *testing.T) {
	prev := []observe.Node{named(0, "Row", 10, 100), named(1, "Row", 10, 200), named(2, "Gone", 10, 300), named(3, "Still", 10, 400)}
	cur := []observe.Node{named(0, "Row", 10, 101), named(1, "Row", 10, 230), named(2, "New", 10, 300), named(3, "Still", 10, 400)}
	d := observe.Diff(prev, cur)
	if len(d.Added) != 1 || d.Added[0].Label != "New" || len(d.Removed) != 1 || d.Removed[0].Label != "Gone" {
		t.Fatalf("added %+v removed %+v", d.Added, d.Removed)
	}
	if len(d.Changed) != 1 || d.Changed[0].I != 1 || !slices.Equal(d.Changed[0].Was, []float64{0, 195, 20, 10}) || d.Same != 2 {
		t.Fatalf("changed %+v, same %d", d.Changed, d.Same)
	}
	raw, err := json.Marshal(observe.Diff(cur, cur))
	if err != nil || string(raw) != `{"added":[],"removed":[],"changed":[],"same":4}` {
		t.Fatalf("an unchanged screen: %s %v", raw, err)
	}
}

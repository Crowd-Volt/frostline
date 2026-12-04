package locator

import (
	"testing"

	"frostline/domain/model"
)

func pickNodes(specs ...Node) []Node {
	for i := range specs {
		specs[i].Visible = true
		specs[i].Center = &model.Point{X: float64(i), Y: float64(i)}
	}
	return specs
}

func TestPickPrefersTheExactLabelOverContains(t *testing.T) {
	nodes := pickNodes(Node{Label: "Log In now"}, Node{Label: "Log In"})
	if got, ok := Pick(nodes, LabelQuery{Label: "log in", Contains: true}, nil); !ok || got != 1 {
		t.Fatalf("picked %d, %v; the exact label is node 1", got, ok)
	}
	if got, ok := Pick(nodes, LabelQuery{Label: "now", Contains: true}, nil); !ok || got != 0 {
		t.Fatalf("with no exact match contains applies: picked %d, %v", got, ok)
	}
	if _, ok := Pick(nodes, LabelQuery{Label: "now"}, nil); ok {
		t.Fatal("contains is off: a partial label must not match")
	}
}

func TestPickTakesTheLastButtonAmongSeveral(t *testing.T) {
	nodes := pickNodes(Node{Label: "Save", Button: true}, Node{Label: "Save"}, Node{Label: "Save", Button: true}, Node{Label: "Save"})
	if got, ok := Pick(nodes, LabelQuery{Label: "Save"}, nil); !ok || got != 2 {
		t.Fatalf("picked %d, %v; the last button is node 2", got, ok)
	}
}

func TestPickNthIndexesTheNarrowedList(t *testing.T) {
	nodes := pickNodes(Node{Label: "Save"}, Node{Label: "Save", Button: true}, Node{Label: "Save"}, Node{Label: "Save", Button: true})
	zero, one, far := int64(0), int64(1), int64(9)
	for _, tc := range []struct {
		nth  *int64
		want int
	}{{&zero, 1}, {&one, 3}, {&far, 3}, {nil, 3}} {
		if got, ok := Pick(nodes, LabelQuery{Label: "Save"}, tc.nth); !ok || got != tc.want {
			t.Fatalf("nth %v picked %d, %v, want %d (buttons are nodes 1 and 3; out of range takes the last)", tc.nth, got, ok, tc.want)
		}
	}
}

func TestPickWithoutButtonsUsesTheWholePool(t *testing.T) {
	nodes := pickNodes(Node{Label: "Item"}, Node{Label: "Item"}, Node{Label: "Item"})
	one := int64(1)
	if got, ok := Pick(nodes, LabelQuery{Label: "Item"}, &one); !ok || got != 1 {
		t.Fatalf("picked %d, %v, want 1", got, ok)
	}
	if got, ok := Pick(nodes, LabelQuery{Label: "Item"}, nil); !ok || got != 2 {
		t.Fatalf("picked %d, %v, want the last", got, ok)
	}
}

func TestPickComparesWordsLikePython(t *testing.T) {
	nodes := pickNodes(Node{Label: "Done!"}, Node{ID: "done"}, Node{Label: "Done soon"})
	// Only the identifier equals "done" exactly; with an exact match the contains matches do not count.
	if got, ok := Pick(nodes, LabelQuery{Label: "done", Contains: true}, nil); !ok || got != 1 {
		t.Fatalf("picked %d, %v, want 1", got, ok)
	}
}

func TestPickSkipsHiddenNodes(t *testing.T) {
	nodes := pickNodes(Node{Label: "Save"}, Node{Label: "Save"})
	if len(nodes) != 2 {
		t.Fatalf("two nodes in, %d out", len(nodes))
	}
	nodes[1].Visible = false
	if got, ok := Pick(nodes, LabelQuery{Label: "Save"}, nil); !ok || got != 0 {
		t.Fatalf("picked %d, %v, want the visible node", got, ok)
	}
}

func TestPickFoldsAccentsAndWidthLikePython(t *testing.T) {
	// Both nodes are contains matches; only the first has an identifier whose words equal the query once accents and width fold,
	// so it is the exact pool and wins over the later node (without the fold the last one would be taken).
	for _, tc := range []struct{ query, id string }{{"latte", "lätte"}, {"ok", "ＯＫ"}, {"Ελληνικά", "ΕΛΛΗΝΙΚΆ"}, {"日本語", "日本語"}} {
		nodes := pickNodes(Node{Label: tc.query + " menu", ID: Identifier(tc.id)}, Node{Label: tc.query + " menu 2"})
		if got, ok := Pick(nodes, LabelQuery{Label: tc.query, Contains: true}, nil); !ok || got != 0 {
			t.Errorf("%q with id %q picked %d, %v, want the node whose words equal the query", tc.query, tc.id, got, ok)
		}
	}
}

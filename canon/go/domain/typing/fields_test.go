package typing

import (
	"encoding/json"
	"testing"

	"frostline/domain/observe"
)

func input(id observe.NodeID, members map[string]any) observe.Node {
	raw, _ := json.Marshal(members)
	return observe.Node{ID: id, Class: "UITextField", Field: true, Value: "v", Raw: raw}
}

// A field is named by its view wherever its node is, and a read says which one view had focus, if exactly one did.
func TestFocusedIsTheOneMarkedView(t *testing.T) {
	one := ValuesOf([]observe.Node{input(3, map[string]any{"fid": 7, "focus": true})})
	moved := ValuesOf([]observe.Node{{ID: 3, Class: "UILabel", Value: "0%"}, input(9, map[string]any{"fid": 7, "focus": true})})
	a, ok := one.Focused()
	b, ok2 := moved.Focused()
	if !ok || !ok2 || a != b || a.View != 7 {
		t.Fatalf("focused %+v %v, after the node moved %+v %v", a, ok, b, ok2)
	}
	if _, seen := moved.Get(a); !seen {
		t.Fatal("the field is not seen where its node moved")
	}
	for name, nodes := range map[string][]observe.Node{
		"two marked (two windows)":  {input(3, map[string]any{"fid": 7, "focus": true}), input(4, map[string]any{"fid": 8, "focus": true})},
		"none marked":               {input(3, map[string]any{"fid": 7})},
		"an observer without views": {input(3, map[string]any{"focus": true})},
	} {
		if f, ok := ValuesOf(nodes).Focused(); ok {
			t.Fatalf("%s: focused %+v", name, f)
		}
	}
}

// With a focused view known, only it (and hosted or web fields) can be where the text arrived.
func TestJudgeKeepsToTheFocusedView(t *testing.T) {
	before := ValuesOf([]observe.Node{input(3, map[string]any{"fid": 7, "focus": true, "empty": true})})
	after := ValuesOf([]observe.Node{input(3, map[string]any{"fid": 7, "focus": true, "empty": true}),
		{ID: 4, Class: "UITextField", Field: true, Value: "a@b.co", Raw: json.RawMessage(`{"fid":9}`)}})
	if v := Judge(before, after, "a@b.co", ""); v.State != NoField {
		t.Fatalf("judged %+v: another input holding the text is not the one typed into", v)
	}
}

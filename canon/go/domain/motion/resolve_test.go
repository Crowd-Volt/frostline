package motion

import (
	"encoding/json"
	"strings"
	"testing"
)

// --element takes a layer by its number (12 or #12); a number the export does not hold is refused as a layer, and an element with
// any other character in it is a label.
func TestResolveReadsANumberAsALayerID(t *testing.T) {
	t.Parallel()
	mo := &Export{Layers: map[int64]*Layer{12: {}}, Frames: []Frame{{}}}
	for _, element := range []string{"12", "#12"} {
		if id, err := mo.Resolve(element); err != nil || id != 12 {
			t.Errorf("%s: %d %v", element, id, err)
		}
	}
	for element, want := range map[string]string{"13": "no layer 13 in this export", "#": "no element labelled", "12a": "no element labelled", "": "no element labelled"} {
		if id, err := mo.Resolve(element); err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("%q: %d %v, want %q", element, id, err, want)
		}
	}
}

// A label that a view and a view inside it both carry is the outer one's, also when the inner one moves more.
func TestResolveTakesTheOutermostLayerWithALabel(t *testing.T) {
	t.Parallel()
	layer := func(id, parent int64, name string) *Layer {
		l := &Layer{id: id, parent: parent, text: map[string]json.RawMessage{"ax": json.RawMessage(`"` + name + `"`)}}
		if parent != 0 {
			l.text["p"] = json.RawMessage("1")
		}
		return l
	}
	at := func(x float64) *Values { return &Values{0: {F: x}} }
	mo := &Export{LayerOrder: []int64{3, 2, 1}, Frames: []Frame{{T: 0}, {T: 1}},
		Layers: map[int64]*Layer{1: layer(1, 0, "Card"), 2: layer(2, 1, "Row"), 3: layer(3, 2, "Card")},
		Changes: map[int64][]change{1: {{values: at(0)}, {values: at(1), frame: 1}}, 2: {{values: at(0)}},
			3: {{values: at(0)}, {values: at(90), frame: 1}}}}
	if mo.Activity(3) <= mo.Activity(1) {
		t.Fatalf("the inner layer moves %v, the outer %v: the test proves nothing", mo.Activity(3), mo.Activity(1))
	}
	if id, err := mo.Resolve("card"); err != nil || id != 1 {
		t.Fatalf("resolved to %d %v, want the outer layer 1", id, err)
	}
}

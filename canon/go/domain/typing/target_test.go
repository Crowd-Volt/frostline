package typing

import (
	"testing"

	"frostline/domain/observe"
)

func at(node *observe.Node, x, y float64) observe.Node {
	out := *node
	out.Center = []float64{x, y}
	return out
}

func TestTargetViewNamesOnlyANativeInput(t *testing.T) {
	here := func(node observe.Node) observe.Node { return at(&node, 170, 120) }
	native := here(input(3, map[string]any{"fid": 7}))
	wrapper := at(&observe.Node{ID: 2, Class: "FloatingTextField"}, 171, 122)
	web := here(input(4, map[string]any{"fid": 8, "web": true}))
	hosted := here(input(5, map[string]any{"fid": 7}))
	hosted.Synthetic, hosted.PID = "hosted", 77
	for _, c := range []struct { //nolint:govet // read order
		name  string
		nodes []observe.Node
		want  int64
	}{
		{"its own number", []observe.Node{native}, 7},
		{"one field listed twice", []observe.Node{wrapper, native}, 7},
		{"two inputs at one centre", []observe.Node{wrapper, native, here(input(6, map[string]any{"fid": 9}))}, 0},
		{"no input there", []observe.Node{wrapper, at(&native, 170, 400)}, 0},
		{"a web field, with a native input behind it", []observe.Node{web, native}, 0},
		{"a hosted process's field", []observe.Node{hosted, native}, 0},
		{"an observer that numbers no views", []observe.Node{here(input(3, map[string]any{}))}, 0},
	} {
		if got := TargetView(c.nodes, 0); got != c.want {
			t.Errorf("%s: view %d, want %d", c.name, got, c.want)
		}
	}
}

// A field is named by its placeholder, which the observer gives as the value of an empty input, never by what it holds.
func TestPlaceholderOfNeverReadsAFieldsText(t *testing.T) {
	empty, held := input(3, map[string]any{"empty": true}), input(3, map[string]any{"empty": false})
	web := observe.Node{Placeholder: "Search", Value: "typed"}
	if a, b, c := PlaceholderOf(&empty), PlaceholderOf(&held), PlaceholderOf(&web); a != "v" || b != "" || c != "Search" {
		t.Fatalf("%q %q %q", a, b, c)
	}
}

func TestFocusAtNeedsAMarkToSayElsewhere(t *testing.T) {
	target, marked := input(3, map[string]any{"fid": 7}), input(3, map[string]any{"fid": 7, "focus": true})
	other := input(4, map[string]any{"fid": 8, "focus": true})
	hosted := other
	hosted.Synthetic, hosted.PID = "hosted", 77
	web := input(5, map[string]any{"fid": 8, "focus": true, "web": true})
	for _, c := range []struct { //nolint:govet // read order
		name  string
		nodes []observe.Node
		want  FocusPlace
	}{
		{"on it", []observe.Node{marked}, FocusOnTarget},
		{"on it, and another window's input is marked too", []observe.Node{other, marked}, FocusOnTarget},
		{"another input", []observe.Node{target, other}, FocusElsewhere},
		{"none marked", []observe.Node{target}, FocusUnmarked},
		{"a hosted or web mark is not the app's", []observe.Node{target, hosted, web}, FocusUnmarked},
		{"the target left the screen", []observe.Node{other}, FocusUnproved},
	} {
		got, node := FocusAt(c.nodes, 7)
		if got != c.want || (node != nil) != (c.want == FocusElsewhere) {
			t.Errorf("%s: %d %+v, want %d", c.name, got, node, c.want)
		}
	}
	if got, _ := FocusAt([]observe.Node{other}, 0); got != FocusUnproved {
		t.Errorf("no target: %d", got)
	}
}

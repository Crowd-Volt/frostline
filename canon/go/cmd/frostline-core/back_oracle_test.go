package main

import (
	"bytes"
	"encoding/json"
	"maps"
	"math/rand/v2"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"slices"
	"testing"

	"frostline/domain/locator"
	"frostline/domain/model"
	inputverbs "frostline/service/verbs/input"
)

type backCase struct {
	Before      effectNodes       `json:"before"`
	After       effectNodes       `json:"after"`
	Orientation model.Orientation `json:"orientation"`
}

type backAnswer struct {
	Kind      string    `json:"kind"`
	Label     string    `json:"label"`
	Class     string    `json:"cls"`
	ChangedBy string    `json:"changed_by"`
	Center    []float64 `json:"center"`
}

// backNode is randomNode with back controls in and around the navigation bar's leading end.
func backNode(r *rand.Rand) map[string]any {
	node := randomNode(r)
	if r.IntN(2) == 0 {
		return node
	}
	labels := []string{"", "", "Back", "Go back", "chevron.backward", "arrow.left", "chevron.left", "icon  cross", "Dismiss sheet",
		"CANCEL", "Backpack", "Menu", "xmark.circle"}
	classes := []string{"_UIButtonBarButton", "UINavigationBarBackButton", "_UINavigationBarBackIndicatorView", "UIButton", "UILabel"}
	// The zone's edges are inside it.
	x, y := []float64{0, 38, 129.5, 130, 130.5, 300}[r.IntN(6)], []float64{0, 40, 84.2, 120, 150, 150.5, 400}[r.IntN(7)]
	node["cls"], node["label"] = classes[r.IntN(len(classes))], labels[r.IntN(len(labels))]
	node["c"], node["f"] = []float64{x, y}, []float64{x - 20, y - 10, 40, 20}
	node["button"] = r.IntN(2) == 0
	return node
}

func edgeOf(o model.Orientation) (edge, drag []float64) {
	in, out := inputverbs.EdgeDrag(model.Geometry{Width: 402, Height: 874, Orientation: model.Portrait}, o)
	return in[:], out[:]
}

// `back` picks its target and judges its step by rules Go repeats from Python: back_nodes (the last of the preferred
// group), nav_changed with no least number of labels, and the left-edge drag. Random screens go through the real Python
// functions and through the Go tree decoder, and every answer must agree.
func TestBackRulesAgreeWithPython(t *testing.T) {
	t.Parallel()
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	r := rand.New(rand.NewPCG(1764, 15)) //nolint:gosec // seeded so that a failure replays
	screen := func() effectNodes {
		nodes := make(effectNodes, r.IntN(9))
		for i := range nodes {
			nodes[i] = backNode(r)
		}
		return nodes
	}
	cases := make([]backCase, 4000)
	for i := range cases {
		cases[i] = backCase{Before: screen(), Orientation: []model.Orientation{1, 2, 3, 4}[r.IntN(4)]}
		switch r.IntN(4) {
		case 0:
			cases[i].After = slices.Clone(cases[i].Before)
		case 3: // the same labels, one node's id another: a navigation bar's title or a list's id swapped, or neither
			cases[i].After = slices.Clone(cases[i].Before)
			if len(cases[i].After) != 0 {
				at := r.IntN(len(cases[i].After))
				cases[i].After[at] = maps.Clone(cases[i].After[at])
				cases[i].After[at]["id"] = "Swapped"
			}
		case 1:
			cases[i].After = slices.Clone(cases[i].Before)
			if len(cases[i].After) != 0 {
				cases[i].After[r.IntN(len(cases[i].After))] = backNode(r)
			}
		default:
			cases[i].After = screen()
		}
	}
	input, err := json.Marshal(cases)
	if err != nil {
		t.Fatal(err)
	}
	cmd := exec.CommandContext(t.Context(), "python3", "-I", filepath.Join("testdata", "back_oracle.py"), //nolint:gosec // the kit's own oracle
		filepath.Join("..", "..", "..", "stack", "tools"))
	cmd.Stdin = bytes.NewReader(input)
	cmd.Env = append(os.Environ(), "TMPDIR="+t.TempDir())
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	raw, err := cmd.Output()
	if err != nil {
		t.Fatalf("oracle: %v\n%s", err, stderr.String())
	}
	var want []struct {
		Edge    []float64 `json:"edge"`
		Drag    []float64 `json:"drag"`
		Targets [][]any   `json:"targets"`
		backAnswer
	}
	if err := json.Unmarshal(raw, &want); err != nil || len(want) != len(cases) {
		t.Fatalf("oracle output: %v (%d)", err, len(want))
	}
	read := func(nodes effectNodes) []locator.Node {
		raw, err := json.Marshal(nodes)
		if err != nil {
			t.Fatal(err)
		}
		tree := targetTree(t, string(raw[1:len(raw)-1]))
		return tree.LocatorNodes()
	}
	counts := map[string]int{}
	wrong := 0
	for i := range cases {
		before, after := read(cases[i].Before), read(cases[i].After)
		var got backAnswer
		if choices := locator.BackTargets(before); len(choices) != 0 {
			node := &before[choices[0].Index]
			got = backAnswer{Kind: string(choices[0].Kind), Label: node.Label, Class: node.Class, Center: []float64{node.Center.X, node.Center.Y}}
			if got.Label == "" {
				got.Label = node.Text
			}
		}
		// The whole order `back` tries (the flow's back step and `key back` share it), not only the first.
		targets := [][]any{}
		for _, c := range locator.BackTargets(before) {
			n := &before[c.Index]
			name := n.Label
			if name == "" {
				name = n.Text
			}
			targets = append(targets, []any{string(c.Kind), name, n.Class, n.Center.X, n.Center.Y})
		}
		if want[i].Targets == nil {
			want[i].Targets = [][]any{}
		}
		if !reflect.DeepEqual(targets, want[i].Targets) {
			wrong++
			if wrong <= 3 {
				t.Errorf("case %d: go targets %v, python %v", i, targets, want[i].Targets)
			}
		}
		was, now := locator.NavOf(before), locator.NavOf(after)
		got.ChangedBy = locator.NavChanged(&was, &now, 0)
		if !reflect.DeepEqual(got, want[i].backAnswer) {
			wrong++
			if wrong <= 3 {
				data, _ := json.Marshal(cases[i])
				t.Errorf("case %d: go %+v, python %+v\n%s", i, got, want[i].backAnswer, data)
			}
		}
		counts["kind "+got.Kind]++
		counts["changed "+got.ChangedBy]++
		edge, drag := edgeOf(cases[i].Orientation)
		if !slices.Equal(edge, want[i].Edge) || !slices.Equal(drag, want[i].Drag) {
			t.Fatalf("orientation %d: go edge %v drag %v, python %v %v", cases[i].Orientation, edge, drag, want[i].Edge, want[i].Drag)
		}
	}
	if wrong != 0 {
		t.Fatalf("%d of %d cases disagree", wrong, len(cases))
	}
	// A generator that stopped producing an answer would prove nothing about it.
	for _, name := range []string{"kind ", "kind nav-back", "kind back-label", "kind nav-bar-button", "kind nav-bar-button-named",
		"changed ", "changed navigation", "changed labels"} {
		if counts[name] < len(cases)/100 {
			t.Fatalf("%q in %d of %d cases: %v", name, counts[name], len(cases), counts)
		}
	}
}

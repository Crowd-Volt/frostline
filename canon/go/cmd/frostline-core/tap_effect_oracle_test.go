package main

import (
	"bytes"
	"encoding/json"
	"maps"
	"math/rand/v2"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"testing"

	"frostline/domain/locator"
	"frostline/domain/model"
)

type effectNodes []map[string]any

type effectCase struct {
	Before effectNodes `json:"before"`
	After  effectNodes `json:"after"`
	Moving []int64     `json:"moving"`
	// Orientation is the scene's (1 to 4). Nodes and Moving are in display points; X and Y in interface points.
	Orientation model.Orientation `json:"orientation"`
	X           float64           `json:"x"`
	Y           float64           `json:"y"`
}

type effectAnswer struct {
	Target      string `json:"target"`
	NavigatedBy string `json:"navigated_by"`
	Found       bool   `json:"found"`
	Covered     bool   `json:"covered"`
	TreeChanged bool   `json:"tree_changed"`
}

// randomNode draws from small pools, so two screens often share labels, frames overlap and areas tie.
func randomNode(r *rand.Rand) map[string]any {
	labels := []string{"", "", "Back", "Go back", "Close", "Inbox", "Compose", "Settings", "Log In", "Email", "Title", "9:41",
		"3 of 3 Wi-Fi bars", "chevron.left", "0:42"}
	classes := []string{"UIButton", "UILabel", "UIView", "_UIButtonBarButton", "_UIStatusBarTimeItemView", "UISwitch", "UINavigationBar",
		"UITableView"}
	pick := func(pool []string) string { return pool[r.IntN(len(pool))] }
	x, y := []float64{0, 20, 150, 300}[r.IntN(4)], []float64{0, 10, 44, 300, 480, 700}[r.IntN(6)]
	w, h := []float64{44, 100, 402}[r.IntN(3)], []float64{22, 44, 200}[r.IntN(3)]
	class := pick(classes)
	if class == "_UIStatusBarTimeItemView" {
		// UIKit's status bar is above the content rows, where no loop region starts. (Python marks the status bar after it
		// drops the moving region and Go before, which differ only if that region covers a status-bar class node.)
		y, h = 0, 22
	}
	node := map[string]any{"cls": class, "label": pick(labels), "f": []float64{x, y, w, h}, "c": []float64{x + w/2, y + h/2}}
	if r.IntN(10) != 0 {
		node["vis"] = true
	} else {
		node["vis"] = false
	}
	if r.IntN(3) == 0 { // a bar's title or a list's id, swapped or kept between two screens
		node["id"] = pick([]string{"Inbox", "Settings"})
	}
	switch r.IntN(6) {
	case 0:
		node["button"] = true
	case 1:
		node["text"] = pick(labels)
	case 2:
		node["value"] = strconv.Itoa(r.IntN(2))
	case 3:
		node["hit"] = r.IntN(2) == 0
	case 4:
		node["selected"] = true
	}
	return node
}

func randomEffectCase(r *rand.Rand) effectCase {
	screen := func(n int) effectNodes {
		nodes := make(effectNodes, n)
		for i := range nodes {
			nodes[i] = randomNode(r)
		}
		return nodes
	}
	c := effectCase{Orientation: model.Portrait, Before: screen(r.IntN(9)), X: []float64{10, 60, 200, 320}[r.IntN(4)], Y: []float64{15, 60, 320, 500, 710}[r.IntN(5)]}
	switch r.IntN(4) {
	case 0: // the same screen in another order
		c.After = slices.Clone(c.Before)
		r.Shuffle(len(c.After), func(i, j int) { c.After[i], c.After[j] = c.After[j], c.After[i] })
	case 1: // one node differs
		c.After = slices.Clone(c.Before)
		if len(c.After) != 0 {
			i := r.IntN(len(c.After))
			changed := maps.Clone(c.After[i])
			other := randomNode(r)
			key := []string{"label", "value", "f", "vis", "cls"}[r.IntN(5)]
			if value, ok := other[key]; ok {
				changed[key] = value
			}
			c.After[i] = changed
		}
	default:
		c.After = screen(r.IntN(9))
	}
	if r.IntN(3) == 0 {
		// A landscape or upside-down scene: the nodes are placed in interface points and sent as the display has them.
		c.Orientation = []model.Orientation{model.UpsideDown, model.LandscapeRight, model.LandscapeLeft}[r.IntN(3)]
		c.Before, c.After = onDisplay(c.Orientation, c.Before), onDisplay(c.Orientation, c.After)
	}
	if r.IntN(3) == 0 {
		c.Moving = []int64{0, []int64{0, 100, 300}[r.IntN(3)], 402, []int64{64, 200, 480}[r.IntN(3)]}
	}
	return c
}

// onDisplay places nodes drawn in interface points of o onto the 402x874 portrait display (Python's to_display).
func onDisplay(o model.Orientation, nodes effectNodes) effectNodes {
	const width, height = 402.0, 874.0
	point := func(x, y float64) (float64, float64) {
		switch o {
		case model.LandscapeRight:
			return width - y, x
		case model.LandscapeLeft:
			return y, height - x
		case model.UpsideDown:
			return width - x, height - y
		case model.Portrait:
		}
		return x, y
	}
	out := make(effectNodes, len(nodes))
	for i, node := range nodes {
		turned := maps.Clone(node)
		f, frame := node["f"].([]float64)
		c, centre := node["c"].([]float64)
		if !frame || !centre {
			panic("a generated node has a frame and a centre")
		}
		x0, y0 := point(f[0], f[1])
		x1, y1 := point(f[0]+f[2], f[1]+f[3])
		cx, cy := point(c[0], c[1])
		turned["f"] = []float64{min(x0, x1), min(y0, y1), max(x0, x1) - min(x0, x1), max(y0, y1) - min(y0, y1)}
		turned["c"] = []float64{cx, cy}
		out[i] = turned
	}
	return out
}

func goEffectAnswer(t *testing.T, c *effectCase) effectAnswer {
	t.Helper()
	display := model.Geometry{Width: 402, Height: 874, Orientation: model.Portrait}
	read := func(nodes effectNodes) (elements []locator.Element, signature [32]byte, nav []locator.Node) {
		if nodes == nil {
			nodes = effectNodes{}
		}
		raw, err := json.Marshal(nodes)
		if err != nil {
			t.Fatal(err)
		}
		tree := targetTree(t, string(raw[1:len(raw)-1]))
		screen := screenOf(&tree, display, c.Orientation)
		return screen.Elements, screen.Signature, screen.Nodes
	}
	beforeElements, beforeSignature, beforeNodes := read(c.Before)
	_, afterSignature, afterNodes := read(c.After)
	var moving *model.Rect
	if c.Moving != nil {
		turned := display.InterfaceRect(c.Orientation,
			model.Rect{X: c.Moving[0], Y: c.Moving[1], Width: c.Moving[2], Height: c.Moving[3], Space: model.SpaceDisplay})
		moving = &turned
	}
	element, found := locator.At(beforeElements, c.X, c.Y)
	was, now := locator.NavOf(locator.Outside(beforeNodes, moving)), locator.NavOf(locator.Outside(afterNodes, moving))
	return effectAnswer{Found: found, Covered: element.Covered, Target: element.Name,
		TreeChanged: beforeSignature != afterSignature, NavigatedBy: locator.NavChanged(&was, &now, 2)}
}

// The reply's target, target_hittable, covered, tree_changed and navigated come from rules Go repeats from Python. Random
// screens go through the real Python functions and through the Go tree decoder, and every answer must agree.
func TestTapEffectRulesAgreeWithPython(t *testing.T) {
	t.Parallel()
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	r := rand.New(rand.NewPCG(1633, 1)) //nolint:gosec // seeded so that a failure replays
	cases := make([]effectCase, 4000)
	for i := range cases {
		cases[i] = randomEffectCase(r)
	}
	input, err := json.Marshal(cases)
	if err != nil {
		t.Fatal(err)
	}
	cmd := exec.CommandContext(t.Context(), "python3", "-I", filepath.Join("testdata", "tap_effect_oracle.py"), //nolint:gosec // the kit's own oracle
		filepath.Join("..", "..", "..", "stack", "tools"))
	cmd.Stdin = bytes.NewReader(input)
	cmd.Env = append(os.Environ(), "TMPDIR="+t.TempDir())
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	raw, err := cmd.Output()
	if err != nil {
		t.Fatalf("oracle: %v\n%s", err, stderr.String())
	}
	var want []effectAnswer
	if err := json.Unmarshal(raw, &want); err != nil || len(want) != len(cases) {
		t.Fatalf("oracle output: %v (%d)", err, len(want))
	}
	var found, changed, navigated, wrong int
	for i := range cases {
		got := goEffectAnswer(t, &cases[i])
		if got != want[i] {
			wrong++
			if wrong <= 3 {
				data, _ := json.Marshal(cases[i])
				t.Errorf("case %d: go %+v, python %+v\n%s", i, got, want[i], data)
			}
		}
		if want[i].Found {
			found++
		}
		if want[i].TreeChanged {
			changed++
		}
		if want[i].NavigatedBy != "" {
			navigated++
		}
	}
	if wrong != 0 {
		t.Fatalf("%d of %d cases disagree", wrong, len(cases))
	}
	// A generator that stopped producing both answers would prove nothing.
	for name, n := range map[string]int{"found": found, "tree changed": changed, "navigated": navigated} {
		if n < len(cases)/10 || n > len(cases)*9/10 {
			t.Fatalf("%s in %d of %d cases", name, n, len(cases))
		}
	}
}

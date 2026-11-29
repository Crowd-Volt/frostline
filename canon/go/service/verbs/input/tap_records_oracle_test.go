package inputverbs

import (
	"bytes"
	"cmp"
	"encoding/json"
	"fmt"
	"math/rand/v2"
	"os/exec"
	"path/filepath"
	"reflect"
	"strconv"
	"testing"

	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/observe"
)

type recordsCase struct {
	Typed       string             `json:"typed,omitempty"`
	Seed        string             `json:"seed,omitempty"`
	SeedSalt    string             `json:"seed_salt"`
	Salt        string             `json:"salt"`
	Nodes       []map[string]any   `json:"nodes"`
	Target      [2]observe.PyFloat `json:"target"`
	TargetAt    [2]observe.PyFloat `json:"target_at"`
	Orientation model.Orientation  `json:"orientation"`
	Known       bool               `json:"known"`
}

type recordsAnswer struct {
	Echo    []any     `json:"echo"`
	File    string    `json:"file"`
	Display []float64 `json:"display"`
}

// names that exercise the fold and the escapes: full case folding, quotes and spaces, characters outside the BMP, controls.
func recordsNames() []string {
	return []string{"Log In", "log in", "LOG IN", "Stra\u00dfe", "STRASSE", "\u0130stanbul", "\u01c5", "\u03a3\u038a\u03a3\u03a5\u03a6\u039f\u03a3 \u0391\u03a3", "x\u00a0y", "\u2019quoted\u2019", "\u201ctwo\u201d", "a\u2009b", "emoji \U0001f600", "tab\there", "ctrl\u001f", "del\u007f", "\u13a0\u13a1", "\ufb01ne", "\u0149", "line\u2028sep", "  padded  ", "\u001c\u001dfs", "\u0130\u0131", "\uff21", "9:41", "back\\slash", "quo\"te", "\u00df\u0307", "\u1e9e", "\u01f0", "\u03a9", "\u03c2", "x\u0000y", "\u0085nel\u0085"}
}

func randomRecordsCase(r *rand.Rand) recordsCase {
	pick := func(pool []string) string { return pool[r.IntN(len(pool))] }
	c := recordsCase{SeedSalt: fmt.Sprintf("%032x", r.Uint64()), Salt: fmt.Sprintf("%032x", r.Uint64()), Known: r.IntN(8) != 0,
		Orientation: model.Orientations()[r.IntN(4)],
		Target:      [2]observe.PyFloat{observe.PyFloat(float64(r.IntN(402)) + 0.5*float64(r.IntN(2))), observe.PyFloat(float64(r.IntN(874)) / 4)}}
	c.TargetAt = c.Target
	if r.IntN(3) == 0 {
		c.Typed = pick(recordsNames())
		c.Seed = string(typedRecord(nil, true, &TypedEcho{Text: c.Typed}, c.SeedSalt))
	}
	for range r.IntN(14) {
		node := map[string]any{}
		for _, key := range []string{"label", "text", "id", "cls"} {
			// The observer omits an identifier a node has none of, and always sends its class: never an empty one.
			if value := pick(append([]string{"", "UIButton", "UILabel", "login_button"}, recordsNames()...)); r.IntN(3) != 0 && (value != "" || key == "label" || key == "text") {
				node[key] = value
			}
		}
		switch r.IntN(8) {
		case 0:
			node["vis"] = false
		case 1: // no vis at all: Python reads it as not visible
		default:
			node["vis"] = true
		}
		c.Nodes = append(c.Nodes, node)
	}
	if c.Nodes == nil {
		c.Nodes = []map[string]any{}
	}
	return c
}

// namesOf is what the Go tap keeps of a screen, by the rule validated.Tree.Named applies to the observer's nodes (adapters/guest
// tests it; this package may not import it): a node counts when it is visible, and is named by its label, else text, else id.
func namesOf(nodes []map[string]any) []locator.Named {
	var named []locator.Named
	for _, node := range nodes {
		text := func(key string) string { value, _ := node[key].(string); return value }
		if visible, _ := node["vis"].(bool); visible {
			if name := cmp.Or(text("label"), text("text"), text("id")); name != "" {
				named = append(named, locator.Named{Name: name, Class: text("cls"), ID: text("id")})
			}
		}
	}
	return named
}

// The last-action record, the fold behind its fingerprints and to_display are Python's own: random screens go through the real
// remember_action (its file, byte for byte) and fold_label (over every code point), and through the Go code.
func TestRunRecordsAgreeWithPython(t *testing.T) {
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	r := rand.New(rand.NewPCG(7, 11)) //nolint:gosec // a seeded generator: the cases must repeat
	cases := make([]recordsCase, 300)
	for i := range cases {
		cases[i] = randomRecordsCase(r)
	}
	input, err := json.Marshal(map[string]any{"cases": cases})
	if err != nil {
		t.Fatal(err)
	}
	cmd := exec.CommandContext(t.Context(), "python3", "-I", filepath.Join("testdata", "tap_records_oracle.py"), //nolint:gosec // the kit's own oracle
		filepath.Join("..", "..", "..", "..", "stack", "tools"))
	cmd.Stdin = bytes.NewReader(input)
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	data, err := cmd.Output()
	if err != nil {
		t.Fatalf("oracle: %v\n%s", err, stderr.String())
	}
	var want struct {
		Fold  map[string]string `json:"fold"`
		Cases []recordsAnswer   `json:"cases"`
	}
	if err = json.Unmarshal(data, &want); err != nil {
		t.Fatal(err)
	}
	for i := range cases {
		c, answer := &cases[i], &want.Cases[i]
		var previous []byte
		if c.Seed != "" {
			previous = []byte(c.Seed)
			var seed struct {
				Echo []any `json:"echo"`
			}
			if err := json.Unmarshal(previous, &seed); err != nil || !reflect.DeepEqual(seed.Echo, answer.Echo) {
				t.Errorf("case %d: typed %+q: go echo %v, python %v", i, c.Typed, seed.Echo, answer.Echo)
			}
		}
		var names []locator.Named
		if c.Known {
			names = namesOf(c.Nodes)
		}
		got := actionRecord(names, c.Known, previous, &[2]float64{float64(c.Target[0]), float64(c.Target[1])}, "tap", func() string { return c.Salt })
		if string(got) != answer.File {
			t.Errorf("case %d: go\n%s\npython\n%s\nnodes %v", i, got, answer.File, c.Nodes)
		}
		point := model.Point{X: float64(c.TargetAt[0]), Y: float64(c.TargetAt[1]), Space: model.SpaceInterface}
		display := tapTarget(point, model.Geometry{Width: 402, Height: 874, Orientation: c.Orientation})
		if display[0] != answer.Display[0] || display[1] != answer.Display[1] {
			t.Errorf("case %d: orientation %d point %v: go %v, python %v", i, c.Orientation, c.TargetAt, display, answer.Display)
		}
	}
	for cp := rune(0); cp < 0x110000; cp++ {
		if cp >= 0xD800 && cp < 0xE000 {
			continue
		}
		expected := string(cp)
		if folded, ok := want.Fold[strconv.Itoa(int(cp))]; ok {
			expected = folded
		}
		if got := observe.FoldLabel(string(cp)); got != expected {
			t.Errorf("fold_label(U+%04X): go %+q, python %+q", cp, got, expected)
		}
	}
}

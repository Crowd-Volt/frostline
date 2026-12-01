package inputverbs

import (
	"cmp"
	"encoding/json"
	"os"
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

// The last-action record, the fold behind its fingerprints and to_display were Python's (frostline_core.remember_action,
// fold_label, to_display): 300 random screens and every code point were recorded from them once, and the Go code answers the
// same, byte for byte. testdata/tap_records_golden.json is the recording (the Python is gone: this is now the contract).
func TestRunRecordsAgreeWithTheRecordedPython(t *testing.T) {
	data, err := os.ReadFile(filepath.Join("testdata", "tap_records_golden.json"))
	if err != nil {
		t.Fatal(err)
	}
	var golden struct {
		Fold    map[string]string `json:"fold"`
		Cases   []recordsCase     `json:"cases"`
		Answers []recordsAnswer   `json:"answers"`
	}
	if err = json.Unmarshal(data, &golden); err != nil || len(golden.Cases) != len(golden.Answers) || len(golden.Cases) == 0 {
		t.Fatalf("the recording: %v (%d cases, %d answers)", err, len(golden.Cases), len(golden.Answers))
	}
	cases, want := golden.Cases, &golden
	for i := range cases {
		c, answer := &cases[i], &want.Answers[i]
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

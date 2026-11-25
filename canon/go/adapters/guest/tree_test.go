package guest

import (
	"errors"
	"strings"
	"testing"

	"frostline/domain/observe"
)

func TestDecodeTree(t *testing.T) {
	data := []byte(`{"status":"ok","nodes":[{"i":0,"p":-1,"cls":"View"},{"i":1,"p":0,"d":1,"label":"Hi\u001b","f":[20,40,60,80],"c":[50,80],"vis":true}]}`)
	tree, err := decodeTree(data)
	if err != nil || len(tree.Nodes) != 2 || tree.Nodes[1].Label != "Hi\x1b" {
		t.Fatalf("tree: %+v, %v", tree, err)
	}
}

func TestTreeKeepsRawLabelsAndEscapesOutputs(t *testing.T) {
	data := []byte(`{"status":"ok","nodes":[{"i":0,"p":-1,"label":"Line one\nLine\ttwo","button":true,"vis":true,"c":[50,80],"f":[20,40,60,80]}]}`)
	checked, err := ValidateTree(data)
	if err != nil {
		t.Fatal(err)
	}
	tree, _ := checked.Value()
	opts := observe.LabelOptions{Width: 402, Height: 874}
	rows, err := tree.RefRows(opts, "buttons", 3)
	if err != nil || len(rows) != 1 || rows[0].Label == nil || *rows[0].Label != "Line one\nLine\ttwo" {
		t.Fatalf("ref rows must keep the guest label for the legacy resolver: %+v, %v", rows, err)
	}
	if got := rows[0].Terminal().Label; *got != "Line oneLinetwo" {
		t.Fatalf("terminal row label = %q", *got)
	}
	if got := tree.Labels(opts).Labels[0].Label; got != "Line oneLinetwo" {
		t.Fatalf("summary label = %q", got)
	}
	matches := tree.MatchLabels("Line one\nLine\ttwo", false, opts)
	if len(matches) != 1 || matches[0].Label != "Line oneLinetwo" {
		t.Fatalf("matching must see the raw label and report the safe one: %+v", matches)
	}
}

func TestDecodeRejectsInvalidTree(t *testing.T) {
	for name, raw := range map[string]string{
		"duplicate":              `{"status":"ok","status":"ok"}`,
		"case collision":         `{"status":"ok","STATUS":"ok"}`,
		"unicode fold collision": `{"status":"ok","ſtatus":"ok"}`,
		"not ok":                 `{"status":"error","nodes":[]}`,
		"nodes not a list":       `{"status":"ok","nodes":{}}`,
		"bad alert":              `{"status":"ok","nodes":[],"system_alert":{"title":5}}`,
		"trailing":               `{"status":"ok"}{}`,
		"too deep":               `{"status":"ok","extra":` + strings.Repeat("[", maxJSONDepth+1) + "0" + strings.Repeat("]", maxJSONDepth+1) + "}",
	} {
		t.Run(name, func(t *testing.T) {
			if _, err := decodeTree([]byte(raw)); !errors.Is(err, ErrInvalidTree) {
				t.Fatalf("invalid AX reply: %v", err)
			}
		})
	}
}

func TestTreePreservesImmutableSystemAlert(t *testing.T) {
	data := []byte(`{"status":"ok","nodes":[],"system_alert":{"title":"Permission","message":"Allow notifications?","buttons":["Allow","Don't Allow"],"serial":1}}`)
	tree, err := ValidateTree(data)
	if err != nil {
		t.Fatal(err)
	}
	value, ok := tree.Value()
	if !ok {
		t.Fatal("missing validated tree")
	}
	first := value.Labels(observe.LabelOptions{})
	if first.SystemAlert == nil || first.SystemAlert.Title != "Permission" || first.SystemAlert.Buttons[0] != "Allow" {
		t.Fatalf("alert was lost: %+v", first)
	}
	first.SystemAlert.Buttons[0] = "changed"
	second := value.Labels(observe.LabelOptions{})
	if second.SystemAlert.Buttons[0] != "Allow" {
		t.Fatal("consumer modified validated alert")
	}
}

// One odd node never rejects the rest of the tree. Each case is kept, normalized
// or dropped as the legacy reader would have handled it, and recorded.
func TestOddNodesAreSkippedOrKeptAndRecorded(t *testing.T) {
	good := `{"i":9,"p":-1,"label":"Good","button":true,"vis":true,"c":[50,80],"f":[20,40,60,80]}`
	for name, tc := range map[string]struct {
		afterRecord func(t *testing.T, nodes []observe.Node)
		node        string
		reason      string
		wantNodes   int
		dropped     bool
	}{
		"parent cycle":       {node: `{"i":1,"p":1}`, wantNodes: 2},
		"parent after child": {node: `{"i":1,"p":7}`, wantNodes: 2},
		"duplicate id":       {node: `{"i":9,"p":-1}`, wantNodes: 2},
		"negative id":        {node: `{"i":-4,"p":-9,"d":-1}`, wantNodes: 2},
		"negative size":      {node: `{"i":2,"p":-1,"f":[1,2,-3,4]}`, wantNodes: 2},
		"wrong frame length": {node: `{"i":2,"p":-1,"label":"x","f":[1,2,3]}`, reason: observe.SkipFrameArity, wantNodes: 2,
			afterRecord: func(t *testing.T, nodes []observe.Node) {
				if nodes[0].Frame != nil {
					t.Fatalf("frame kept: %v", nodes[0].Frame)
				}
			}},
		"long center": {node: `{"i":2,"p":-1,"c":[10,20,30]}`, reason: observe.SkipCenterArity, wantNodes: 2,
			afterRecord: func(t *testing.T, nodes []observe.Node) {
				if len(nodes[0].Center) != 2 || nodes[0].Center[1] != 20 {
					t.Fatalf("center %v", nodes[0].Center)
				}
			}},
		"short center":    {node: `{"i":2,"p":-1,"c":[10]}`, reason: observe.SkipCenterArity, dropped: true, wantNodes: 1},
		"overflow number": {node: `{"i":2,"p":-1,"c":[1e900,2]}`, reason: observe.SkipMalformed, dropped: true, wantNodes: 1},
		"huge coordinate": {node: `{"i":2,"p":-1,"c":[1e9,2]}`, reason: observe.SkipCoordinateRange, dropped: true, wantNodes: 1},
		"huge frame":      {node: `{"i":2,"p":-1,"f":[0,0,1e9,2]}`, reason: observe.SkipCoordinateRange, dropped: true, wantNodes: 1},
		"wrong type":      {node: `{"i":2,"p":-1,"label":5}`, reason: observe.SkipMalformed, dropped: true, wantNodes: 1},
		"id out of range": {node: `{"i":99999999999,"p":-1}`, reason: observe.SkipMalformed, dropped: true, wantNodes: 1},
		"not an object":   {node: `null`, reason: observe.SkipMalformed, dropped: true, wantNodes: 1},
		"a number":        {node: `7`, reason: observe.SkipMalformed, dropped: true, wantNodes: 1},
		"a list":          {node: `[1]`, reason: observe.SkipMalformed, dropped: true, wantNodes: 1},
	} {
		t.Run(name, func(t *testing.T) {
			tree, err := decodeTree([]byte(`{"status":"ok","nodes":[` + tc.node + `,` + good + `]}`))
			if err != nil {
				t.Fatalf("one odd node rejected the tree: %v", err)
			}
			if len(tree.Nodes) != tc.wantNodes || tree.Nodes[len(tree.Nodes)-1].Label != "Good" {
				t.Fatalf("nodes kept: %+v", tree.Nodes)
			}
			if tc.reason == "" {
				if len(tree.Skipped) != 0 {
					t.Fatalf("recorded a kept node: %+v", tree.Skipped)
				}
			} else if len(tree.Skipped) != 1 || tree.Skipped[0].Reason != tc.reason || tree.Skipped[0].Dropped != tc.dropped || tree.Skipped[0].Index != 0 {
				t.Fatalf("record: %+v", tree.Skipped)
			}
			if tc.afterRecord != nil {
				tc.afterRecord(t, tree.Nodes)
			}
		})
	}
}

func TestSkippedNodesAreCountedInTheLabelSummary(t *testing.T) {
	checked, err := ValidateTree([]byte(`{"status":"ok","nodes":[7,{"i":1,"p":-1,"c":[1e9,2]},{"i":2,"p":-1,"f":[1,2,3]},
		{"i":3,"p":-1,"label":"Good","button":true,"vis":true,"c":[50,80],"f":[20,40,60,80]}]}`))
	if err != nil {
		t.Fatal(err)
	}
	tree, _ := checked.Value()
	summary := tree.Labels(observe.LabelOptions{Width: 402, Height: 874})
	if summary.Skipped != 2 || len(summary.Labels) != 1 || len(tree.Skipped()) != 3 {
		t.Fatalf("summary %+v, record %+v", summary, tree.Skipped())
	}
}

func TestTreeSkippedListIsACopy(t *testing.T) {
	checked, _ := ValidateTree([]byte(`{"status":"ok","nodes":[7]}`))
	tree, _ := checked.Value()
	tree.Skipped()[0].Reason = "changed"
	if tree.Skipped()[0].Reason != observe.SkipMalformed {
		t.Fatal("the recorded list is mutable")
	}
}

// Ruling 36, rule 3, for the tree reader: a huge reply, a huge line (one node with a megabyte label), invalid UTF-8, too
// many nodes and a flood of odd nodes each end in a bounded answer: refused whole, or kept with every odd node recorded.
func TestTreeReaderSurvivesHostileReplies(t *testing.T) {
	over := `{"status":"ok","nodes":[],"pad":"` + strings.Repeat("a", maxReplyBytes) + `"}`
	if _, err := decodeTree([]byte(over)); !errors.Is(err, ErrInvalidTree) {
		t.Errorf("a reply over the byte budget: %v", err)
	}
	if _, err := decodeTree([]byte("{\"status\":\"ok\",\"nodes\":[{\"label\":\"a\xff\xfe\"}]}")); !errors.Is(err, ErrInvalidTree) {
		t.Errorf("invalid UTF-8: %v", err)
	}
	line := `{"status":"ok","nodes":[{"i":1,"c":[1,2],"label":"` + strings.Repeat("x", 3<<20) + `"}]}`
	decoded, err := decodeTree([]byte(line))
	if err != nil || len(decoded.Nodes) != 1 {
		t.Fatalf("one node with a 3 MiB label inside the budget: %v", err)
	}
	var many strings.Builder
	many.WriteString(`{"status":"ok","nodes":[`)
	for i := 0; i <= maxNodes; i++ {
		if i > 0 {
			many.WriteByte(',')
		}
		many.WriteString("{}")
	}
	many.WriteString("]}")
	if _, err = decodeTree([]byte(many.String())); !errors.Is(err, ErrInvalidTree) {
		t.Errorf("more nodes than the ceiling: %v", err)
	}
	var odd strings.Builder
	odd.WriteString(`{"status":"ok","nodes":[`)
	for i := 0; i < 50_000; i++ {
		if i > 0 {
			odd.WriteByte(',')
		}
		odd.WriteString(`5`) // not an object
	}
	odd.WriteString("]}")
	decoded, err = decodeTree([]byte(odd.String()))
	if err != nil || len(decoded.Skipped) != 50_000 || len(decoded.Nodes) != 0 {
		t.Fatalf("a flood of odd nodes: %v, %d recorded", err, len(decoded.Skipped))
	}
}

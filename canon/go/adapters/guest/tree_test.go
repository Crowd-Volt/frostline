package guest

import (
	"errors"
	"reflect"
	"slices"
	"strings"
	"testing"

	"frostline/adapters/guest/validated"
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

func TestLocatorNodesMarkTransientUIAsPythonDoes(t *testing.T) {
	data := []byte(`{"status":"ok","nodes":[
		{"i":0,"p":-1,"cls":"UIWindow"},
		{"i":1,"p":0,"cls":"UIButton","label":"Log In","vis":true,"c":[200,800],"f":[24,776,354,44],"button":true},
		{"i":2,"p":0,"cls":"UIEditMenuInteractionView","vis":true,"c":[200,300],"f":[0,280,400,40]},
		{"i":3,"p":2,"cls":"UILabel","label":"Look Around","vis":true,"c":[200,300],"f":[0,280,100,40]},
		{"i":4,"p":0,"cls":"UIKeyboardImpl","vis":true,"c":[200,700],"f":[0,600,400,260]},
		{"i":5,"p":4,"cls":"UIKBKeyView","label":"q","vis":true,"c":[20,640],"f":[0,620,40,50]},
		{"i":6,"p":0,"cls":"UILabel","label":"Copy","vis":true,"c":[100,100],"f":[80,90,40,20]}
	]}`)
	checked, err := ValidateTree(data)
	if err != nil {
		t.Fatal(err)
	}
	tree, _ := checked.Value()
	got := map[string]bool{}
	for _, n := range tree.LocatorNodes() {
		got[n.Label+"/"+n.Class] = n.Transient
	}
	want := map[string]bool{
		"Log In/UIButton":            false, // an ordinary button
		"/UIEditMenuInteractionView": true,  // an edit menu itself
		"Look Around/UILabel":        true,  // under an edit menu
		"/UIKeyboardImpl":            true,  // the keyboard
		"q/UIKBKeyView":              true,  // a key under it
		"Copy/UILabel":               true,  // an edit-menu word, wherever it sits
	}
	for key, transient := range want {
		if has, ok := got[key]; !ok || has != transient {
			t.Errorf("%s: transient = %v (present %v), want %v", key, has, ok, transient)
		}
	}
}

func TestLocatorNodesAParentLoopDoesNotHang(t *testing.T) {
	data := []byte(`{"status":"ok","nodes":[
		{"i":1,"p":2,"cls":"UIView","label":"A","vis":true,"c":[1,1],"f":[0,0,2,2]},
		{"i":2,"p":1,"cls":"UIView","label":"B","vis":true,"c":[2,2],"f":[0,0,2,2]}
	]}`)
	checked, err := ValidateTree(data)
	if err != nil {
		t.Skipf("validation refuses a parent loop: %v", err)
	}
	tree, _ := checked.Value()
	for _, n := range tree.LocatorNodes() {
		if n.Transient {
			t.Errorf("%s: a loop of plain views is not transient", n.Label)
		}
	}
}

func TestLocatorNodesMarkTheStatusBarAsPythonDoes(t *testing.T) {
	data := []byte(`{"status":"ok","nodes":[
		{"i":0,"p":-1,"cls":"UIWindow"},
		{"i":1,"p":0,"cls":"_UIStatusBarTimeItemView","label":"x","vis":true,"c":[68,31],"f":[40,20,56,22]},
		{"i":2,"p":0,"cls":"UILabel","label":"5:57 PM","vis":true,"c":[68,31],"f":[40,20,56,22]},
		{"i":3,"p":0,"cls":"UIImageView","label":"3 of 3 Wi-Fi bars","vis":true,"c":[309,31],"f":[290,20,40,22]},
		{"i":4,"p":0,"cls":"UIView","label":"Wi-Fi","vis":true,"c":[200,45],"f":[100,30,200,30]},
		{"i":5,"p":0,"cls":"UILabel","label":"0:59","vis":true,"c":[200,700],"f":[100,690,100,20]},
		{"i":6,"p":0,"cls":"MyStatusBarCard","label":"Card","vis":true,"c":[200,300],"f":[0,280,400,40]},
		{"i":7,"p":0,"cls":"UIStatusBar_Modern","label":"y","vis":true,"c":[200,500],"f":[0,480,400,40]}
	]}`)
	checked, err := ValidateTree(data)
	if err != nil {
		t.Fatal(err)
	}
	tree, _ := checked.Value()
	want := map[string]bool{
		"x":                 true,  // a UIKit status bar class, whatever its name
		"5:57 PM":           true,  // a clock above the title zone (U+202F before PM)
		"3 of 3 Wi-Fi bars": true,  // the Wi-Fi item
		"Wi-Fi":             false, // a title at y 45 is the app's
		"0:59":              false, // a countdown in the content
		"Card":              false, // a class that only contains StatusBar
		"y":                 true,  // UIStatusBar prefix
	}
	got := map[string]bool{}
	for _, n := range tree.LocatorNodes() {
		got[n.Label] = n.StatusBar
	}
	for label, status := range want {
		if has, ok := got[label]; !ok || has != status {
			t.Errorf("%q: StatusBar = %v (present %v), want %v", label, has, ok, status)
		}
	}
}

func TestLocatorNodesTreatSnackbarsAndToastsAsTransient(t *testing.T) {
	data := []byte(`{"status":"ok","nodes":[
		{"i":0,"p":-1,"cls":"RCTSnackbarView","vis":true,"c":[1,1],"f":[0,0,2,2]},
		{"i":1,"p":0,"cls":"UILabel","label":"Undo","vis":true,"c":[1,1],"f":[0,0,2,2]},
		{"i":2,"p":-1,"cls":"UIToastLabel","label":"Saved","vis":true,"c":[2,2],"f":[0,0,2,2]}
	]}`)
	checked, err := ValidateTree(data)
	if err != nil {
		t.Fatal(err)
	}
	tree, _ := checked.Value()
	for _, n := range tree.LocatorNodes() {
		if !n.Transient {
			t.Errorf("%s/%s: not transient", n.Label, n.Class)
		}
	}
}

func TestLocatorNodesCarryTheirFrame(t *testing.T) {
	checked, err := ValidateTree([]byte(`{"status":"ok","nodes":[
		{"i":0,"p":-1,"cls":"UIButton","label":"Back","vis":true,"c":[40,80],"f":[24,64,32,32],"button":true}]}`))
	if err != nil {
		t.Fatal(err)
	}
	tree, _ := checked.Value()
	nodes := tree.LocatorNodes()
	if len(nodes) != 1 || len(nodes[0].Frame) != 4 || nodes[0].Frame[0] != 24 || nodes[0].Frame[3] != 32 {
		t.Fatalf("frame lost: %+v", nodes)
	}
	nodes[0].Frame[0] = 99
	again := tree.LocatorNodes()
	if again[0].Frame[0] != 24 {
		t.Fatal("a caller changed the tree through the node's frame")
	}
}

// soak 11-25 (B18): the observer says when it cut a tree read at its limits. Its truncated is 1 or 0 (an int expression in
// Objective-C); a boolean is read too; the counts are advice for the reply's words, and a field of the wrong type is ignored
// without failing the tree.
func TestTreeReadsTheObserversCutReport(t *testing.T) {
	tree := func(extra string) *observe.TreeCut {
		t.Helper()
		decoded, err := decodeTree([]byte(`{"status":"ok","nodes":[{"i":0,"c":[1,2]}]` + extra + `}`))
		if err != nil {
			t.Fatalf("%s: %v", extra, err)
		}
		return decoded.Cut
	}
	if cut := tree(`,"truncated":1,"cap_nodes":5000,"cap_visited":30000,"frontmost_nodes":43`); cut == nil || cut.CapNodes != 5000 || cut.CapVisited != 30000 || cut.Frontmost == nil || *cut.Frontmost != 43 {
		t.Errorf("a cut read with its counts: %+v", cut)
	}
	if cut := tree(`,"truncated":true`); cut == nil || cut.Frontmost != nil || cut.CapNodes != 0 {
		t.Errorf("true with no counts is an older observer's report: %+v", cut)
	}
	if cut := tree(`,"truncated":1,"frontmost_nodes":0`); cut == nil || cut.Frontmost == nil || *cut.Frontmost != 0 {
		t.Errorf("zero frontmost nodes is said: %+v", cut)
	}
	for name, extra := range map[string]string{
		"absent": ``, "zero": `,"truncated":0`, "false": `,"truncated":false`, "null": `,"truncated":null`, "two": `,"truncated":2`,
		"a string": `,"truncated":"1"`, "a list": `,"truncated":[1]`, "an object": `,"truncated":{"a":1}`, "negative": `,"truncated":-1`,
	} {
		if cut := tree(extra); cut != nil {
			t.Errorf("%s: a read that was not cut: %+v", name, cut)
		}
	}
	for name, extra := range map[string]string{
		"a string": `,"cap_nodes":"5000","cap_visited":"x","frontmost_nodes":"7"`, "negative": `,"cap_nodes":-1,"cap_visited":-5,"frontmost_nodes":-3`,
		"huge": `,"cap_nodes":1e300,"cap_visited":99999999999,"frontmost_nodes":9007199254740993`, "a float": `,"cap_nodes":5000.5,"frontmost_nodes":1.5`,
		"null": `,"cap_nodes":null,"frontmost_nodes":null`, "a list": `,"cap_nodes":[1],"frontmost_nodes":{"a":1}`,
	} {
		cut := tree(`,"truncated":1` + extra)
		if cut == nil || cut.CapNodes != 0 || cut.CapVisited != 0 || cut.Frontmost != nil {
			t.Errorf("%s: unusable counts are left out and the cut is still said: %+v", name, cut)
		}
	}
}

// A node another window covers names what takes the touch: the node the observer says receives it, else the view's class.
func TestElementsNameWhatCoversThem(t *testing.T) {
	data := []byte(`{"status":"ok","nodes":[` +
		`{"i":0,"p":-1,"label":"Target","button":true,"vis":true,"c":[201,300],"f":[101,270,200,60],"hit":false,"hit_by":2,"hit_win":"UIWindow"},` +
		`{"i":1,"p":-1,"label":"Plain","button":true,"vis":true,"c":[20,20],"f":[0,0,40,40],"hit":false,"hit_by_cls":"FloatingView"},` +
		`{"i":2,"p":-1,"label":"Gear","button":true,"vis":true,"c":[201,300],"f":[169,262,64,76],"hit":true},` +
		`{"i":3,"p":-1,"label":"Free","button":true,"vis":true,"c":[300,500],"f":[280,480,40,40],"hit":true}]}`)
	checked, err := ValidateTree(data)
	if err != nil {
		t.Fatal(err)
	}
	tree, _ := checked.Value()
	got := map[string][2]any{}
	for _, e := range tree.Elements() {
		got[e.Name] = [2]any{e.Covered, e.CoveredBy}
	}
	want := map[string][2]any{"Target": {true, "Gear"}, "Plain": {true, "FloatingView"}, "Gear": {false, ""}, "Free": {false, ""}}
	for name, w := range want {
		if got[name] != w {
			t.Errorf("%s: %v, want %v", name, got[name], w)
		}
	}
	// The hit test is made at a node's centre: a touch elsewhere in the node is taken only where what covers it is.
	for _, e := range tree.Elements() {
		if e.Name != "Target" {
			continue
		}
		if !e.CoveredAtPoint(201, 300) || e.CoveredAtPoint(110, 300) || e.CoveredAtPoint(201, 340) {
			t.Errorf("covered at the centre %v, left of the overlay %v, below it %v", e.CoveredAtPoint(201, 300), e.CoveredAtPoint(110, 300), e.CoveredAtPoint(201, 340))
		}
	}
}

// A tree read without the hit pass, given the hit test's answers for the nodes under one point, says the same about what covers that
// point as the tree the observer wrote with the whole pass: and only the nodes under the point need asking.
func TestAHitAnswerForTheNodesUnderAPointIsTheWholePassForThatPoint(t *testing.T) {
	plain := `{"status":"ok","nodes":[` +
		`{"i":0,"p":-1,"label":"Target","button":true,"vis":true,"c":[201,300],"f":[101,270,200,60]},` +
		`{"i":1,"p":-1,"label":"Gear","button":true,"vis":true,"c":[201,300],"f":[169,262,64,76]},` +
		`{"i":2,"p":-1,"label":"Far","button":true,"vis":true,"c":[300,700],"f":[280,680,40,40]},` +
		`{"i":3,"p":-1,"label":"Hidden","button":true,"vis":false,"c":[201,300],"f":[101,270,200,60]}]}`
	whole := `{"status":"ok","nodes":[` +
		`{"i":0,"p":-1,"label":"Target","button":true,"vis":true,"c":[201,300],"f":[101,270,200,60],"hit":false,"hit_by":1},` +
		`{"i":1,"p":-1,"label":"Gear","button":true,"vis":true,"c":[201,300],"f":[169,262,64,76],"hit":true},` +
		`{"i":2,"p":-1,"label":"Far","button":true,"vis":true,"c":[300,700],"f":[280,680,40,40],"hit":true},` +
		`{"i":3,"p":-1,"label":"Hidden","button":true,"vis":false,"c":[201,300],"f":[101,270,200,60],"hit":true}]}`
	read := func(data string) validated.Tree {
		checked, err := ValidateTree([]byte(data))
		if err != nil {
			t.Fatal(err)
		}
		tree, _ := checked.Value()
		return tree
	}
	tree, full := read(plain), read(whole)
	ids := tree.NodesAt(201, 300)
	if len(ids) != 2 || ids[0] != 0 || ids[1] != 1 {
		t.Fatalf("the nodes under the point: %v (a node of another place and a hidden one are not asked about)", ids)
	}
	no, yes, by := false, true, int64(1)
	annotated := tree.WithHits(map[observe.NodeID]validated.Hit{0: {Hit: &no, By: &by}, 1: {Hit: &yes}})
	covered := func(tr validated.Tree) map[string][2]any {
		out := map[string][2]any{}
		for _, e := range tr.Elements() {
			out[e.Name] = [2]any{e.Covered, e.CoveredBy}
		}
		return out
	}
	got, want := covered(annotated), covered(full)
	for _, name := range []string{"Target", "Gear"} {
		if got[name] != want[name] {
			t.Errorf("%s: %v, the whole pass says %v", name, got[name], want[name])
		}
	}
	if got["Target"] != [2]any{true, "Gear"} {
		t.Errorf("Target: %v", got["Target"])
	}
	if got["Far"] != [2]any{false, ""} {
		t.Errorf("a node nobody asked about is not covered: %v", got["Far"])
	}
	if again := annotated.NodesAt(201, 300); len(again) != 0 {
		t.Errorf("a node that has its answer is asked about again: %v", again)
	}
	if tree.Nodes()[0].Hit != nil {
		t.Error("WithHits changed the tree it was called on")
	}
}

// Frostline's own status bar is named for what it is, not by the class it draws in.
func TestTheStatusBarBandIsNamedForWhatItIs(t *testing.T) {
	data := []byte(`{"status":"ok","nodes":[` +
		`{"i":0,"p":-1,"label":"Top row","button":true,"vis":true,"c":[100,20],"f":[0,0,200,40],"hit":false,"hit_by_cls":"FSBBandWindow"}]}`)
	checked, err := ValidateTree(data)
	if err != nil {
		t.Fatal(err)
	}
	tree, _ := checked.Value()
	elements := tree.Elements()
	if len(elements) != 1 || elements[0].CoveredBy != "the status bar" {
		t.Fatalf("%+v", elements)
	}
}

// A part of the app that answered too slowly is not in the tree, and only these counts say so.
func TestTreeReadsWhatTheObserverLeftOutAsTooSlow(t *testing.T) {
	for extra, want := range map[string]*observe.TreeCut{
		`,"ax_skipped":2`: {Slow: true},
		`,"ax_skipped":2,"ax_slow":["A.List","B\u001b[1m"]`: {Slow: true, Parts: []string{"A.List", observe.TerminalText("B\x1b[1m")}},
		`,"ax_skipped":2,"ax_retry_ms":3001`:                {Slow: true, RetryS: 4},
		`,"ax_skipped":1,"ax_retry_ms":0`:                   {Slow: true, RetryS: 1},
		`,"ax_skipped":1,"ax_budget_hit":true`:              {Slow: true, Unfinished: true},
		`,"ax_skipped":2,"ax_retry_ms":"x"`:                 {Slow: true},
		`,"ax_skipped":1,"ax_slow":[1]`:                     {Slow: true},
		`,"ax_budget_hit":true`:                             {Unfinished: true},
		`,"ax_rest":true`:                                   {Rest: true},
		`,"ax_rest":1,"ax_budget_hit":true,"truncated":1`:   {Rest: true, Unfinished: true, Limits: true},
		`,"ax_rest":1,"ax_skipped":1`:                       {Rest: true, Slow: true},
		`,"ax_budget_hit":1,"ax_slow":["A"]`:                {Unfinished: true},
		`,"ax_skipped":1,"truncated":1`:                     {Slow: true, Limits: true},
		`,"ax_budget_hit":1,"truncated":1`:                  {Unfinished: true, Limits: true},
		`,"ax_skipped":0,"ax_budget_hit":false`:             nil,
		`,"ax_skipped":"2","ax_budget_hit":[1]`:             nil,
		`,"ax_slow":["UIView"]`:                             nil,
	} {
		decoded, err := decodeTree([]byte(`{"status":"ok","nodes":[{"i":0,"c":[1,2]}]` + extra + `}`))
		if err != nil || !reflect.DeepEqual(decoded.Cut, want) {
			t.Errorf("%s: %+v %v", extra, decoded.Cut, err)
		}
	}
}

// What a view service left out, the whole screen misses.
func TestASlowViewServiceMakesTheScreenIncomplete(t *testing.T) {
	checked, err := ValidateTree([]byte(`{"status":"ok","nodes":[{"i":0,"c":[1,2]}]}`))
	if err != nil {
		t.Fatal(err)
	}
	app, _ := checked.Value()
	for mark, slow := range map[string]bool{"": false, `,"ax_skipped":1,"ax_slow":["Share.Grid"]`: true} {
		hosted, hostedErr := ValidateHosted([]byte(`{"status":"ok","nodes":[{"i":0,"p":-1,"label":"Copy"}]`+mark+`}`), 77, "ShareSheet")
		if hostedErr != nil {
			t.Fatal(hostedErr)
		}
		full, _ := app.Complete(&observe.Parts{Hosted: []observe.HostedTree{hosted}})
		if cut := full.Cut(); (cut != nil && cut.Slow && slices.Equal(cut.Parts, []string{"Share.Grid"})) != slow || app.Cut() != nil {
			t.Errorf("%q: %+v", mark, cut)
		}
	}
}

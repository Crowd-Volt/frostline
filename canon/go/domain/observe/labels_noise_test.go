package observe_test

import (
	"cmp"
	"embed"
	"encoding/json"
	"slices"
	"strings"
	"testing"

	"frostline/domain/observe"
)

// A screen shaped like the DJ team's reports: a sheet over a timeline, the keyboard under it, a text and the cell that carries it, and
// identifier-only containers. The default look lists what a person sees once; --raw lists every named node.
//
//go:embed testdata/trees/*.json
var recordedTrees embed.FS

func noisyScreen() []observe.Node {
	no, yes := false, true
	return []observe.Node{
		{ID: 0, Parent: -1, Class: "UIView", Label: "Trending", Center: []float64{100, 84}, Frame: []float64{40, 66, 120, 36}, Hit: &no}, // behind the sheet
		{ID: 1, Parent: -1, Class: "Button", Label: "Add Account", Button: true, Center: []float64{200, 100}, Frame: []float64{150, 90, 100, 20}, Hit: &yes},
		{ID: 2, Parent: 1, Class: "UILabel", Label: "Add Account", Noninteractive: true, Center: []float64{201, 101}, Frame: []float64{170, 92, 60, 16}, Hit: &yes},
		{ID: 3, Parent: -1, Class: "UIView", Identifier: "signinOrCreateAccount", Center: []float64{201, 300}, Frame: []float64{0, 250, 402, 100}, Hit: &yes},
		{ID: 4, Parent: -1, Class: "Button", Identifier: "user-icon", Button: true, Center: []float64{360, 88}, Frame: []float64{340, 70, 36, 36}, Hit: &yes},
		{ID: 5, Parent: -1, Class: "UIAccessibilityElementKBKey", Label: "q", Center: []float64{24, 617}, Frame: []float64{5, 590, 39, 54}, Hit: &yes},
		{ID: 6, Parent: -1, Class: "TUIKBKeyView", Identifier: "q_key", Noninteractive: true, Center: []float64{24, 617}, Frame: []float64{5, 590, 39, 54}, Hit: &yes},
		{ID: 7, Parent: -1, Class: "_UIStatusBarStringView", Label: "12:19", Noninteractive: true, Center: []float64{73, 32}, Frame: []float64{51, 21, 45, 22}, Hit: &no},
		// a button and a field that are greyed out and have only an identifier: still controls, so still listed
		{ID: 8, Parent: -1, Class: "UIButton", Identifier: "send-button", Button: true, Disabled: true, Center: []float64{360, 800}, Frame: []float64{340, 780, 40, 40}, Hit: &yes},
		{ID: 9, Parent: -1, Class: "UITextField", Identifier: "otp-field", Field: true, Disabled: true, Center: []float64{200, 400}, Frame: []float64{20, 380, 360, 40}, Hit: &yes},
	}
}

func TestDefaultLookDropsWhatIsCoveredNoisyOrTwice(t *testing.T) {
	got := observe.SummarizeLabels(noisyScreen(), observe.LabelOptions{Width: 402, Height: 874})
	names := make([]string, 0, len(got.Labels))
	for _, row := range got.Labels {
		names = append(names, row.Label)
	}
	// the status bar is kept (the hit test says nothing of it), the button stays and its own text goes, the id-only container goes,
	// the id-only buttons and fields stay (disabled or not), the keys and what the sheet covers go
	want := []string{"12:19", "user-icon", "Add Account", "otp-field", "send-button"}
	if !slices.Equal(names, want) {
		t.Fatalf("default look lists %q, want %q", names, want)
	}
	if got.Labels[2].Role != "button" {
		t.Fatalf("the Add Account kept is the button, not its text: %+v", got.Labels[2])
	}
	hidden := got.Hidden
	if hidden["covered"] != 1 || hidden["keyboard_key"] != 2 || hidden["identifier_only"] != 1 || hidden["repeated"] != 1 || hidden["duplicate"] != 0 {
		t.Fatalf("hidden counts: %v", hidden)
	}
}

func TestRawLookListsEveryNamedNode(t *testing.T) {
	got := observe.SummarizeLabels(noisyScreen(), observe.LabelOptions{Width: 402, Height: 874, Raw: true})
	if got.LabelCount != 10 || len(got.Labels) != 10 || len(got.Hidden) != 0 {
		t.Fatalf("raw look: %d labels, hidden %v", len(got.Labels), got.Hidden)
	}
}

// The same look on real screens: trees the resident read from a lab device with the hit test (testdata/trees; the long texts of other
// people's posts are replaced). Raw is the look before this change; the default keeps what a person sees once each and counts what it
// left out, so nothing goes unexplained. Ice Cubes is the DJ team's report: a sheet over a timeline with the keyboard up.
func TestDefaultLookOnRecordedScreens(t *testing.T) {
	type tree struct {
		Nodes []observe.Node `json:"nodes"`
	}
	for _, c := range []struct {
		app                                               string
		raw, shown, covered, keys, idOnly, repeatsDropped int
	}{
		{"icecubes", 126, 22, 34, 67, 3, 1},
		{"wikipedia", 10, 7, 1, 0, 2, 0},
		{"bluesky", 8, 4, 2, 0, 2, 0},
		{"localsend", 2, 1, 0, 0, 1, 0},
	} {
		raw, err := recordedTrees.ReadFile("testdata/trees/" + c.app + ".json")
		if err != nil {
			t.Fatal(err)
		}
		var screen tree
		if err = json.Unmarshal(raw, &screen); err != nil {
			t.Fatal(err)
		}
		all := observe.SummarizeLabels(screen.Nodes, observe.LabelOptions{Width: 402, Height: 874, Raw: true})
		def := observe.SummarizeLabels(screen.Nodes, observe.LabelOptions{Width: 402, Height: 874})
		if all.LabelCount != c.raw || def.LabelCount != c.shown || def.Hidden["covered"] != c.covered || def.Hidden["keyboard_key"] != c.keys ||
			def.Hidden["identifier_only"] != c.idOnly || def.Hidden["repeated"] != c.repeatsDropped {
			t.Errorf("%s: raw %d, default %d, hidden %v; want raw %d, default %d, covered %d, keys %d, id-only %d, repeats %d", c.app, all.LabelCount, def.LabelCount,
				def.Hidden, c.raw, c.shown, c.covered, c.keys, c.idOnly, c.repeatsDropped)
		}
		// everything shown by default is in the raw list, and what is missing is exactly what the counts say
		inRaw := map[string]bool{}
		for _, row := range all.Labels {
			inRaw[row.Label+"@"+row.Role] = true
		}
		for _, row := range def.Labels {
			if !inRaw[row.Label+"@"+row.Role] {
				t.Errorf("%s: %q (%s) is in the default look and not in the raw one", c.app, row.Label, row.Role)
			}
		}
		left := def.Hidden["covered"] + def.Hidden["keyboard_key"] + def.Hidden["identifier_only"] + def.Hidden["repeated"] + def.Hidden["duplicate"] - all.Hidden["duplicate"]
		if all.LabelCount-def.LabelCount != left {
			t.Errorf("%s: %d entries fewer by default but the counts explain %d", c.app, all.LabelCount-def.LabelCount, left)
		}
		// the note is there exactly when the default look listed fewer than --raw
		if noted := observe.NoiseNote(def.Hidden) != ""; noted != (all.LabelCount != def.LabelCount) {
			t.Errorf("%s: note %q, but raw lists %d and the default %d", c.app, observe.NoiseNote(def.Hidden), all.LabelCount, def.LabelCount)
		}
		// nothing a person could press is lost to a repeat or an identifier, node by node: every raw button, field or tab, and every node
		// flagged a button or a field (greyed out ones too), is still listed by its name, unless the node is covered or a keyboard key
		kept := map[string]bool{}
		for _, row := range def.Labels {
			kept[row.Label] = true
		}
		exempt := map[string]bool{}
		controls := map[string]bool{}
		for i := range screen.Nodes {
			n := &screen.Nodes[i]
			name := cmp.Or(n.Label, n.Text, n.Identifier)
			if n.Keyboard || strings.Contains(n.Class, "KBKey") || strings.Contains(n.Class, "KeyboardLayout") || n.Hit != nil && !*n.Hit {
				exempt[name] = true
			}
			if n.Button || n.Field || n.Secure || n.IsSecure {
				controls[name] = true
			}
		}
		for _, row := range all.Labels {
			if (row.Role == "button" || row.Role == "field" || row.Role == "tab" || controls[row.Label]) && !kept[row.Label] && !exempt[row.Label] {
				t.Errorf("%s: the %s %q is gone from the default look", c.app, row.Role, row.Label)
			}
		}
	}
}

// A share sheet's action row as the lab 5 resident reads it (.39, ParityLab): the cell is a button with only an identifier, its title
// is a label inside it, its icon an image. The Mac's accessibility names the row by its title, so the default look does too; the
// identifier stays in its own field (--id actionGroupCell still finds it) and the title is not listed a second time.
func TestIdentifierOnlyButtonTakesItsTextAsName(t *testing.T) {
	yes, no := true, false
	nodes := []observe.Node{
		{ID: 0, Parent: -1, Class: "UIActivityActionGroupCell", Identifier: "actionGroupCell", Button: true, Center: []float64{201, 704}, Frame: []float64{23, 680, 355, 48}, Hit: &yes},
		{ID: 1, Parent: 0, Class: "_UIActivityActionCellTitleLabel", Label: "Save to Files", Identifier: "titleLabel", Center: []float64{180, 704}, Frame: []float64{38, 694, 283, 19}, Visible: &yes, Hit: &no},
		{ID: 2, Parent: 0, Class: "UIImageView", Label: "folder", Identifier: "activityImageView", Center: []float64{353, 704}, Frame: []float64{338, 684, 30, 41}, Visible: &yes, Hit: &no},
		{ID: 3, Parent: 0, Class: "UILabel", Label: "hidden badge", Visible: &no},
		{ID: 4, Parent: -1, Class: "Button", Identifier: "user-icon", Button: true, Center: []float64{360, 88}, Frame: []float64{340, 70, 36, 36}, Hit: &yes},
	}
	got := observe.SummarizeLabels(nodes, observe.LabelOptions{Width: 402, Height: 874})
	var row *observe.LabelRow
	for i := range got.Labels {
		if got.Labels[i].Identifier == "actionGroupCell" {
			row = &got.Labels[i]
		}
	}
	if row == nil || row.Label != "Save to Files" || row.Role != "button" {
		t.Fatalf("the action row: %+v (all %+v)", row, got.Labels)
	}
	for _, r := range got.Labels {
		if r.Label == "folder" || r.Label == "hidden badge" || r.Label == "actionGroupCell" || r.Label == "Save to Files" && r.Role != "button" {
			t.Fatalf("listed %+v", r)
		}
	}
	// a button with no text inside keeps its identifier as its name
	if last := got.Labels[0]; last.Label != "user-icon" {
		t.Fatalf("an id-only button with no text inside: %+v", got.Labels)
	}
}

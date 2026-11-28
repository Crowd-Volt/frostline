package observe

import (
	"encoding/json"
	"testing"
)

func node(id int32, label, class string, x, y float64) Node {
	visible := true
	return Node{ID: NodeID(id), Label: label, Class: class, Visible: &visible, Center: []float64{x, y}, Frame: []float64{x - 20, y - 10, 40, 20}}
}

func record(t *testing.T, fields map[string]any) *ActionEvidence {
	t.Helper()
	body, err := json.Marshal(fields)
	if err != nil {
		t.Fatal(err)
	}
	evidence, ok := ParseActionEvidence(body)
	if !ok {
		t.Fatal("record not parsed")
	}
	return evidence
}

// A label typed into a field comes back in that field's own text: it is not "new" and it does not satisfy a wait for the typed text.
func TestTypedEchoHidesOnlyTheTextTypedIntoTheField(t *testing.T) {
	t.Parallel()
	const salt = "private salt"
	field := node(1, "mango", "UITextField", 120, 58)
	field.Field = true
	field.Frame = []float64{20, 40, 200, 37}
	evidence := record(t, map[string]any{"kind": "type", "salt": salt, "echo": []any{5, EvidenceDigest(salt, "mango")},
		"typed_scope": map[string]any{"pid": nil, "f": []float64{20, 40, 200, 37}, "secure": false}})
	other := node(2, "mango", "UILabel", 200, 400)
	screen := []Node{field, other}
	if !IsTypedEcho(&field, evidence, "mango", false, screen) {
		t.Error("the field's own text must be the echo")
	}
	if IsTypedEcho(&other, evidence, "mango", false, screen) {
		t.Error("the same words in another place are not the echo")
	}
	fresh := FreshNodes(screen, record(t, map[string]any{"before": map[string]int{}, "salt": salt, "echo": []any{5, EvidenceDigest(salt, "mango")}}))
	if len(fresh) != 0 {
		t.Errorf("nodes holding the typed text are not new: %v", fresh)
	}
}

func TestFreshNodesUseUpEachFingerprintOnce(t *testing.T) {
	t.Parallel()
	const salt = "s"
	evidence := record(t, map[string]any{"salt": salt, "before": map[string]int{EvidenceKey("General", "UILabel", "", salt): 1}})
	nodes := []Node{node(1, "General", "UILabel", 10, 10), node(2, "General", "UILabel", 10, 50), node(3, "About", "UILabel", 10, 90)}
	fresh := FreshNodes(nodes, evidence)
	if len(fresh) != 2 || fresh[0].ID != 2 || fresh[1].ID != 3 {
		t.Errorf("fresh %v", fresh)
	}
	if _, ok := ParseActionEvidence([]byte("not json")); ok {
		t.Error("garbage is not a record")
	}
}

func TestScreenAlertsGroupByContainerAndReadErrors(t *testing.T) {
	t.Parallel()
	alert := node(1, "Could not connect", "_UIAlertControllerView", 200, 400)
	alert.Parent = -1
	button := node(2, "Retry", "_UIAlertControllerActionView", 200, 450)
	button.Parent, button.Button = 1, true
	plain := node(3, "General", "UILabel", 10, 10)
	plain.Parent = -1
	alerts := ScreenAlerts([]Node{plain, alert, button})
	if len(alerts) != 1 || !alerts[0].Error || len(alerts[0].Buttons) != 1 || alerts[0].Buttons[0] != "Retry" || alerts[0].Title == nil {
		t.Fatalf("alerts %+v", alerts)
	}
	if AlertLine(alerts) != `"Could not connect" [Retry]` {
		t.Errorf("line %q", AlertLine(alerts))
	}
}

func TestPixelConditionsParseAndLook(t *testing.T) {
	t.Parallel()
	if _, err := ParsePixel("10,10,ff0000", 402, 874); err == nil {
		t.Error("a condition without = is refused")
	}
	if _, err := ParsePixel("500,10=ff0000", 402, 874); err == nil {
		t.Error("a point off the screen is refused")
	}
	spec, err := ParsePixel("0,0,2,2!=ff0000~10@50%", 402, 874)
	if err != nil || spec.Want || spec.Tolerance != 10 || spec.Share != 50 || !spec.Region || spec.W != 2 {
		t.Fatalf("spec %+v err %v", spec, err)
	}
	frame := make([]byte, 402*874*4)
	holds, seen := spec.Look(frame, 402)
	if !holds || seen != "0.0 % of the region is within 10 of #ff0000" {
		t.Errorf("holds %v seen %q", holds, seen)
	}
}

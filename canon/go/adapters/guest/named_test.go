package guest

import (
	"slices"
	"testing"

	"frostline/domain/locator"
)

// The last-action record fingerprints what Python's get_tree holds: visible nodes with a name (label, else text, else id), then a
// system alert's title, message and buttons as nodes of class FrostlineSystemAlert.
func TestNamedAreTheVisibleNamedNodesAndTheAlert(t *testing.T) {
	checked, err := ValidateTree([]byte(`{"status":"ok","system_alert":{"title":"Allow?","message":"","buttons":["No","Yes"],"serial":3},"nodes":[
		{"i":0,"p":-1,"cls":"UIView","vis":true},
		{"i":1,"p":0,"cls":"UILabel","label":"Hello","text":"ignored","vis":true},
		{"i":2,"p":0,"cls":"UILabel","text":"Body","vis":true},
		{"i":3,"p":0,"cls":"UIButton","id":"go","vis":true},
		{"i":4,"p":0,"cls":"UILabel","label":"Hidden","vis":false},
		{"i":5,"p":0,"cls":"UILabel","label":"No vis"}]}`))
	if err != nil {
		t.Fatal(err)
	}
	tree, _ := checked.Value()
	want := []locator.Named{{Name: "Hello", Class: "UILabel"}, {Name: "Body", Class: "UILabel"}, {Name: "go", Class: "UIButton", ID: "go"},
		{Name: "Allow?", Class: "FrostlineSystemAlert"}, {Name: "No", Class: "FrostlineSystemAlert"}, {Name: "Yes", Class: "FrostlineSystemAlert"}}
	if got := tree.Named(); !slices.Equal(got, want) {
		t.Fatalf("named: %+v", got)
	}
}

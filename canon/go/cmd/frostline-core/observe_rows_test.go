package main

import (
	"encoding/json"
	"os"
	"os/exec"
	"reflect"
	"strings"
	"testing"

	"frostline/adapters/guest"
	"frostline/domain/observe"
)

func TestRowsInteroperateWithPython(t *testing.T) {
	t.Parallel()
	wantRaw, err := os.ReadFile("../../domain/observe/testdata/rows-python.json")
	if err != nil {
		t.Fatal(err)
	}
	var want observe.RefFrame
	if err = json.Unmarshal(wantRaw, &want); err != nil {
		t.Fatal(err)
	}
	visible := true
	nodes := []observe.Node{{Label: "Tapped 0×", Class: "Button", Button: true, Visible: &visible,
		Center: []float64{201.2, 475.8}, Frame: []float64{148.3, 458.7, 105.7, 34.3}}}
	rows, err := observe.BuildRefRows(nodes, observe.LabelOptions{Width: 402, Height: 874}, want.Scope, want.Generation)
	if err != nil || len(rows) != 1 || !reflect.DeepEqual(rows[0], want.Rows["@e1"]) {
		t.Fatalf("Python-produced frame differs from native rows: %+v, %v", rows, err)
	}
	input, err := json.Marshal(observe.RefFrame{Scope: want.Scope, Generation: want.Generation,
		Active: true, Time: want.Time, Rows: map[string]observe.RefRow{"@e1": rows[0]}})
	if err != nil {
		t.Fatal(err)
	}
	const script = `
import json, sys
sys.path.insert(0, "../../../stack/tools")
from frostline_look import parse_ref, rows_of, same_row
document = json.load(sys.stdin)
row = document["rows"]["@e1"]
live = rows_of([dict(i=0, p=-1, cls="Button", button=True, vis=True,
                    c=[201.2,475.8], f=[148.3,458.7,105.7,34.3], label="Tapped 0×")],
               402, 874, only=document["scope"])[0]
assert document["active"]
assert parse_ref(row["ref"]) == ("@e1", document["gen"])
assert same_row(row, live)
`
	cmd := exec.CommandContext(t.Context(), "python3", "-c", script) //nolint:gosec // fixed cross-language oracle
	cmd.Stdin = strings.NewReader(string(input))
	if output, runErr := cmd.CombinedOutput(); runErr != nil {
		t.Fatalf("Python could not resolve Go-produced row: %v, %s", runErr, output)
	}
}

func TestRefRowsCarryOptionalTraitsWithoutSecureValues(t *testing.T) {
	t.Parallel()
	raw := []byte(`{"status":"ok","nodes":[
		{"i":0,"p":-1,"cls":"UIKeyboard"},
		{"i":1,"p":0,"cls":"UITextField","label":"Search","value":"Query","placeholder":"Type here",
		 "selected":true,"checked":false,"header":true,"c":[20,20],"f":[10,10,20,20]},
		{"i":2,"p":0,"cls":"UITextField","secure":true,"label":"secret",
		 "value":"password","placeholder":"secret prompt","c":[20,60],"f":[10,50,20,20]}]}`)
	checked, err := guest.ValidateTree(raw)
	if err != nil {
		t.Fatal(err)
	}
	tree, ok := checked.Value()
	if !ok {
		t.Fatal("missing validated tree")
	}
	rows, err := tree.RefRows(observe.LabelOptions{Width: 402, Height: 874}, "fields", 5)
	if err != nil || len(rows) != 2 {
		t.Fatalf("unexpected rows: %+v, %v", rows, err)
	}
	first, secure := &rows[0], &rows[1]
	if first.Checked == nil || *first.Checked || !first.Selected || !first.Heading || !first.Keyboard ||
		first.Value != "Query" || first.Placeholder != "Type here" {
		t.Fatalf("missing traits: %+v", first)
	}
	if secure.Label == nil || *secure.Label != "<secure field>" || secure.Value != "" || secure.Placeholder != "" {
		t.Fatalf("unsafe secure row: %+v", secure)
	}
}

// TestRowsMatchPythonOnEdgeTrees runs the reviewer's minimized differential
// cases through Python's rows_of and the native projection on the same wire
// tree. Unnamed secure nodes follow the unnamed filter, guest control
// characters stay in the stored row, and coordinates round like round(x, 1).
func TestRowsMatchPythonOnEdgeTrees(t *testing.T) {
	t.Parallel()
	type edgeCase struct {
		Name  string          `json:"name"`
		Scope string          `json:"scope"`
		Nodes json.RawMessage `json:"nodes"`
	}
	cases := []edgeCase{
		{Name: "unnamed secure small frame", Scope: "all", Nodes: json.RawMessage(`[
			{"i":0,"p":-1,"cls":"UITextField","field":true,"secure":true,"vis":true,"c":[100,100],"f":[90,90,5,5]},
			{"i":1,"p":-1,"cls":"UIButton","button":true,"label":"Next","vis":true,"c":[100,200],"f":[50,180,100,40]},
			{"i":2,"p":-1,"cls":"UIButton","button":true,"vis":true,"c":[300,200],"f":[250,180,100,40]}]`)},
		{Name: "unnamed secure without frame", Scope: "all", Nodes: json.RawMessage(`[
			{"i":0,"p":-1,"cls":"UITextField","field":true,"isSecure":true,"vis":true,"c":[100,100]},
			{"i":1,"p":-1,"cls":"UIButton","button":true,"label":"Go","vis":true,"c":[100,120],"f":[50,100,100,40]}]`)},
		{Name: "unnamed secure whole screen", Scope: "all", Nodes: json.RawMessage(`[
			{"i":0,"p":-1,"cls":"UITextField","field":true,"secure":true,"vis":true,"c":[200,400],"f":[0,0,402,874]},
			{"i":1,"p":-1,"cls":"UIButton","button":true,"vis":true,"c":[300,500],"f":[250,480,100,40]}]`)},
		{Name: "unnamed secure that stays", Scope: "fields", Nodes: json.RawMessage(`[
			{"i":0,"p":-1,"cls":"UITextField","field":true,"secure":true,"vis":true,"c":[100,100],"f":[40,80,200,40],"value":"hunter2"}]`)},
		{Name: "named secure", Scope: "fields", Nodes: json.RawMessage(`[
			{"i":0,"p":-1,"cls":"UITextField","field":true,"secure":true,"label":"Password","vis":true,"c":[100,100],"f":[40,80,200,40],"value":"hunter2","placeholder":"secret"}]`)},
		{Name: "newline and tab labels", Scope: "buttons", Nodes: json.RawMessage(`[
			{"i":0,"p":-1,"cls":"UIButton","button":true,"label":"Line one\nLine two","vis":true,"c":[100,100],"f":[40,80,200,40]},
			{"i":1,"p":-1,"cls":"UIButton","button":true,"label":"Col\tumn","vis":true,"c":[100,300],"f":[40,280,200,40]},
			{"i":2,"p":-1,"cls":"UIButton","button":true,"vis":true,"c":[100,330],"f":[40,310,60,40]}]`)},
		{Name: "values with controls", Scope: "fields", Nodes: json.RawMessage(`[
			{"i":0,"p":-1,"cls":"UITextField","field":true,"label":"Note","vis":true,"c":[100,100],"f":[40,80,200,40],"value":"a\nb","placeholder":"x\ty"}]`)},
		{Name: "parent after child and keyboard ancestry", Scope: "all", Nodes: json.RawMessage(`[
			{"i":5,"p":4,"cls":"UIButton","button":true,"label":"Key","vis":true,"c":[100,700],"f":[80,680,40,40]},
			{"i":4,"p":-1,"cls":"UIKeyboardImpl","vis":true,"keyboard":true},
			{"i":6,"p":6,"cls":"UIButton","button":true,"label":"Self parent","vis":true,"c":[100,300],"f":[80,280,40,40]},
			{"i":7,"p":8,"cls":"UIButton","button":true,"label":"Cycle A","vis":true,"c":[100,350],"f":[80,330,40,40]},
			{"i":8,"p":7,"cls":"UIButton","button":true,"label":"Cycle B","vis":true,"c":[100,400],"f":[80,380,40,40]}]`)},
		{Name: "duplicate id: the last node is the keyboard", Scope: "all", Nodes: json.RawMessage(`[
			{"i":4,"p":-1,"cls":"UIView","vis":true},
			{"i":4,"p":-1,"cls":"UIKeyboardImpl","vis":true},
			{"i":5,"p":4,"cls":"UIButton","button":true,"label":"Key","vis":true,"c":[100,700],"f":[80,680,40,40]}]`)},
		{Name: "duplicate id: the last node is not the keyboard", Scope: "all", Nodes: json.RawMessage(`[
			{"i":4,"p":-1,"cls":"UIKeyboardImpl","vis":true},
			{"i":4,"p":-1,"cls":"UIView","vis":true},
			{"i":5,"p":4,"cls":"UIButton","button":true,"label":"Key","vis":true,"c":[100,700],"f":[80,680,40,40]}]`)},
		{Name: "duplicate ids and negative values", Scope: "all", Nodes: json.RawMessage(`[
			{"i":1,"p":-1,"cls":"UIButton","button":true,"label":"One","vis":true,"c":[100,100],"f":[80,80,40,40]},
			{"i":1,"p":-1,"cls":"UIButton","button":true,"label":"Again","vis":true,"c":[100,200],"f":[80,180,40,40]},
			{"i":-3,"p":-8,"d":-2,"cls":"UIButton","button":true,"label":"Negative","vis":true,"c":[100,300],"f":[80,280,-40,-40]}]`)},
		{Name: "frame of the wrong length", Scope: "all", Nodes: json.RawMessage(`[
			{"i":1,"p":-1,"cls":"UIButton","button":true,"label":"Named","vis":true,"c":[100,100],"f":[80,80,40]},
			{"i":2,"p":-1,"cls":"UIButton","button":true,"vis":true,"c":[200,100],"f":[180,80,40]},
			{"i":3,"p":-1,"cls":"UIButton","button":true,"vis":true,"c":[300,100],"f":[280,80,40,40,9]}]`)},
		{Name: "center longer than two", Scope: "all", Nodes: json.RawMessage(`[
			{"i":1,"p":-1,"cls":"UIButton","button":true,"label":"Long","vis":true,"c":[100,100,5],"f":[80,80,40,40]}]`)},
		{Name: "unusable coordinates", Scope: "all", Nodes: json.RawMessage(`[
			{"i":1,"p":-1,"cls":"UIButton","button":true,"label":"Far","vis":true,"c":[1e9,100],"f":[80,80,40,40]},
			{"i":2,"p":-1,"cls":"UIButton","button":true,"label":"Overflow","vis":true,"c":[1e900,100],"f":[80,80,40,40]},
			{"i":3,"p":-1,"cls":"UIButton","button":true,"label":"Near","vis":true,"c":[100,100],"f":[80,80,40,40]}]`)},
		{Name: "tie rounding", Scope: "all", Nodes: json.RawMessage(`[
			{"i":0,"p":-1,"cls":"UIButton","button":true,"label":"A","vis":true,"c":[100.35,33.45],"f":[10.05,20.15,30.25,40.35]},
			{"i":1,"p":-1,"cls":"UIButton","button":true,"label":"B","vis":true,"c":[0.15,0.25],"f":[0.35,0.45,0.55,0.65]},
			{"i":2,"p":-1,"cls":"UIButton","button":true,"label":"C","vis":true,"c":[1.005,2.675],"f":[1.015,2.685,12.345,15.555]}]`)},
	}
	input, err := json.Marshal(cases)
	if err != nil {
		t.Fatal(err)
	}
	const script = `
import json, sys
sys.path.insert(0, "../../../stack/tools")
from frostline_look import rows_of
out = []
for case in json.load(sys.stdin):
    out.append(rows_of(case["nodes"], 402, 874, gen=7, only=case["scope"]))
json.dump(out, sys.stdout)
`
	cmd := exec.CommandContext(t.Context(), "python3", "-c", script) //nolint:gosec // fixed cross-language oracle
	cmd.Stdin = strings.NewReader(string(input))
	raw, err := cmd.Output()
	if err != nil {
		t.Fatalf("Python rows_of: %v", err)
	}
	var want []json.RawMessage
	if err = json.Unmarshal(raw, &want); err != nil || len(want) != len(cases) {
		t.Fatalf("Python output: %v, %s", err, raw)
	}
	for i, c := range cases {
		t.Run(c.Name, func(t *testing.T) {
			checked, validateErr := guest.ValidateTree([]byte(`{"status":"ok","nodes":` + string(c.Nodes) + `}`))
			if validateErr != nil {
				t.Fatal(validateErr)
			}
			tree, _ := checked.Value()
			rows, rowsErr := tree.RefRows(observe.LabelOptions{Width: 402, Height: 874}, c.Scope, 7)
			if rowsErr != nil {
				t.Fatal(rowsErr)
			}
			if rows == nil {
				rows = []observe.RefRow{}
			}
			got, marshalErr := json.Marshal(rows)
			if marshalErr != nil {
				t.Fatal(marshalErr)
			}
			var gotValue, wantValue any
			if json.Unmarshal(got, &gotValue) != nil || json.Unmarshal(want[i], &wantValue) != nil {
				t.Fatal("undecodable rows")
			}
			if !reflect.DeepEqual(gotValue, wantValue) {
				t.Fatalf("native rows differ from Python\ngo:     %s\npython: %s", got, want[i])
			}
		})
	}
}

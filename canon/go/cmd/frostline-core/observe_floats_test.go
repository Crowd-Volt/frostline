package main

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"testing"

	"frostline/domain/model"
	"frostline/domain/observe"
)

// review of #1447, parity mask: whole numbers in a look reply are floats to a Python caller (55.0, not 55). The native look
// writes the label rows Python recorded, number for number, from the nodes those rows came from.
func TestNativeLabelRowsWriteTheNumbersPythonWrote(t *testing.T) {
	t.Parallel()
	raw, err := os.ReadFile(filepath.Join("testdata", "python_look_labels.json"))
	if err != nil {
		t.Fatal(err)
	}
	var recorded struct {
		Labels []map[string]json.RawMessage `json:"labels"`
	}
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.UseNumber()
	if err = decoder.Decode(&recorded); err != nil || len(recorded.Labels) != 5 {
		t.Fatalf("recorded labels: %d, %v", len(recorded.Labels), err)
	}
	nodes := make([]observe.Node, 0, len(recorded.Labels))
	for _, row := range recorded.Labels {
		var label string
		var frame []float64
		var x, y float64
		var button bool
		var ident string
		_ = json.Unmarshal(row["label"], &label)
		_ = json.Unmarshal(row["frame"], &frame)
		_ = json.Unmarshal(row["x"], &x)
		_ = json.Unmarshal(row["y"], &y)
		_ = json.Unmarshal(row["button"], &button)
		if id, ok := row["id"]; ok {
			_ = json.Unmarshal(id, &ident)
		}
		nodes = append(nodes, observe.Node{Label: label, Identifier: ident, Center: []float64{x, y}, Frame: frame, Button: button, Parent: -1})
	}
	summary := observe.SummarizeLabels(nodes, observe.LabelOptions{Width: 402, Height: 874, Orientation: model.Portrait})
	if len(summary.Labels) != len(recorded.Labels) {
		t.Fatalf("%d labels, recorded %d", len(summary.Labels), len(recorded.Labels))
	}
	for i := range summary.Labels {
		var got map[string]json.RawMessage
		body, marshalErr := json.Marshal(summary.Labels[i])
		if marshalErr != nil || json.Unmarshal(body, &got) != nil {
			t.Fatal(marshalErr)
		}
		for _, key := range []string{"x", "y", "w", "h", "frame", "button", "role"} {
			if !bytes.Equal(compactJSON(t, got[key]), compactJSON(t, recorded.Labels[i][key])) {
				t.Errorf("label %d %s: Go %s, Python %s", i, key, got[key], recorded.Labels[i][key])
			}
		}
		if summary.Labels[i].Label != nodes[i].Label {
			t.Errorf("label %d text %q, recorded %q", i, summary.Labels[i].Label, nodes[i].Label)
		}
	}
}

func compactJSON(t *testing.T, raw json.RawMessage) []byte {
	t.Helper()
	var out bytes.Buffer
	if err := json.Compact(&out, raw); err != nil {
		t.Fatalf("%q: %v", raw, err)
	}
	return out.Bytes()
}

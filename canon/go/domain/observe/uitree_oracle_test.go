package observe_test

import (
	_ "embed"
	"encoding/json"
	"reflect"
	"slices"
	"testing"

	"frostline/domain/nextstep"
	"frostline/domain/observe"
)

// The fixtures are stock 4.38.6 Python `ui-tree` read on a device: per screen the --json nodes, the --compact rows, the
// --text lines and, where the screen followed another one, the --diff answer. The Go forms made from the same nodes must be
// the same. Recorded 2026-11-28: the Go reads showed which screen was up, then the stock kit's frostline.py ran
// `ui-tree --diff`, `--compact`, `--text` and `--json` as the service user against that live session. The screens are
// the Settings list, its search with the keyboard up and the list after it, an empty Contacts list and its New Contact
// sheet, and Maps with the location alert and after it.

//go:embed testdata/uitree/screens.json
var uiTreeJSON []byte

//nolint:govet // a test fixture, read as it is recorded
type uiTreeScreen struct {
	Name      string            `json:"name"`
	Prev      string            `json:"prev"`
	Nodes     []json.RawMessage `json:"nodes"`
	Compact   []any             `json:"compact"`
	Text      []string          `json:"text"`
	Diff      any               `json:"diff"`
	NodeTotal int               `json:"nodes_total"`
}

// recordedNodes decodes the nodes as the device adapter does: the typed fields, and the record itself in Raw.
func recordedNodes(t *testing.T, raws []json.RawMessage) []observe.Node {
	t.Helper()
	nodes := decodeNodes(t, raws)
	for i := range nodes {
		nodes[i].Raw = raws[i]
	}
	return nodes
}

func generic(t *testing.T, v any) any {
	t.Helper()
	raw, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	var out any
	if err := json.Unmarshal(raw, &out); err != nil {
		t.Fatal(err)
	}
	return out
}

func TestUITreeFormsMatchPython(t *testing.T) {
	var screens []uiTreeScreen
	if err := json.Unmarshal(uiTreeJSON, &screens); err != nil {
		t.Fatal(err)
	}
	byName := map[string][]json.RawMessage{}
	var names []string
	diffs := 0
	for i := range screens {
		screen := &screens[i]
		byName[screen.Name] = screen.Nodes
		names = append(names, screen.Name)
		t.Run(screen.Name, func(t *testing.T) {
			nodes := recordedNodes(t, screen.Nodes)
			rows := observe.Compact(nodes)
			observe.SortCompact(rows)
			if got := generic(t, rows); !reflect.DeepEqual(got, any(screen.Compact)) {
				got, _ := got.([]any)
				for n := range min(len(got), len(screen.Compact)) {
					if !reflect.DeepEqual(got[n], screen.Compact[n]) {
						t.Fatalf("compact row %d: %v, Python %v", n, got[n], screen.Compact[n])
					}
				}
				t.Fatalf("%d compact rows, Python %d", len(got), len(screen.Compact))
			}
			if got := observe.Rows(nodes, "", nextstep.Said{}); !slices.Equal(got, screen.Text) {
				t.Fatalf("text rows\n got %q\nwant %q", got, screen.Text)
			}
			if screen.Prev == "" {
				return
			}
			previous, ok := byName[screen.Prev]
			if !ok {
				t.Fatalf("no recorded screen %q before this one", screen.Prev)
			}
			diffs++
			if got := generic(t, observe.Diff(recordedNodes(t, previous), nodes)); !reflect.DeepEqual(got, screen.Diff) {
				want, _ := json.Marshal(screen.Diff)
				have, _ := json.Marshal(got)
				t.Fatalf("diff\n got %s\nwant %s", have, want)
			}
			if screen.NodeTotal != len(nodes) {
				t.Fatalf("nodes_total %d, %d nodes", screen.NodeTotal, len(nodes))
			}
		})
	}
	for _, name := range []string{"settings-list", "settings-keyboard", "contacts-new-sheet", "maps-alert"} {
		if !slices.Contains(names, name) {
			t.Errorf("no recording of %s", name)
		}
	}
	if diffs < 3 {
		t.Errorf("only %d recorded diffs ran", diffs)
	}
}

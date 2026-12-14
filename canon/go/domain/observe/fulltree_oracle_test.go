package observe_test

import (
	_ "embed"
	"encoding/json"
	"path"
	"reflect"
	"testing"

	"frostline/domain/observe"
)

// The fixtures are Python's get_tree (testdata/fulltree/record.py) run over four screens: the inputs it read and what it
// returned. Compose must give the same nodes in the fields callers read.

//go:embed testdata/fulltree/screens.json
var screensJSON []byte

//nolint:govet // a test fixture, read as it is recorded
type screenFixture struct {
	Resident struct {
		Nodes   []json.RawMessage `json:"nodes"`
		Windows []observe.Window  `json:"windows"`
	} `json:"resident"`
	Hosted []struct {
		Process string `json:"process"`
		Reply   struct {
			Nodes   []json.RawMessage `json:"nodes"`
			Windows []observe.Window  `json:"windows"`
			RunMS   *float64          `json:"run_ms"`
		} `json:"reply"`
		PID int `json:"pid"`
	} `json:"hosted"`
	RemoteHosts *struct {
		Hosts []observe.RemoteHost `json:"hosts"`
	} `json:"remotehosts"`
	Hit *struct {
		Argument string `json:"argument"`
		Reply    struct {
			Answers     []float64 `json:"answers"`
			RemoteViews float64   `json:"remote_views"`
		} `json:"reply"`
	} `json:"hit"`
	Alert    *alertFixture `json:"alert"`
	Name     string        `json:"name"`
	Expected struct {
		Nodes  []map[string]any `json:"nodes"`
		Hosted []struct {
			Process string  `json:"process"`
			PID     int     `json:"pid"`
			Nodes   int     `json:"nodes"`
			RunMS   float64 `json:"run_ms"`
		} `json:"hosted"`
		Placed    []map[string]any `json:"hosted_placed"`
		Occlusion map[string]any   `json:"hosted_occlusion"`
	} `json:"expected"`
}

//nolint:govet // a test fixture
type alertFixture struct {
	Title        string                `json:"title"`
	Message      string                `json:"message"`
	Platter      []float64             `json:"platter"`
	MessageFrame []float64             `json:"message_frame"`
	Buttons      []observe.AlertButton `json:"buttons"`
	Serial       uint64                `json:"serial"`
}

func decodeNodes(t *testing.T, raws []json.RawMessage) []observe.Node {
	t.Helper()
	nodes := make([]observe.Node, len(raws))
	for i, raw := range raws {
		if err := json.Unmarshal(raw, &nodes[i]); err != nil {
			t.Fatalf("node %d: %v", i, err)
		}
	}
	return nodes
}

// readKeys are the node fields callers read; a missing field and a zero one are the same thing to them.
var readKeys = []string{"i", "p", "d", "cls", "label", "text", "id", "synthetic", "process", "pid", "hi", "wi", "f", "c", "vis",
	"button", "field", "secure", "hit", "occluded"}

func fieldsRead(node map[string]any) map[string]any {
	out := map[string]any{}
	for _, key := range readKeys {
		v, ok := node[key]
		if !ok || v == nil || v == false || v == "" || v == 0.0 {
			continue
		}
		if key == "occluded" {
			v = true // Python names what covers the node ("app"); the domain keeps a flag and OccludedBy
		}
		out[key] = v
	}
	return out
}

func TestComposeMatchesPythonGetTree(t *testing.T) {
	var screens []screenFixture
	if err := json.Unmarshal(screensJSON, &screens); err != nil {
		t.Fatal(err)
	}
	if len(screens) != 4 {
		t.Fatalf("want 4 recorded screens, have %d", len(screens))
	}
	for i := range screens {
		screen := &screens[i]
		t.Run(screen.Name, func(t *testing.T) {
			parts := observe.Parts{Windows: screen.Resident.Windows}
			for _, h := range screen.Hosted {
				parts.Hosted = append(parts.Hosted, observe.HostedTree{PID: h.PID, Process: path.Base(h.Process),
					Nodes: decodeNodes(t, h.Reply.Nodes), Windows: h.Reply.Windows, RunMS: h.Reply.RunMS})
			}
			if screen.RemoteHosts != nil {
				parts.Hosts = func() ([]observe.RemoteHost, error) { return screen.RemoteHosts.Hosts, nil }
			}
			if screen.Hit != nil {
				parts.Hit = func(points []observe.Point) (observe.HitAnswer, error) {
					if got := observe.HitPointsArgument(points); got != screen.Hit.Argument {
						t.Errorf("hit test argument\n got %q\nwant %q", got, screen.Hit.Argument)
					}
					return observe.HitAnswer{Answers: screen.Hit.Reply.Answers, RemoteViews: screen.Hit.Reply.RemoteViews}, nil
				}
			}
			if a := screen.Alert; a != nil {
				parts.Alert = &observe.AlertFile{Title: a.Title, Message: a.Message, Platter: a.Platter, MessageFrame: a.MessageFrame,
					Buttons: a.Buttons, Serial: a.Serial}
			}
			nodes, report := observe.Compose(decodeNodes(t, screen.Resident.Nodes), &parts)
			if len(nodes) != len(screen.Expected.Nodes) {
				t.Fatalf("%d nodes, Python returned %d", len(nodes), len(screen.Expected.Nodes))
			}
			for n := range nodes {
				raw, err := json.Marshal(&nodes[n])
				if err != nil {
					t.Fatal(err)
				}
				var got map[string]any
				if err := json.Unmarshal(raw, &got); err != nil {
					t.Fatal(err)
				}
				if want := screen.Expected.Nodes[n]; !reflect.DeepEqual(fieldsRead(got), fieldsRead(want)) {
					t.Errorf("node %d\n got %v\nwant %v", n, fieldsRead(got), fieldsRead(want))
				}
				if want := screen.Expected.Nodes[n]["occluded"]; (want == "app") != (nodes[n].OccludedBy == "app") {
					t.Errorf("node %d: occluded by %q, Python %v", n, nodes[n].OccludedBy, want)
				}
			}
			if len(report.Hosted) != len(screen.Expected.Hosted) {
				t.Fatalf("hosted %v, Python %v", report.Hosted, screen.Expected.Hosted)
			}
			for h, want := range screen.Expected.Hosted {
				if got := report.Hosted[h]; got.Process != want.Process || got.PID != want.PID || got.Nodes != want.Nodes {
					t.Errorf("hosted %d: %+v, Python %+v", h, got, want)
				}
			}
			if len(report.Placed) != len(screen.Expected.Placed) {
				t.Fatalf("placed %v, Python %v", report.Placed, screen.Expected.Placed)
			}
			for p, want := range screen.Expected.Placed {
				if got := report.Placed[p]; got.DX != want["dx"] || got.DY != want["dy"] || float64(got.Ctx) != want["ctx"] {
					t.Errorf("placement %d: %+v, Python %v", p, got, want)
				}
			}
			var occlusion map[string]any
			if raw := report.OcclusionReply(1); raw != nil { // record.py's orientation is 1
				if err := json.Unmarshal(raw, &occlusion); err != nil {
					t.Fatal(err)
				}
			}
			if !reflect.DeepEqual(occlusion, screen.Expected.Occlusion) {
				t.Errorf("hosted_occlusion %v, Python %v", occlusion, screen.Expected.Occlusion)
			}
		})
	}
}

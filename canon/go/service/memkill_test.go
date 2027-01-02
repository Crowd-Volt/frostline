package service

import (
	"context"
	"encoding/json"
	"errors"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/ports"
)

// A call that needs a device the kernel ended at its memory ceiling says so: when, how much of which limit, the app, and the up
// that starts it again. The calls that read what the device left or start it again pass, and so does a device that was not
// killed or whose record cannot be read.
func TestACallOnADeviceEndedAtItsMemoryCeilingSaysWhenAndHowMuch(t *testing.T) {
	ended := time.Date(2026, 12, 14, 0, 1, 2, 0, time.UTC)
	kills := map[model.DeviceID]ports.MemoryKill{
		"d1": {Ended: ended, Session: "s-1", App: "Big Feed", Peak: 3_900_000_000, Limit: 4_000_000_000, Kills: 1},
		"":   {App: "-x"},
		"d3": {App: "Feed", Variant: "runtime.ios-27.2-24B8117-arm64"},
	}
	g := &MemoryKillGate{Now: func() time.Time { return ended.Add(3 * time.Minute) }, Killed: func(_ context.Context, d model.DeviceID) (ports.MemoryKill, bool, error) {
		if d == "broken" {
			return ports.MemoryKill{App: "x"}, true, errors.New("the store did not answer")
		}
		kill, ok := kills[d]
		return kill, ok, nil
	}}
	yes := true
	look := Verb{Name: "look", Guard: Guard{Screen: &yes}}
	f := g.Refusal(t.Context(), &look, "d1")
	if f == nil || f.Class != ClassSession || f.Next != "frostline limits" || !slices.Equal(f.Said().Or, []string{"frostline --device d1 up 'Big Feed'"}) || f.Text("reason") != "out-of-memory" {
		t.Fatalf("%+v", f)
	}
	for _, said := range []string{"the kernel ended device d1 at its memory ceiling 3 min ago (2026-12-14T00:01:02Z)", "it reached 3.9 GB of its 4.0 GB memory limit",
		"so look cannot run on it; nothing was done"} {
		if !strings.Contains(f.Message, said) {
			t.Errorf("%q does not say %q", f.Message, said)
		}
	}
	var detail map[string]any
	if err := json.Unmarshal(f.Object("look")["memory_kill"], &detail); err != nil {
		t.Fatal(err)
	}
	if detail["ended"] != float64(ended.Unix()) || detail["peak_bytes"] != 3.9e9 || detail["limit_bytes"] != 4e9 || detail["app"] != "Big Feed" ||
		detail["session"] != "s-1" {
		t.Fatalf("memory_kill %v", detail)
	}
	f = g.Refusal(t.Context(), &look, "d3")
	if f == nil || !slices.Equal(f.Said().Or, []string{"frostline --device d3 up Feed --runtime 27.2"}) { // on the iOS it ran
		t.Fatalf("%+v", f)
	}
	// the solo device, with no end time, no size, and an app name a shell would read as an option
	f = g.Refusal(t.Context(), &look, "")
	if f == nil || f.Next != "frostline limits" || !slices.Equal(f.Said().Or, []string{"frostline app list"}) || !strings.HasPrefix(f.Message, "the kernel ended the device at its memory ceiling. ") {
		t.Fatalf("solo: %+v", f)
	}
	for _, v := range []Verb{{Name: "up", Guard: Guard{Screen: &yes}}, {Name: "relaunch", Guard: Guard{Screen: &yes}}, {Name: "down", Guard: Guard{Screen: &yes}},
		{Name: "status"}, {Name: "logs"}, {Name: "autopsy", Guard: Guard{Screen: &yes}}} {
		if f := g.Refusal(t.Context(), &v, "d1"); f != nil {
			t.Errorf("%s on a killed device was refused: %+v", v.Name, f)
		}
	}
	for _, d := range []string{"d2", "broken"} {
		if f := g.Refusal(t.Context(), &look, d); f != nil {
			t.Errorf("%s: %+v", d, f)
		}
	}
	var none *MemoryKillGate
	if f := none.Refusal(t.Context(), &look, "d1"); f != nil {
		t.Fatalf("no gate: %+v", f)
	}
	if f := (&Server{}).memoryKillRefusal(&look, &wire.Call{Verb: "look", Device: "d1"}); f != nil {
		t.Fatalf("no gate on the server: %+v", f)
	}
	s := &Server{cfg: Config{MemoryKill: g}}
	if f := s.memoryKillRefusal(&look, &wire.Call{Verb: "look", Device: "d1"}); f == nil || f.Text("reason") != "out-of-memory" {
		t.Fatalf("the server's gate: %+v", f)
	}
}

func TestAgoText(t *testing.T) {
	for _, c := range []struct {
		want string
		d    time.Duration
	}{{"just now", 0}, {"40 s ago", 40 * time.Second}, {"12 min ago", 12 * time.Minute}, {"3 h ago", 3 * time.Hour}, {"2 days ago", 50 * time.Hour}} {
		if got := agoText(c.d); got != c.want {
			t.Errorf("%s: %q, want %q", c.d, got, c.want)
		}
	}
}

// The gate over the real catalog: every name on the pass list is a verb, and a verb added to the catalog is answered with the kill
// unless someone puts it on the list (the same rule as the pause gate's).
func TestTheMemoryKillGateOverTheCatalog(t *testing.T) {
	m, err := ManifestFromSchema(catalog(t))
	if err != nil {
		t.Fatal(err)
	}
	for _, name := range memoryKillPasses() {
		if _, ok := m.Lookup(name); !ok {
			t.Errorf("memoryKillPasses names %q, which the catalog does not have", name)
		}
	}
	applies := []string{}
	for name, v := range m.verbs {
		if MemoryKillApplies(&v) {
			applies = append(applies, name)
		}
	}
	slices.Sort(applies)
	for _, name := range []string{"look", "tap", "type", "swipe", "wait", "expect", "device home", "device open-url", "frame", "record"} {
		if !slices.Contains(applies, name) {
			t.Errorf("%s must say the device was killed", name)
		}
	}
	for _, name := range []string{"up", "relaunch", "down", "status", "logs", "device list", "autopsy", "report", "app add", "test", "_shot", "_prewarm"} {
		if slices.Contains(applies, name) {
			t.Errorf("%s must run on a killed device", name)
		}
	}
	want := []string{"device accessibility", "device appearance", "device at", "device background-task", "device bluetooth", "device camera", "device clipboard", "device conditions", "device face-id", "device foreground", "device haptics", "device home", "device keyboard", "device location",
		"device lock", "device media", "device memory", "device motion", "device open-url", "device posture", "device privacy", "device profile", "device push", "device rotate", "device shake", "device unlock", "device web", "expect", "frame",
		"gesture", "key", "live", "look", "record", "scene",
		"swipe", "tap", "type", "wait"}
	if !slices.Equal(applies, want) {
		t.Fatalf("calls a killed device answers with its kill: %v, want %v (a change here is a decision: say it in the PR)", applies, want)
	}
}

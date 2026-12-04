package codemode

import (
	"encoding/json"
	"slices"
	"strings"
	"testing"
)

func searchPaths(t *testing.T, surface *Surface, args string) []string {
	t.Helper()
	page, err := surface.Search([]byte(args))
	if err != nil {
		t.Fatalf("search %s: %v", args, err)
	}
	paths := make([]string, 0, len(page.Items))
	for i := range page.Items {
		paths = append(paths, page.Items[i].Path)
	}
	return paths
}

func loadSurface(t *testing.T) *Surface {
	t.Helper()
	surface, err := Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	return surface
}

// The DJ team's searches on 11-29 that returned [] (items 8 and 18), and the words an agent is likely to try. Each wanted
// method must be among the first `top` results.
func TestSearchAnswersTheWordsAnAgentUses(t *testing.T) {
	surface := loadSurface(t)
	for _, c := range []struct {
		query string
		want  []string
		top   int
	}{
		{"openUrl", []string{"d.device.openUrl"}, 1},
		{"openUrl deep link", []string{"d.device.openUrl"}, 1},
		{"deep link", []string{"d.device.openUrl"}, 1},
		{"how do I open a deep link", []string{"d.device.openUrl"}, 1},
		{"openLink", []string{"d.device.openUrl"}, 1},
		{"open_url", []string{"d.device.openUrl"}, 1},
		{"record video", []string{"d.watch", "d.motion.start"}, 2},
		{"record video take openLink deep link screenshot", []string{"d.watch", "d.device.openUrl", "d.look"}, 5},
		{"TapTarget", []string{"d.tap"}, 1},
		{"device name create", []string{"d.on"}, 1},
		{"screenshot", []string{"d.look"}, 1},
		{"cell frame", []string{"d.look"}, 1},
		{"double-tap", []string{"d.tap"}, 1},
		{"tap-label", []string{"d.tap"}, 1},
		{"ui-tree", []string{"d.look"}, 1},
		{"wait_stable", []string{"d.wait"}, 1},
		{"back", []string{"d.key", "d.tap"}, 2},
		{"rotate", []string{"d.device.rotate"}, 1},
		{"dark mode", []string{"d.device.appearance"}, 1},
		{"scrol", []string{"d.swipe"}, 2},                 // a dropped letter (d.tap takes a scroll option too)
		{"apperance", []string{"d.device.appearance"}, 2}, // a typo of a name
	} {
		got := searchPaths(t, surface, Quote(c.query, false))
		head := got[:min(c.top, len(got))]
		for _, want := range c.want {
			if !slices.Contains(head, want) {
				t.Errorf("search(%q): %s is not in the first %d of %v", c.query, want, c.top, got)
			}
		}
	}
}

// The DJ team's setup (Metro and backends on the agent's machine): its words find the entries that say which tool does it.
func TestSearchFindsNetForwardAndRNAndTheToolsThatDoThem(t *testing.T) {
	surface := loadSurface(t)
	for query, want := range map[string]string{
		"forward":            "net",
		"metro":              "rn",
		"react native":       "rn",
		"expo":               "rn",
		"backend":            "d.net.status",
		"rn up":              "rn",
		"development server": "d.net.forward",
	} {
		got := searchPaths(t, surface, Quote(query, false))
		if !slices.Contains(got[:min(4, len(got))], want) {
			t.Errorf("search(%q): %s is not in the first four of %v", query, want, got)
		}
	}
	page, err := surface.Search([]byte(`"forward"`))
	if err != nil {
		t.Fatal(err)
	}
	for _, item := range page.Items {
		if (item.Path == "d.net.forward" || item.Path == "net") && !strings.Contains(item.Description, `net({action: "forward"`) {
			t.Errorf("the entry does not say which tool carries a forward: %q", item.Description)
		}
	}
}

func TestSearchStaysEmptyForWordsNoMethodHas(t *testing.T) {
	surface := loadSurface(t)
	for _, query := range []string{"_supervise", "d.verb", "gamepad vibration", "zzzz"} {
		if got := searchPaths(t, surface, Quote(query, false)); len(got) != 0 {
			t.Errorf("search(%q) = %v, want nothing", query, got)
		}
	}
}

func TestSearchShowsTheTypeTheQueryNames(t *testing.T) {
	surface := loadSurface(t)
	page, err := surface.Search([]byte(`"TapTarget"`))
	if err != nil || len(page.Items) == 0 {
		t.Fatal(err)
	}
	if want := "type TapTarget = string | Point | "; !strings.HasPrefix(page.Items[0].Types, want) {
		t.Fatalf("types %q", page.Items[0].Types)
	}
	var wire struct {
		Items []Entry `json:"items"`
	}
	if err = json.Unmarshal([]byte(page.PythonJSON(true, false)), &wire); err != nil || wire.Items[0] != page.Items[0] {
		t.Fatalf("the wire item differs: %v %+v", err, wire.Items[0])
	}
	other, err := surface.Search([]byte(`"tap"`))
	if err != nil || other.Items[0].Types != "" {
		t.Fatalf("a plain query adds no types: %v %q", err, other.Items[0].Types)
	}
}

func TestSearchPagesByNamespaceInCatalogOrder(t *testing.T) {
	surface := loadSurface(t)
	first, err := surface.Search([]byte(`{"namespace":"frame","limit":2}`))
	if err != nil || first.Next == nil || first.Remaining != 2 {
		t.Fatalf("%v %+v", err, first)
	}
	got := searchPaths(t, surface, `{"namespace":"frame"}`)
	if want := []string{"d.frame.freeze", "d.frame.step", "d.frame.resume", "d.frame.status"}; !slices.Equal(got, want) {
		t.Fatalf("%v", got)
	}
	if got = searchPaths(t, surface, `{"namespace":"frame","query":"resume"}`); !slices.Equal(got, []string{"d.frame.resume"}) {
		t.Fatalf("%v", got)
	}
}

func TestSearchRefusesBadArguments(t *testing.T) {
	surface := loadSurface(t)
	for _, args := range []string{
		`{"limit":true}`, `{"limit":0}`, `{"limit":51}`, `{"limit":2.0}`, `{"offset":-1}`, `{"namespace":"internal"}`,
		`{"query":null}`, `{"query":5}`, `{"query":"` + strings.Repeat("x", 121) + `"}`, `{"bogus":1}`, `[]`,
	} {
		if _, err := surface.Search([]byte(args)); err == nil {
			t.Errorf("search %s was accepted", args)
		}
	}
	if got := searchPaths(t, surface, `{"offset":1000000000000000000000000000000}`); len(got) != 0 {
		t.Fatalf("%v", got)
	}
}

//go:build linux

package run

import (
	"fmt"
	"testing"

	"frostline/codemode/runjson"
)

// The calls the docs show, run as a script: a form that is declared and that the prelude does not take type-checks and then throws.
func TestConditionsAreCalledAsTheDocsSay(t *testing.T) {
	refused := []any{runjson.Object{"host": "api.example.test", "port": 8443, "times": 1, "why": "these conditions do not carry port 8443"}}
	device := func(argv []string, _ [][]string) runjson.Object {
		if len(argv) < 2 || argv[0] != "device" || argv[1] != "conditions" {
			return runjson.Object{"ok": false, "error": "usage"}
		}
		return runjson.Object{"ok": true, "conditions": runjson.Object{"name": "Slow 4G", "line": "150 ms"}, "outside": []any{},
			"refused": refused, "ports": []any{80, 443}}
	}
	result, events := tyRun(t, `
const now = d.device.conditions("Slow 4G", {slower: 4});
d.device.conditions();
d.device.conditions({delay: 300, save: "Basement bar"});
d.device.conditions({port: now.refused[0].port});
d.device.conditions("3G", {port: [8443, 9000]});
console.log(JSON.stringify([now.conditions.name, now.ports, now.refused[0].host, now.refused[0].port]));
`, "ts", device, nil, nil)
	tySame(t, tyValue(t, result, events), `["Slow 4G", [80, 443], "api.example.test", 8443]`)
	want := `[["device" "conditions" "--slower=4" "Slow 4G"] ["device" "conditions"] ["device" "conditions" "--delay=300" "--save=Basement bar"] ["device" "conditions" "--port=8443"] ["device" "conditions" "--port=8443" "--port=9000" "3G"]]`
	if got := fmt.Sprintf("%q", events); got != want {
		t.Errorf("the calls were %s, want %s", got, want)
	}
}

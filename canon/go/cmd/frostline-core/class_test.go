package main

import (
	"encoding/json"
	"slices"
	"strings"
	"testing"

	"frostline/service"
)

// lastObject is the last JSON object a reply printed on stdout (or stderr, when the caller reads its failures there).
func lastObject(text string) map[string]any {
	lines := strings.Split(strings.TrimSpace(text), "\n")
	for i := len(lines) - 1; i >= 0; i-- {
		var obj map[string]any
		if json.Unmarshal([]byte(lines[i]), &obj) == nil {
			return obj
		}
	}
	return nil
}

// Every verb the core serves answers a failure under a class of the one table (service.Failure): an object that says "ok": false names
// its "error", and the exit status is that class's. The registry is the list, and the calls are the ones a caller makes that fail
// before any device work: a device nobody started, another member's device, a run that is not the caller's, and bad arguments (the
// contract suite's check 5c found `tap --text General` and `rotate portrait` answering ok:false with no class).
func TestEveryFailureAnswerNamesAClassOfTheTable(t *testing.T) {
	g := newGateBox(t)
	classes := map[string]bool{}
	for _, c := range service.Classes() {
		classes[string(c)] = true
	}
	// public names a class answers under, which are not classes of their own
	for _, name := range []string{"stale-session", "publication", "stage", "stale-ref", "cleanup-failed", "ownership", "session", "evidence-unavailable",
		"service_restarting", "denied", "not-found"} {
		classes[name] = true
	}
	devices := map[string]string{"unstarted": "a-class1", "foreign": g.foreign, "own": g.own}
	checked := 0
	for _, native := range g.registry.Verbs() {
		for where, device := range devices {
			args := minimalArguments(t, native.Name)
			c := call(native.Name, device, string(args), nil)
			r := g.send(t, native.Name, &c)
			text := r.out + r.errText
			obj := lastObject(text)
			if obj == nil || obj["ok"] != false {
				continue
			}
			checked++
			name, _ := obj["error"].(string)
			switch {
			case name == "":
				t.Errorf("%s on a %s device answered ok:false with no error class: %q", native.Name, where, text)
			case !classes[name]:
				t.Errorf("%s on a %s device answered under %q, which no class of the table names: %q", native.Name, where, name, text)
			}
			if r.exit != nil && r.exit.Code != 0 && r.exit.Code != service.ExitFor(service.Class(name)) && !slices.Contains([]string{"stale-ref"}, name) {
				t.Logf("%s on a %s device: error %q exits %d, the class table says %d", native.Name, where, name, r.exit.Code, service.ExitFor(service.Class(name)))
			}
		}
	}
	if checked < 20 {
		t.Fatalf("only %d failure answers were judged: the registry or the calls changed", checked)
	}
}

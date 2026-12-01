package main

import (
	"encoding/json"
	"maps"
	"strings"
	"testing"

	"frostline/service"
)

// badUsage is, for every verb whose calls the pipeline's read stage may refuse (service.ReadRefused), a call the verb answers as a
// usage error from its arguments alone. A nil row is a verb with nothing to refuse before the device (it declares service.NoUsage).
// The registry is the list: a read-stage verb with no row fails TestUsageIsAnsweredBeforeTheReadGate, so a new one states its case.
var badUsage = map[string][]string{
	"record":      {`{"seconds":"wall:1201s"}`, `{"max_mb":0}`, `{"background":true,"stop":true}`},
	"look":        {`{"labels":-1}`},
	"screenshot":  {`{"scale":9}`, `{"path":"relative/out.png"}`},
	"motion":      {`{"action":"start","mb":0}`},
	"frame":       {`{"action":"freeze","hz":0}`, `{"action":"freeze","idle_timeout":0}`},
	"ui-tree":     nil,
	"audio":       {`{"window":0}`, `{"fps":0}`},
	"expect":      {`{"visible":null}`},
	"find":        {`{"wait":"never"}`},
	"wait-for":    {`{"timeout":"never"}`, `{"new":true,"include_typed":true}`},
	"wait-stable": {`{"timeout":"never"}`},
}

// A usage error needs no device state: on a device nobody has started, a call whose arguments are wrong is a usage error, not
// the read gate's no-session (the refusal a member got for `record --seconds wall:1201s` on a registry device).
func TestUsageIsAnsweredBeforeTheReadGate(t *testing.T) {
	g := newGateBox(t)
	const device = "a-usage1" // a name the member may start, which nobody has
	seen := 0
	for _, native := range g.registry.Verbs() {
		if native.Read != service.ReadRefused {
			continue
		}
		seen++
		cases, listed := badUsage[native.Name]
		if !listed {
			t.Errorf("%s is refused by the read stage and has no bad-usage row in this test", native.Name)
			continue
		}
		if native.Usage == nil {
			t.Errorf("%s declares no usage check", native.Name)
		}
		for _, bad := range cases {
			t.Run(native.Name+bad, func(t *testing.T) {
				args := minimalArguments(t, native.Name)
				merged := mergeArguments(t, args, bad)
				before := g.spy.ranCount(native.Name)
				c := call(native.Name, device, merged, nil)
				r := g.send(t, native.Name, &c)
				text := r.out + r.errText
				if !strings.Contains(text, `"error":"usage"`) && !strings.Contains(text, `"error": "usage"`) {
					t.Errorf("%s %s on a device nobody started was not a usage error: exit %+v out %q", native.Name, bad, r.exit, text)
				}
				if g.spy.ranCount(native.Name) != before {
					t.Errorf("%s ran its handler on a usage error the stage should have answered", native.Name)
				}
			})
		}
	}
	if seen < 6 {
		t.Fatalf("only %d verbs are refused by the read stage: the registry or this test changed", seen)
	}
}

// mergeArguments is base with the keys of extra set over it.
func mergeArguments(t *testing.T, base json.RawMessage, extra string) string {
	t.Helper()
	merged := map[string]any{}
	if err := json.Unmarshal(base, &merged); err != nil {
		t.Fatal(err)
	}
	over := map[string]any{}
	if err := json.Unmarshal([]byte(extra), &over); err != nil {
		t.Fatal(err)
	}
	maps.Copy(merged, over)
	out, err := json.Marshal(merged)
	if err != nil {
		t.Fatal(err)
	}
	return string(out)
}

// The usage stage answers a bad call with the fields the refusal carries, as the handler's own answer did: record's refusal of a
// take over the host limit names the limit (host_cap_s), which the user checks and agents read (canary r15, check 5).
func TestUsageRefusalKeepsItsFields(t *testing.T) {
	g := newGateBox(t)
	args := mergeArguments(t, minimalArguments(t, "record"), `{"seconds":"wall:1201s"}`)
	c := call("record", "a-usage2", args, nil)
	r := g.send(t, "record", &c)
	text := r.out + r.errText
	if !strings.Contains(text, `"host_cap_s":1200`) && !strings.Contains(text, `"host_cap_s": 1200`) {
		t.Errorf("the usage refusal lost its fields: %q", text)
	}
}

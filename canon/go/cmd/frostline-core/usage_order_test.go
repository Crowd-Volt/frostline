package main

import (
	"encoding/json"
	"maps"
	"strings"
	"testing"

	"frostline/api/wire"
)

// badUsage is, for every verb that declares a usage check (Native.Usage), a call the verb answers as a usage error from its arguments
// alone. A nil row is a verb with nothing to refuse before the device (it declares service.NoUsage). The registry is the list: a
// verb that declares a usage check and has no row fails TestUsageIsAnsweredBeforeTheDevice, so a new one states its case.
var badUsage = map[string][]string{
	"record":            {`{"seconds":"wall:1201s"}`, `{"max_mb":0}`, `{"background":true,"stop":true}`},
	"look":              {`{"labels":-1}`, `{"out":"relative/out.png"}`, `{"scale":"native"}`, `{"raw":true,"image":true}`, `{"out":"/x.png","raw":true}`},
	"motion":            {`{"action":"start","mb":0}`},
	"frame":             {`{"action":"freeze","hz":0}`, `{"action":"freeze","idle_timeout":0}`},
	"expect":            {`{"visible":null}`},
	"wait":              {`{"label":"A","still":true}`},
	"device appearance": {`{"style":"sepia"}`},
	"device rotate":     {`{"orientation":"sideways"}`, `{"orientation":"0"}`},
	"device posture":    {`{"state":"flat"}`},
}

// A usage error needs no device state: on a device nobody has started, a call whose arguments are wrong is a usage error, not
// no-session (the refusal `record --seconds wall:1201s` got on a registry device).
func TestUsageIsAnsweredBeforeTheDevice(t *testing.T) {
	g := newGateBox(t)
	const device = "a-usage1" // a name nobody has started
	seen := 0
	for _, native := range g.registry.Verbs() {
		if native.Usage == nil {
			continue
		}
		seen++
		cases, listed := badUsage[native.Name]
		if !listed {
			t.Errorf("%s declares a usage check and has no bad-usage row in this test", native.Name)
			continue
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
					t.Errorf("%s ran its handler on a usage error the pipeline should have answered", native.Name)
				}
			})
		}
	}
	if seen < 6 {
		t.Fatalf("only %d verbs declare a usage check: the registry or this test changed", seen)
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

// A front argument (verbs.json `front`) that reaches the service is refused before the device, and both readers get what, why and
// the way on: a script from the object, a person from the lines.
func TestFrontArgumentIsRefusedWithWhyAndNext(t *testing.T) {
	g := newGateBox(t)
	args := mergeArguments(t, minimalArguments(t, "look"), `{"compare":"base.png"}`)
	for mode, want := range map[wire.OutputMode][]string{
		wire.OutputJSON: {`"error":"usage"`, `"message":"look --compare `, `"why":"Only the frostline command`, `"next":"call look without --compare, or run frostline look with --compare in a shell (if you just did, update frostline`},
		wire.OutputHuman: {"frostline: look --compare does not run in the Frostline service", "\n  Only the frostline command",
			"\n  Next:  call look without --compare, or run frostline look with --compare in a shell"},
	} {
		before := g.spy.ranCount("look")
		c := call("look", "a-usage3", args, nil)
		c.Output = mode
		r := g.send(t, "look", &c)
		for _, part := range want {
			if !strings.Contains(r.out+r.errText, part) {
				t.Errorf("%v: no %q in %q %q", mode, part, r.out, r.errText)
			}
		}
		if g.spy.ranCount("look") != before {
			t.Errorf("%v: look ran", mode)
		}
	}
}

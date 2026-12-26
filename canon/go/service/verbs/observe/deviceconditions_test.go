package observeverbs

import (
	"context"
	"encoding/json"
	"errors"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/domain/conditions"
	"frostline/domain/model"
	"frostline/ports"
)

// heldConditions is a box that takes every request, and remembers.
type heldConditions struct {
	device model.DeviceID
	why    string
	broken string // what is wrong with the person's own presets
	own    []conditions.Preset
	now    ports.ConditionsNow
	sets   int
	late   bool // no answer comes in time
}

func (h *heldConditions) Set(_ context.Context, device model.DeviceID, p *conditions.Preset, seed uint64) (ports.ConditionsNow, error) {
	h.sets++
	h.device = device
	if h.late {
		return ports.ConditionsNow{}, ports.ErrConditionsUnknown
	}
	if h.why != "" {
		return ports.ConditionsNow{}, &ports.ErrConditionsNotMet{Why: h.why}
	}
	h.now = ports.ConditionsNow{Preset: p, Seed: seed, Since: time.Unix(1000, 0), Outside: h.now.Outside}
	return h.now, nil
}
func (h *heldConditions) Now(context.Context, model.DeviceID) (ports.ConditionsNow, error) {
	return h.now, nil
}
func (h *heldConditions) Own(context.Context) ([]conditions.Preset, error) {
	if h.broken != "" {
		return nil, errors.New(h.broken)
	}
	return h.own, nil
}

func (h *heldConditions) Save(_ context.Context, p *conditions.Preset) error {
	if len(h.own) == 2 {
		return errors.New("this account has 2 presets of its own, the most it can have")
	}
	h.own = append(h.own, *p)
	return nil
}

func (h *heldConditions) Remove(_ context.Context, name string) (bool, error) {
	for i := range h.own {
		if h.own[i].Name == name {
			h.own = append(h.own[:i], h.own[i+1:]...)
			return true, nil
		}
	}
	return false, nil
}

func conditionsOf(t *testing.T, got answer) (name, line string) {
	t.Helper()
	var shown struct {
		Name string `json:"name"`
		Line string `json:"line"`
	}
	_ = json.Unmarshal(got.body["conditions"], &shown)
	return shown.Name, shown.Line
}

func TestAPresetIsPutOnTheCallersDeviceByName(t *testing.T) {
	t.Parallel()
	held := &heldConditions{}
	rig := conditionsRig(held)
	got := rig.serve(t, "device conditions", `{"preset":"slow 4g"}`)
	name, line := conditionsOf(t, got)
	if !got.flag("ok") || name != "Slow 4G" || line != "150 ms round trip, 1.44 Mbps down, 675 kbps up" || held.device != "d1" || held.now.Seed != 1 {
		t.Fatalf("%s (device %q, seed %d)", got.stdout, held.device, held.now.Seed)
	}
	got = rig.serve(t, "device conditions", `{"preset":"Slow 4G","slower":4,"seed":9}`)
	if name, line = conditionsOf(t, got); name != "Slow 4G, changed" || !strings.HasSuffix(line, "CPU 4x slower than normal here") || held.now.Seed != 9 {
		t.Errorf("a preset with a change: %s", got.stdout)
	}
	got = rig.serve(t, "device conditions", `{"delay":300,"drops":"30,5"}`)
	if name, _ = conditionsOf(t, got); name != conditions.Custom || held.now.Preset.Network.DropForS != 5 {
		t.Errorf("numbers alone: %s", got.stdout)
	}
	if got = rig.serve(t, "device conditions", `{"preset":"off"}`); string(got.body["conditions"]) != "null" || held.now.Preset != nil {
		t.Errorf("off: %s", got.stdout)
	}
}

func TestStatusAndListChangeNothing(t *testing.T) {
	t.Parallel()
	held := &heldConditions{own: []conditions.Preset{{Name: "Basement", Slower: 2, Own: true}}}
	rig := conditionsRig(held)
	for _, args := range []string{`{}`, `{"preset":"status"}`, `{"preset":"list"}`} {
		if got := rig.serve(t, "device conditions", args); !got.flag("ok") || held.sets != 0 {
			t.Errorf("%s: %s", args, got.stdout)
		}
	}
	text := rig.serveHuman(t, "device conditions", `{"preset":"list"}`)
	for _, want := range []string{"Crowded venue", "gone for about 5 s about every 30 s", "Basement", "yours", "not a named phone"} {
		if !strings.Contains(text, want) {
			t.Errorf("the table does not say %q:\n%s", want, text)
		}
	}
}

func TestAnAnswerSaysWhatTheConditionsDoNotReach(t *testing.T) {
	t.Parallel()
	held := &heldConditions{now: ports.ConditionsNow{Outside: []string{"203.0.113.9:443"}}}
	rig := conditionsRig(held)
	got := rig.serve(t, "device conditions", `{"preset":"3G"}`)
	if string(got.body["outside"]) != `["203.0.113.9:443"]` || got.str("next") != "frostline --device d1 relaunch" || got.str("hint") == "" {
		t.Errorf("%s", got.stdout)
	}
	if text := rig.serveHuman(t, "device conditions", `{}`); !strings.Contains(text, "At full speed all the same: 203.0.113.9:443") {
		t.Errorf("%s", text)
	}
	held.now = ports.ConditionsNow{Ended: "the process that kept the conditions ended"}
	if got = rig.serve(t, "device conditions", `{}`); got.str("ended") == "" || string(got.body["conditions"]) != "null" {
		t.Errorf("a keeper that died is not said: %s", got.stdout)
	}
}

func TestARefusedPortIsNoPuzzle(t *testing.T) {
	t.Parallel()
	slow, _ := conditions.Find(conditions.BuiltIn(), "Slow 4G")
	full := slow
	full.Carry([]int{1, 2, 3, 4})
	at := func(host string, port int) conditions.Refused {
		return conditions.Refused{Host: host, Port: port, Times: 2, Why: "these conditions do not carry port " + strconv.Itoa(port)}
	}
	for _, c := range []struct {
		preset     *conditions.Preset
		next, want string
		refused    []conditions.Refused
	}{
		{&slow, "frostline --device d1 device conditions --port 8443", "api.example.com:8443 was refused by these conditions, not by the server: these conditions do not carry port 8443",
			[]conditions.Refused{at("api.example.com", 8443), at("img.example.com", 8443)}},
		{&slow, "frostline --device d1 device conditions --port 1 --port 2 --port 3 --port 4", "a.test:5 was refused",
			[]conditions.Refused{at("a.test", 1), at("a.test", 2), at("a.test", 3), at("a.test", 4), at("a.test", 5)}},
		{&full, "", "a.test:5 was refused", []conditions.Refused{at("a.test", 5)}},
		{&slow, "", "a connection to port 443 was refused by these conditions, not by the server: it names none",
			[]conditions.Refused{{Port: 443, Times: 1, Why: "it names none"}}},
	} {
		rig := conditionsRig(&heldConditions{now: ports.ConditionsNow{Preset: c.preset, Ports: []int{80, 443}, Refused: c.refused}})
		got := rig.serve(t, "device conditions", `{"preset":"status"}`)
		var refused []conditions.Refused
		if err := json.Unmarshal(got.body["refused"], &refused); err != nil || !slices.Equal(refused, c.refused) || string(got.body["ports"]) != "[80,443]" ||
			got.str("next") != c.next || c.next != "" && got.str("hint") == "" {
			t.Errorf("%s", got.stdout)
		}
		if text := rig.serveHuman(t, "device conditions", `{}`); !strings.Contains(text, c.want) || !strings.Contains(text, c.next) {
			t.Errorf("%s", text)
		}
	}
	if got := conditionsRig(&heldConditions{}).serve(t, "device conditions", `{}`); string(got.body["refused"]) != "[]" {
		t.Errorf("%s", got.stdout)
	}
}

func TestAPersonNamesThePortsToCarry(t *testing.T) {
	t.Parallel()
	held := &heldConditions{}
	rig := conditionsRig(held)
	for _, c := range []struct {
		args, name string
		ports      []int
		seed       uint64
	}{
		{`{"preset":"Slow 4G","port":[8443],"seed":7}`, "Slow 4G", []int{8443}, 7},
		{`{"port":[9000,443]}`, "Slow 4G", []int{8443, 9000}, 7}, // alone: what is in force carries it too
		{`{"port":[3000],"save":"Mine"}`, "Mine", []int{3000, 8443, 9000}, 7},
		{`{"preset":"3G"}`, "3G", nil, 1},
		{`{"preset":"mine"}`, "Mine", []int{3000, 8443, 9000}, 1},
		{`{"delay":50,"port":[8443]}`, conditions.Custom, []int{8443}, 1},
	} {
		got := rig.serve(t, "device conditions", c.args)
		if name, _ := conditionsOf(t, got); !got.flag("ok") || name != c.name || !slices.Equal(held.now.Preset.Ports, c.ports) || held.now.Seed != c.seed {
			t.Errorf("%s: %s", c.args, got.stdout)
		}
	}
}

func TestABrokenFileOfPresetsStopsOnlyWhatNeedsIt(t *testing.T) {
	t.Parallel()
	slow, _ := conditions.Find(conditions.BuiltIn(), "3G")
	held := &heldConditions{broken: "presets.json: invalid character '}'", now: ports.ConditionsNow{Preset: &slow}}
	rig := conditionsRig(held)
	for _, args := range []string{`{"preset":"list"}`, `{"preset":"Basement"}`, `{"preset":"3G","save":"Basement"}`} {
		if got := rig.serve(t, "device conditions", args); got.flag("ok") || !strings.Contains(got.str("message"), "presets.json") || held.sets != 0 {
			t.Errorf("%s: %s", args, got.stdout)
		}
	}
	for _, args := range []string{`{}`, `{"preset":"status"}`, `{"preset":"Slow 4G"}`, `{"delay":100}`, `{"preset":"off"}`} {
		if got := rig.serve(t, "device conditions", args); !got.flag("ok") {
			t.Errorf("%s: %s", args, got.stdout)
		}
	}
	if held.now.Preset != nil {
		t.Error("off did not reach the device")
	}
}

func TestNoAnswerInTimeIsNotCalledNormal(t *testing.T) {
	t.Parallel()
	for _, call := range []string{`{"preset":"3G"}`, `{"preset":"off"}`} {
		got := conditionsRig(&heldConditions{late: true}).serve(t, "device conditions", call)
		if message := got.str("message"); got.flag("ok") || strings.Contains(message, "normal") || !strings.Contains(message, "not known yet") ||
			got.str("next") != "frostline --device d1 device conditions" {
			t.Errorf("%s: %s", call, got.stdout)
		}
	}
}

func TestAPresetThatWasNotSavedIsSaidToBeInForce(t *testing.T) {
	t.Parallel()
	held := &heldConditions{own: make([]conditions.Preset, 2)}
	got := conditionsRig(held).serve(t, "device conditions", `{"preset":"3G","save":"Basement"}`)
	if message := got.str("message"); got.flag("ok") || held.now.Preset == nil || strings.Contains(message, "normal") ||
		!strings.Contains(message, `"Basement" is in force on the device, but it was not saved`) {
		t.Errorf("%s", got.stdout)
	}
}

func TestLocalhostIsListedAndNotBlamedOnAnOldConnection(t *testing.T) {
	t.Parallel()
	slow, _ := conditions.Find(conditions.BuiltIn(), "3G")
	rig := conditionsRig(&heldConditions{now: ports.ConditionsNow{Preset: &slow, Outside: []string{"127.0.0.1:3000", "[::1]:53000/udp"}}})
	if got := rig.serve(t, "device conditions", `{}`); got.str("next") != "" || !strings.Contains(got.stdout, "127.0.0.1:3000") {
		t.Errorf("%s", got.stdout)
	}
	if text := rig.serveHuman(t, "device conditions", `{}`); !strings.Contains(text, "127.0.0.1:3000") || strings.Contains(text, "relaunch") {
		t.Errorf("%s", text)
	}
}

func TestAPresetOfYourOwn(t *testing.T) {
	t.Parallel()
	held := &heldConditions{}
	rig := conditionsRig(held)
	if got := rig.serve(t, "device conditions", `{"preset":"3G","loss":5,"save":"Basement bar"}`); got.str("saved") != "Basement bar" || len(held.own) != 1 {
		t.Fatalf("save: %s", got.stdout)
	}
	if got := rig.serve(t, "device conditions", `{"preset":"basement bar"}`); held.now.Preset.Network.LossPct != 5 || !got.flag("ok") {
		t.Errorf("use: %s", got.stdout)
	}
	if got := rig.serve(t, "device conditions", `{"remove":"Basement bar"}`); got.str("removed") == "" || len(held.own) != 0 {
		t.Errorf("remove: %s", got.stdout)
	}
	held.why = "this account has 8 forwards open"
	if got := rig.serve(t, "device conditions", `{"preset":"3G","save":"Never met"}`); got.flag("ok") || len(held.own) != 0 ||
		!strings.Contains(got.str("message"), "runs as normal: this account has 8 forwards open") {
		t.Errorf("a preset the device did not take was kept or not explained: %s", got.stdout)
	}
}

func TestWrongConditionsAreRefusedBeforeTheDeviceIsTouched(t *testing.T) {
	t.Parallel()
	held := &heldConditions{}
	rig := conditionsRig(held)
	for args, want := range map[string]string{
		`{"preset":"5G"}`:                 "There are: Fast 4G, Slow 4G",
		`{"preset":"off","delay":100}`:    "off takes no numbers",
		`{"slower":50}`:                   "from 1 to 8",
		`{"drops":"30"}`:                  "EVERY,FOR",
		`{"offline":true,"delay":10}`:     "goes with no other",
		`{"save":"x"}`:                    "in the same call",
		`{"slower":4,"save":"iPhone 11"}`: "do not name one",
		`{"delay":5,"save":"Offline"}`:    "every device has",
		`{"remove":"3G"}`:                 "not a preset of yours",
		`{"preset":"3G","remove":"3G"}`:   "nothing else",
		`{"preset":"3G","seed":-1}`:       "--seed",
		`{"port":[8443]}`:                 "runs as normal and reaches every port",
		`{"preset":"off","port":[8443]}`:  "off takes no numbers",
		`{"preset":"3G","port":[70000]}`:  "1 to 65535",
		`{"slower":4,"port":[8443]}`:      "a slower network",
	} {
		got := rig.serve(t, "device conditions", args)
		if got.flag("ok") || got.str("error") != "usage" || !strings.Contains(got.str("message"), want) || held.sets != 0 {
			t.Errorf("%s: %s (sets %d)", args, got.stdout, held.sets)
		}
	}
}

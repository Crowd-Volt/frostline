package lifecycleverbs

import (
	"encoding/json"
	"fmt"
	"maps"
	"slices"
	"strings"
	"testing"

	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// accessibilityDevice is a device's preferences, as its `defaults` and `notifyutil` see them.
type accessibilityDevice struct {
	stored map[string]map[string]string // domain, key, what defaults prints
	posted []string
	argvs  [][]string
	stuck  bool // a write is taken and changes nothing
}

func (d *accessibilityDevice) run(argv []string) (string, int) {
	d.argvs = append(d.argvs, argv)
	switch {
	case len(argv) == 3 && argv[0] == deviceDefaults && argv[1] == "read":
		if d.stored[argv[2]] == nil {
			return "", 1 // defaults says on stderr that the domain does not exist
		}
		var b strings.Builder
		b.WriteString("{\n    AutomationEnabled = 1;\n")
		for _, key := range slices.Sorted(maps.Keys(d.stored[argv[2]])) {
			name, value := key, d.stored[argv[2]][key]
			if strings.Contains(key, ".") {
				name = `"` + key + `"` // as `defaults` prints a name with a dot
			}
			if value == "" {
				value = `""`
			}
			b.WriteString("    " + name + " = " + value + ";\n")
		}
		return b.String() + "}\n", 0
	case len(argv) >= 5 && argv[0] == deviceDefaults && argv[1] == "write":
		value := argv[4]
		switch value {
		case "-bool":
			value = map[string]string{"YES": "1", "NO": "0"}[argv[5]]
		case "-string":
			value = argv[5]
		}
		if d.stored == nil {
			d.stored = map[string]map[string]string{}
		}
		domain := maps.Clone(d.stored[argv[2]])
		if domain == nil {
			domain = map[string]string{}
		}
		if !d.stuck {
			domain[argv[3]] = value
		}
		d.stored[argv[2]] = domain
		return "", 0
	case len(argv) == 3 && argv[0] == deviceNotify && argv[1] == "-p":
		d.posted = append(d.posted, argv[2])
		return "", 0
	}
	return "", 2
}

func accessibilityCall(t *testing.T, dev *accessibilityDevice, raw string) (service.Reply, map[string]any) {
	t.Helper()
	s := newTestStage(t)
	if dev == nil {
		s.runner.tree = func(ports.RunAs, *ports.TestIn) (ports.Tree, error) {
			return ports.Tree{Said: "none\n", Exit: 125}, nil
		}
		dev = &accessibilityDevice{}
	}
	s.runner.spawn = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
		out, code := dev.run(in.Argv[slices.Index(in.Argv, "--")+1:])
		spawnSaid(t, in, out, "")
		exit, err := json.Marshal(code)
		return ports.StopAnswer{"exit": exit}, err
	}
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.NativeDecoders(&cat)["device accessibility"](json.RawMessage(raw))
	if err != nil {
		t.Fatal(err)
	}
	c, out, _ := s.request(t, `{"target":"/p/x.xctest"}`, nil)
	c.Args, c.Verb, c.InputFile = args, "device accessibility", nil
	reply, err := (Accessibility{s.handle}).Handle(t.Context(), c)
	if err != nil {
		t.Fatal(err)
	}
	var res map[string]any
	if err := json.Unmarshal([]byte(out.String()), &res); err != nil {
		t.Fatalf("not JSON: %q", out.String())
	}
	return reply, res
}

func hasSettings(res map[string]any, size, contrast, motion string) bool {
	return res["text_size"] == size && res["contrast"] == contrast && res["reduce_motion"] == motion
}

func TestANewDeviceHasLargeTextAndNothingElse(t *testing.T) {
	t.Parallel()
	dev := &accessibilityDevice{}
	reply, res := accessibilityCall(t, dev, `{}`)
	if reply.Code != 0 || !hasSettings(res, "large", "off", "off") || res["next"] != nil || len(dev.posted) != 0 || len(dev.argvs) != 2 {
		t.Fatalf("reply %+v %v, device ran %q", reply, res, dev.argvs)
	}
}

// The app is told of what was written, after it was written and read back, and of nothing else.
func TestASettingIsWrittenThenTheAppIsTold(t *testing.T) {
	t.Parallel()
	dev := &accessibilityDevice{}
	reply, res := accessibilityCall(t, dev, `{"text_size":"accessibility-extra-large","contrast":"on"}`)
	if reply.Code != 0 || !hasSettings(res, "accessibility-extra-large", "on", "off") || res["next"] == nil {
		t.Fatalf("reply %+v %v", reply, res)
	}
	if dev.stored["com.apple.UIKit"]["UIPreferredContentSizeCategoryName"] != "UICTContentSizeCategoryAccessibilityXL" ||
		dev.stored["com.apple.Accessibility"]["DarkenSystemColors"] != "1" {
		t.Fatalf("stored %v", dev.stored)
	}
	want := []string{"ApplePreferredContentSizeCategoryChangedNotification", "com.apple.accessibility.cache.darken.system.colors.enabled"}
	if !slices.Equal(dev.posted, want) || dev.argvs[len(dev.argvs)-3][1] != "read" {
		t.Fatalf("posted %q, ran %q", dev.posted, dev.argvs)
	}
	if _, res = accessibilityCall(t, dev, `{"contrast":"off","reduce_motion":"on"}`); !hasSettings(res, "accessibility-extra-large", "off", "on") {
		t.Fatalf("second call: %v", res)
	}
}

// What the device had before the first change of a setting is written beside it, before the change, and stays through later changes:
// the save of the app's data puts it back (appdata.py undo_settings).
func TestTheValueFromBeforeIsKeptBesideTheSetting(t *testing.T) {
	t.Parallel()
	const size, before = "UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryS"
	dev := &accessibilityDevice{stored: map[string]map[string]string{"com.apple.UIKit": {size: before}}}
	accessibilityCall(t, dev, `{"text_size":"extra-large","reduce_motion":"on"}`)
	if got := dev.stored["com.apple.UIKit"]["FrostlineBefore."+size]; got != before {
		t.Fatalf("the size from before: %q", got)
	}
	if got, marked := dev.stored["com.apple.Accessibility"]["FrostlineBefore.ReduceMotionEnabled"]; got != "" || !marked {
		t.Fatalf("a setting the device did not have: %q, %v", got, marked)
	}
	var writes []string
	for _, argv := range dev.argvs {
		if argv[1] == "write" {
			writes = append(writes, argv[3])
		}
	}
	if want := []string{"FrostlineBefore." + size, size, "FrostlineBefore.ReduceMotionEnabled", "ReduceMotionEnabled"}; !slices.Equal(writes, want) {
		t.Fatalf("written in the order %q", writes)
	}
	accessibilityCall(t, dev, `{"text_size":"accessibility-large","reduce_motion":"off"}`)
	_, res := accessibilityCall(t, dev, `{"text_size":"large"}`)
	if dev.stored["com.apple.UIKit"]["FrostlineBefore."+size] != before || dev.stored["com.apple.Accessibility"]["FrostlineBefore.ReduceMotionEnabled"] != "" ||
		!hasSettings(res, "large", "off", "off") {
		t.Fatalf("after more changes: %v, %v", dev.stored, res)
	}
}

// A size there is not is refused before anything is written, the other setting included.
func TestNothingIsWrittenWhenOneValueIsWrong(t *testing.T) {
	t.Parallel()
	dev := &accessibilityDevice{}
	if reply, _ := accessibilityCall(t, dev, `{"text_size":"large","contrast":"maybe"}`); reply.Code != 2 || len(dev.argvs) != 0 {
		t.Fatalf("reply %+v, device ran %q", reply, dev.argvs)
	}
}

// Every size the command offers is one the device takes, under a name of its own.
func TestEveryTextSizeIsKnown(t *testing.T) {
	t.Parallel()
	sizes := accessibilitySettings()[0]
	names, stored := map[string]bool{}, map[string]bool{}
	for _, v := range sizes.values {
		names[v[0]], stored[v[1]] = true, true
		dev := &accessibilityDevice{}
		if reply, res := accessibilityCall(t, dev, `{"text_size":"`+v[0]+`"}`); reply.Code != 0 || res["text_size"] != v[0] {
			t.Errorf("%s: %v", v[0], res)
		}
	}
	if len(names) != 12 || len(stored) != 12 {
		t.Fatalf("%d names, %d sizes", len(names), len(stored))
	}
	if reply, res := accessibilityCall(t, &accessibilityDevice{}, `{"text_size":"huge"}`); reply.Code != 2 {
		t.Errorf("huge: %v", res)
	}
}

func TestAValueTheDeviceDoesNotTakeIsNoSuccess(t *testing.T) {
	t.Parallel()
	dev := &accessibilityDevice{stuck: true}
	if reply, res := accessibilityCall(t, dev, `{"reduce_motion":"on"}`); reply.Code == 0 || res["error"] != "no-effect" || len(dev.posted) != 0 {
		t.Fatalf("reply %+v %v, posted %q", reply, res, dev.posted)
	}
	odd := &accessibilityDevice{stored: map[string]map[string]string{"com.apple.UIKit": {"UIPreferredContentSizeCategoryName": "UICTContentSizeCategoryHuge"}}}
	if reply, res := accessibilityCall(t, odd, `{}`); reply.Code == 0 {
		t.Fatalf("a size there is not: %v", res)
	}
}

func TestAccessibilityNeedsADevice(t *testing.T) {
	t.Parallel()
	reply, res := accessibilityCall(t, nil, `{"contrast":"on"}`)
	if reply.Code != 3 || res["error"] != "no-session" || res["message"] != "no app is running: the settings are those of a phone that is up" ||
		!strings.Contains(fmt.Sprint(res["next"]), "frostline up") {
		t.Fatalf("reply %+v %v", reply, res)
	}
}

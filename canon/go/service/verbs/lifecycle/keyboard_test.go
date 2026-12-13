package lifecycleverbs

import (
	"encoding/json"
	"errors"
	"slices"
	"strings"
	"testing"

	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// keyboardDevice is a device's global keyboard preferences, as its `defaults` and `notifyutil` see them.
type keyboardDevice struct {
	list     []string
	plugins  []string // what pluginkit has registered: the keyboard extensions of the apps the session ran
	posted   []string
	argvs    [][]string
	set      bool
	expanded bool
}

// run answers one device tool run: what it printed and its exit.
func (d *keyboardDevice) run(argv []string) (string, int) {
	d.argvs = append(d.argvs, argv)
	switch {
	case slices.Equal(argv, []string{devicePluginkit, "-m", "-p", keyboardPoint}):
		var b strings.Builder
		for _, id := range d.plugins {
			b.WriteString("     " + id + "(1.0)\n")
		}
		return b.String(), 0
	case slices.Equal(argv, []string{deviceDefaults, "read", "-g", "AppleKeyboards"}):
		if !d.set {
			return "", 1 // defaults says the key does not exist on stderr
		}
		var b strings.Builder
		b.WriteString("(\n")
		for i, k := range d.list {
			b.WriteString("    \"" + k + "\"")
			if i < len(d.list)-1 {
				b.WriteString(",")
			}
			b.WriteString("\n")
		}
		b.WriteString(")\n")
		return b.String(), 0
	case len(argv) >= 5 && slices.Equal(argv[:5], []string{deviceDefaults, "write", "-g", "AppleKeyboards", "-array"}):
		d.list, d.set = slices.Clone(argv[5:]), true
		return "", 0
	case slices.Equal(argv, []string{deviceDefaults, "write", "-g", "AppleKeyboardsExpanded", "-bool", "YES"}):
		d.expanded = true
		return "", 0
	case len(argv) == 3 && argv[0] == deviceNotify && argv[1] == "-p":
		d.posted = append(d.posted, argv[2])
		return "", 0
	}
	return "", 2
}

func keyboardStage(t *testing.T, dev *keyboardDevice) *testStage {
	t.Helper()
	s := newTestStage(t)
	s.runner.spawn = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
		end := slices.Index(in.Argv, "--")
		out, code := dev.run(in.Argv[end+1:])
		spawnSaid(t, in, out, "")
		raw, _ := json.Marshal(code)
		return ports.StopAnswer{"exit": raw}, nil
	}
	return s
}

func keyboardCall(t *testing.T, s *testStage, raw string) (service.Reply, map[string]any) {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.NativeDecoders(&cat)["device keyboard"](json.RawMessage(raw))
	if err != nil {
		t.Fatal(err)
	}
	c, out, _ := s.request(t, `{"target":"/p/x.xctest"}`, nil)
	c.Args, c.Verb, c.InputFile = args, "device keyboard", nil
	reply, err := (Keyboard{s.handle}).Handle(t.Context(), c)
	if err != nil {
		t.Fatal(err)
	}
	var res map[string]any
	if err := json.Unmarshal([]byte(out.String()), &res); err != nil {
		t.Fatalf("not JSON: %q", out.String())
	}
	return reply, res
}

const typelabKeyboard = "dev.frostline.typelab.keyboard"

// A fresh device has no list yet: add writes the system keyboard first, then the added one, turns the list on and tells the
// running app; remove takes it out the same way and keeps the system keyboard.
func TestKeyboardAddWritesTheListAndTellsTheRunningApp(t *testing.T) {
	t.Parallel()
	dev := &keyboardDevice{plugins: []string{typelabKeyboard}}
	s := keyboardStage(t, dev)
	reply, res := keyboardCall(t, s, `{"change":"add","id":"dev.frostline.typelab.keyboard"}`)
	if reply.Code != 0 || res["ok"] != true || !dev.expanded || !slices.Equal(dev.list, []string{systemKeyboard, typelabKeyboard}) ||
		!slices.Equal(dev.posted, []string{keyboardsChanged}) {
		t.Fatalf("reply %+v %v, device %+v", reply, res, dev)
	}
	if _, res = keyboardCall(t, s, `{"change":"add","id":"dev.frostline.typelab.keyboard"}`); len(dev.list) != 2 || res["ok"] != true {
		t.Fatalf("a second add is the same list: %v %v", dev.list, res)
	}
	if _, res = keyboardCall(t, s, `{"change":"remove","id":"dev.frostline.typelab.keyboard"}`); !slices.Equal(dev.list, []string{systemKeyboard}) ||
		len(dev.posted) != 3 || res["ok"] != true {
		t.Fatalf("remove: %v %v %v", dev.list, dev.posted, res)
	}
}

func TestKeyboardListAnswersEnabledAndInstalled(t *testing.T) {
	t.Parallel()
	dev := &keyboardDevice{list: []string{systemKeyboard, "emoji"}, set: true, plugins: []string{typelabKeyboard}}
	s := keyboardStage(t, dev)
	_, res := keyboardCall(t, s, `{"change":"list"}`)
	enabled, _ := res["enabled"].([]any)
	available, _ := res["available"].([]any)
	if len(enabled) != 2 || enabled[1] != "emoji" || len(available) != 1 || available[0] != typelabKeyboard || len(dev.argvs) != 2 {
		t.Fatalf("list %v, device ran %v", res, dev.argvs)
	}
	s.runner.check = func(ports.RunAs, *ports.TestIn) (ports.StopAnswer, error) { return nil, errors.New("no device is up") }
	if reply, _ := keyboardCall(t, s, `{"change":"list"}`); reply.Code == 0 || len(dev.argvs) != 2 {
		t.Fatalf("with no device up: %+v", reply)
	}
}

// add refuses an id the device has not registered before a preference is written, and names the ones it has.
func TestKeyboardAddRefusesAnIDThatIsNotAnInstalledKeyboard(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct {
		want    string
		plugins []string
	}{
		{"Its keyboards (of the apps this session ran): dev.frostline.typelab.keyboard. For another app's keyboard", []string{typelabKeyboard}},
		{"have no keyboard extension. For another app's keyboard, in a session started with up --dev: frostline relaunch --app THAT_APP", nil},
	} {
		dev := &keyboardDevice{plugins: tc.plugins}
		s := keyboardStage(t, dev)
		reply, res := keyboardCall(t, s, `{"change":"add","id":"org.scribe.english"}`)
		if reply.Code == 0 || !strings.Contains(mustJSON(t, res), tc.want) || len(dev.argvs) != 1 {
			t.Fatalf("reply %+v %v, device ran %v", reply, res, dev.argvs)
		}
	}
	for _, raw := range []string{`{"change":"add"}`, `{"change":"list","id":"a.b"}`, `{"change":"remove","id":"a b"}`} {
		dev := &keyboardDevice{plugins: []string{typelabKeyboard}}
		if reply, _ := keyboardCall(t, keyboardStage(t, dev), raw); reply.Code == 0 || len(dev.argvs) != 0 {
			t.Fatalf("%s: reply %+v, device ran %v", raw, reply, dev.argvs)
		}
	}
}

// A list the device holds that is not a list of names is refused, not overwritten.
func TestKeyboardRefusesAListItCannotRead(t *testing.T) {
	t.Parallel()
	dev := &keyboardDevice{plugins: []string{typelabKeyboard}}
	s := keyboardStage(t, dev)
	s.runner.spawn = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
		end := slices.Index(in.Argv, "--")
		out, code := dev.run(in.Argv[end+1:])
		if in.Argv[end+1] == deviceDefaults {
			out = "{ odd = 1; }\n"
		}
		spawnSaid(t, in, out, "")
		raw, _ := json.Marshal(code)
		return ports.StopAnswer{"exit": raw}, nil
	}
	if reply, _ := keyboardCall(t, s, `{"change":"add","id":"dev.frostline.typelab.keyboard"}`); reply.Code == 0 || len(dev.argvs) != 2 {
		t.Fatalf("reply %+v, device ran %d", reply, len(dev.argvs))
	}
}

func TestKeyboardRemoveRefusesAnIDThatIsNotEnabled(t *testing.T) {
	t.Parallel()
	dev := &keyboardDevice{list: []string{systemKeyboard}, set: true, plugins: []string{typelabKeyboard}}
	if reply, _ := keyboardCall(t, keyboardStage(t, dev), `{"change":"remove","id":"dev.frostline.typelab.keyboard"}`); reply.Code == 0 || len(dev.argvs) != 2 {
		t.Fatalf("reply %+v, device ran %v", reply, dev.argvs)
	}
}

// With no device to run the tools on, the keyboard call is the device tool's failure, as when the first tool found none.
func TestKeyboardWithNoDeviceIsTheFirstToolsFailure(t *testing.T) {
	t.Parallel()
	dev := &keyboardDevice{plugins: []string{typelabKeyboard}}
	s := keyboardStage(t, dev)
	s.runner.tree = func(ports.RunAs, *ports.TestIn) (ports.Tree, error) {
		return ports.Tree{Said: "none\n", Exit: 125}, nil
	}
	reply, res := keyboardCall(t, s, `{"change":"list"}`)
	if reply.Code == 0 || res["error"] != "device-failed" || res["message"] != "the device's pluginkit exited 125" || len(s.runner.words) != 1 {
		t.Fatalf("reply %+v %v, asked %v", reply, res, s.runner.words)
	}
}

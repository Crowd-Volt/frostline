package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"os"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

func TestWhatAnUpAsksOfSleeping(t *testing.T) {
	three, no, wild := int64(3), int64(0), int64(7200)
	for name, c := range map[string]struct {
		word    *int64
		env     string
		want    int64
		refused bool
	}{
		"nothing":            {nil, "", -1, false},
		"the word":           {&three, "", 3, false},
		"the machine's":      {nil, "5", 5, false},
		"the word wins":      {&no, "5", 0, false},
		"too long":           {&wild, "", 0, true},
		"no number":          {nil, "soon", 0, true},
		"a negative setting": {nil, "-4", 0, true},
	} {
		args := &schema.UpArgs{SleepIdle: c.word}
		f := askedSleep(args, map[string]string{sleepIdleEnv: c.env})
		if (f != nil) != c.refused {
			t.Errorf("%s: %+v", name, f)
		}
		if f != nil {
			if f.Class != service.ClassUsage {
				t.Errorf("%s: %+v", name, f)
			}
			continue
		}
		if got := args.SleepIdle; c.want < 0 && got != nil || c.want >= 0 && (got == nil || *got != c.want) {
			t.Errorf("%s: %v, want %d", name, got, c.want)
		}
	}
	words, ok := upWords(&schema.UpArgs{SleepIdle: &three}, "", 0)
	if !ok || words["sleep_idle"] != 3.0 {
		t.Errorf("a relaunch that starts the device again forgets the setting: %v", words)
	}
}

// The help of the option and the features page name the time that a start keeps a device awake: it is the one that the core keeps.
func TestTheHelpNamesTheTimeBeforeTheFirstSleep(t *testing.T) {
	seconds := strconv.Itoa(int(ports.FirstSleep.Seconds())) + " seconds"
	for _, file := range []string{"../../../../../docs/features.md", "../../../../../docs/reference/cli.md", "../../../../stack/tools/frostline_commands/launch_specs.py"} {
		text, err := os.ReadFile(file) //nolint:gosec // a file of this tree
		if err != nil {
			t.Fatal(err)
		}
		if words := strings.Join(strings.Fields(string(text)), " "); !strings.Contains(words, "awake for "+seconds) && !strings.Contains(words, "the first "+seconds+" after its start") {
			t.Errorf("%s does not say %s", file, seconds)
		}
	}
}

type sleepRecords struct {
	DownSessions
	expect map[string]json.RawMessage
	key    string
	doc    string
	other  bool
}

func (r *sleepRecords) Merge(_ context.Context, key string, doc []byte, _ []string, expect map[string]json.RawMessage) (bool, error) {
	r.key, r.doc, r.expect = key, string(doc), expect
	return !r.other, nil
}

// The up's answer says it, its own session's record keeps it and the core's sleeper hears it; an up that says nothing changes nothing.
func TestAnUpLeavesTheSettingOnItsSession(t *testing.T) {
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	decode := service.SchemaDecoder(&cat, "up")
	const three = `{"target":"Demo","sleep_idle":3}`
	for name, c := range map[string]struct {
		device, answered, key, told string
		up                          string
		other                       bool
	}{
		"a named device":             {"d1", "d1", "d1", "d1", three, false},
		"auto takes the answer's":    {"auto", "auto-7", "auto-7", "auto-7", three, false},
		"the solo device":            {"", "", soloKey, "", three, false},
		"another session by then":    {"d1", "d1", "d1", "nobody", three, true},
		"an up that says nothing":    {"d1", "d1", "", "nobody", `{"target":"Demo"}`, false},
		"the solo device, by a name": {"", "solo", soloKey, "", three, false},
	} {
		args, err := decode(json.RawMessage(c.up))
		if err != nil {
			t.Fatal(err)
		}
		records, told := &sleepRecords{other: c.other}, "nobody"
		h := &Up{Sessions: records, Sleep: func(device string, idle time.Duration) {
			if told = device; idle != 3*time.Second {
				t.Errorf("%s: %v", name, idle)
			}
		}}
		res := map[string]any{"ok": true, "session": "I-a"}
		if c.answered != "" {
			res["device"] = c.answered
		}
		h.keepSleep(t.Context(), &service.Request{Device: wire.DeviceID(c.device), Args: args}, res)
		if records.key != c.key || told != c.told {
			t.Errorf("%s: record %q, told %q", name, records.key, told)
		}
		if c.key != "" && (records.doc != `{"sleep_idle_s":3}` || string(records.expect["id"]) != `"I-a"`) {
			t.Errorf("%s: %s for %s", name, records.doc, records.expect["id"])
		}
		if said := sleepLine(res); (c.told != "nobody") != strings.Contains(said, "after 3") || c.other && !strings.Contains(said, "does not sleep") {
			t.Errorf("%s: %q", name, said)
		}
	}
}

type sleepingDevice struct {
	ports.DeviceSleeper
	asleep bool
}

func (s sleepingDevice) State(_ context.Context, d model.DeviceID) (ports.SleepState, bool, error) {
	return ports.SleepState{Idle: 3 * time.Second, Since: time.Unix(1000, 0), Asleep: s.asleep && d == "d1"}, d == "d1", nil
}

func (s sleepingDevice) PutToSleep(_ context.Context, d model.DeviceID) (bool, error) {
	return s.asleep && d == "d1", nil
}

// sleepingReads is Reads.Sleeping as Family makes it.
func sleepingReads(s ports.DeviceSleeper) func(context.Context, string) (ports.SleepState, bool, error) {
	return func(ctx context.Context, device string) (ports.SleepState, bool, error) {
		return s.State(ctx, model.DeviceID(device))
	}
}

// unreadSleeper is a host that cannot read a device's record for the sleep.
type unreadSleeper struct{ ports.DeviceSleeper }

func (unreadSleeper) State(context.Context, model.DeviceID) (ports.SleepState, bool, error) {
	return ports.SleepState{}, false, errors.New("the record is damaged")
}

// A device that the core cannot put to sleep because it cannot read the record is told: by the up that asked, and by status.
func TestARecordThatCannotBeReadIsSaidAndNoSleepPromised(t *testing.T) {
	reads := Reads{Sleeping: sleepingReads(unreadSleeper{})}
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.SchemaDecoder(&cat, "up")(json.RawMessage(`{"target":"Demo","sleep_idle":3}`))
	if err != nil {
		t.Fatal(err)
	}
	h := &Up{Sessions: &sleepRecords{}, Sleep: func(string, time.Duration) {}, Reads: reads}
	res := map[string]any{"ok": true, "session": "I-a", "device": "d1"}
	h.keepSleep(t.Context(), &service.Request{Device: "d1", Args: args}, res)
	if said := sleepLine(res); res["sleep_idle_s"] != nil || !strings.Contains(said, "stays awake: the record is damaged") {
		t.Errorf("the up answers %v, %q", res, said)
	}
	raw := (&Status{Reads: reads}).withPaused(t.Context(), []byte(`{"ok":true}`), "d1")
	if lines := strings.Join(status.HumanLines(status.UnicodeMarks, raw), "\n"); !strings.Contains(string(raw), `"sleep_idle_unread"`) || !strings.Contains(lines, "stays awake: the record is damaged") {
		t.Errorf("status answers %s, and a person reads\n%s", raw, lines)
	}
}

// A device that sleeps is not a paused one: status says asleep, names no resume, and the pause gate lets the call through that wakes it.
func TestAsleepIsSaidAndIsNotPaused(t *testing.T) {
	p := &fakePauser{paused: map[model.DeviceID]bool{"d1": true, "d2": true}}
	d := &Deps{Pause: p, sleeps: sleepingDevice{asleep: true}}
	for device, want := range map[string]bool{"d1": false, "d2": true} {
		if got, err := d.pausedByCaller(t.Context(), device); err != nil || got != want {
			t.Errorf("%s paused by its caller: %v %v", device, got, err)
		}
	}
	h := &Status{Reads: Reads{Paused: func(ctx context.Context, device string) bool { got, _ := d.pausedByCaller(ctx, device); return got },
		Sleeping: sleepingReads(d.sleeps)}}
	var answer map[string]any
	if err := json.Unmarshal(h.withPaused(t.Context(), []byte(`{"ok":true}`), "d1"), &answer); err != nil {
		t.Fatal(err)
	}
	asleep, _ := answer["asleep"].(map[string]any)
	if asleep["since"] != 1000.0 || answer["sleep_idle_s"] != 3.0 || answer["paused"] != nil || asleep["next"] != nil {
		t.Fatalf("%v", answer)
	}
	raw, _ := json.Marshal(answer) //nolint:errchkjson // it was JSON
	if lines := strings.Join(status.HumanLines(status.UnicodeMarks, raw), "\n"); !strings.Contains(lines, "  Asleep  no call for 3") || strings.Contains(lines, "Paused") {
		t.Fatalf("a person reads:\n%s", lines)
	}
	if err := json.Unmarshal(h.withPaused(t.Context(), []byte(`{"ok":true}`), "d2"), &answer); err != nil || answer["paused"] == nil {
		t.Fatalf("a paused device: %v %v", answer, err)
	}
	rows := deviceLines(map[string]any{"devices": []map[string]any{{"device": "d1", "state": "ready", "asleep": asleep}}})
	if !strings.Contains(strings.Join(rows, "\n"), "ready (asleep)") {
		t.Fatalf("%v", rows)
	}
}

// `device pause` on a sleeping device takes it over: it is paused from then on, and the answer does not call it paused before.
func TestDevicePauseOnASleepingDevice(t *testing.T) {
	kept := ""
	h := &Pause{Pauser: &fakePauser{paused: map[model.DeviceID]bool{"d1": true}}, Keep: func(ctx context.Context, device string, pause func(context.Context) (bool, error)) (bool, error) {
		kept = device
		_, err := pause(ctx)
		return false, err
	}}
	var buf bytes.Buffer
	if _, err := h.handle(t.Context(), &service.Request{Stdout: &buf, Output: wire.OutputJSON, Device: "d1"}, true); err != nil {
		t.Fatal(err)
	}
	if kept != "d1" || !strings.Contains(buf.String(), `"already":false`) && !strings.Contains(buf.String(), `"already": false`) {
		t.Fatalf("kept %q, answer %s", kept, buf.String())
	}
}

type sleepingPauser struct {
	*fakePauser
	host *startedSleeper
}

func (p sleepingPauser) Sleeper(func(context.Context) (map[string]json.RawMessage, error)) ports.DeviceSleeper {
	return p.host
}

type startedSleeper struct {
	ports.DeviceSleeper
	asked bool
}

func (s *startedSleeper) Sleepers(context.Context) ([]model.DeviceID, error) {
	s.asked = true
	return nil, nil
}

// The family gives the server its sleeper with the pause gate, before the core serves, and takes over what an earlier core left. A
// host that cannot let a device sleep gives none.
func TestTheFamilyGivesTheServerItsSleeper(t *testing.T) {
	host := &startedSleeper{}
	pauser := &fakePauser{paused: map[model.DeviceID]bool{}}
	for _, p := range []ports.DevicePauser{sleepingPauser{pauser, host}, pauser} {
		gate, started := &service.PauseGate{}, false
		family := (&Deps{Reads: &Reads{atStart: func(context.Context, func(context.Context)) { started = !host.asked }}, Store: &fakeStore{}, Down: &Down{}, Lent: &service.Lent{}, Host: &RuntimeReads{}, Record: &Record{},
			Pause: p, PauseGate: gate}).Family()
		if _, sleeps := p.(ports.SleepingPauser); (gate.Sleep != nil) != sleeps {
			t.Fatalf("%T: the server's sleeper is %v", p, gate.Sleep)
		}
		if gate.Sleep != nil {
			family.Start(t.Context())
			if !started {
				t.Error("what else the family begins with the core did not come first")
			}
		}
	}
	if !host.asked {
		t.Fatal("the devices an earlier core let sleep are not asked for")
	}
}

// wokenBetween is a device whose sleep ends between the two reads of the pause gate, or whose record cannot be read.
type wokenBetween struct {
	ports.DeviceSleeper
	pauser *fakePauser
	err    error
}

func (w wokenBetween) PutToSleep(_ context.Context, d model.DeviceID) (bool, error) {
	if w.err == nil {
		w.pauser.paused[d] = false
	}
	return false, w.err
}

// A call is refused as paused only for a pause: not when the device woke while the gate looked, and not when nobody can tell who froze
// it, which the wake then answers.
func TestADeviceThatWakesWhileTheGateLooksIsNotPaused(t *testing.T) {
	p := &fakePauser{paused: map[model.DeviceID]bool{"d1": true}}
	d := &Deps{Pause: p, sleeps: wokenBetween{pauser: p}}
	if got, err := d.pausedByCaller(t.Context(), "d1"); got || err != nil {
		t.Errorf("a device that runs is called paused: %v, %v", got, err)
	}
	p.paused["d1"] = true
	d.sleeps = wokenBetween{pauser: p, err: errors.New("database is locked")}
	if got, err := d.pausedByCaller(t.Context(), "d1"); got || err == nil {
		t.Errorf("nobody can tell who froze it, and the gate says paused %v, %v", got, err)
	}
}

// A display that stood before its device fell asleep is said while it sleeps: status does not wake the device, so nobody would hear of it.
// The sleep itself is no such thing.
func TestADisplayThatStoodBeforeTheSleepIsSaid(t *testing.T) {
	for held, want := range map[bool]string{true: "stalled", false: "ready"} {
		h := &Status{Reads: Reads{Sleeping: sleepingReads(sleepingDevice{asleep: true}), DisplayHeld: func(context.Context, string) bool { return held }}}
		var answer map[string]any
		if err := json.Unmarshal(h.withHeldDisplay(t.Context(), h.withPaused(t.Context(), []byte(`{"ok":true,"state":"ready"}`), "d1"), "d1"), &answer); err != nil {
			t.Fatal(err)
		}
		if answer["state"] != want || answer["asleep"] == nil {
			t.Errorf("held %v: %v", held, answer)
		}
	}
}

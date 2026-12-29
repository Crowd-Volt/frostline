package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"slices"
	"strings"
	"sync"
	"testing"
	"testing/synctest"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/load"
	"frostline/domain/model"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
)

// napBox is one host with one device, d1, for a whole family: its session record, which an up writes and the sleeper reads, and whether
// it stands still and who did it. A family that is not wired leaves it as it was.
type napBox struct {
	ports.DeviceSleeper
	emptySessions
	gate     *service.PauseGate // the family's, which the server asks before every call
	midPause func()             // runs once the pause has looked, before it answers
	record   string
	did      []string
	units    []load.Unit
	mu       sync.Mutex
	frozen   bool
	marked   bool // the core froze it
	unread   bool // its record cannot be read for the sleep
	person   bool // a person asks: the answer is text
}

func (b *napBox) Merge(_ context.Context, key string, doc []byte, _ []string, _ map[string]json.RawMessage) (bool, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.record = key + " " + string(doc)
	return true, nil
}

func (b *napBox) Sleeper(func(context.Context) (map[string]json.RawMessage, error)) ports.DeviceSleeper {
	return b
}

func (b *napBox) Pause(context.Context, model.DeviceID) (bool, error) {
	b.mu.Lock()
	already := b.frozen
	b.frozen = true
	b.mu.Unlock()
	if b.midPause != nil {
		b.midPause()
	}
	return already, nil
}

func (b *napBox) Resume(context.Context, model.DeviceID) (bool, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	already := !b.frozen
	b.frozen = false
	return already, nil
}

func (b *napBox) Paused(context.Context, model.DeviceID) (bool, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.frozen, nil
}

func (b *napBox) Sleepers(context.Context) ([]model.DeviceID, error) { return nil, nil }

func (b *napBox) State(_ context.Context, d model.DeviceID) (ports.SleepState, bool, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.unread {
		return ports.SleepState{}, false, errors.New("the record is damaged")
	}
	if d != "d1" || !strings.HasPrefix(b.record, `d1 {"sleep_idle_s":3`) {
		return ports.SleepState{}, false, nil
	}
	return ports.SleepState{Idle: 3 * time.Second, Asleep: b.frozen && b.marked}, true, nil
}

func (b *napBox) PutToSleep(context.Context, model.DeviceID) (bool, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.marked, nil
}

func (b *napBox) KeptAwake(context.Context, model.DeviceID) string { return "" }

func (b *napBox) Sleep(context.Context, model.DeviceID) error {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.frozen, b.marked, b.did = true, true, append(b.did, "sleep")
	return nil
}

func (b *napBox) Wake(context.Context, model.DeviceID) (bool, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if !b.marked {
		return false, nil
	}
	b.frozen, b.marked, b.did = false, false, append(b.did, "wake")
	return true, nil
}

func (b *napBox) Keep(context.Context, model.DeviceID) error {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.marked = false
	return nil
}

func (b *napBox) now() (frozen, marked bool, did []string) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.frozen, b.marked, slices.Clone(b.did)
}

// napFamily is the lifecycle family over b as the core makes it, one call of each verb with its reply, and the server's sleeper.
func napFamily(t *testing.T, b *napBox) (call func(verb, args string, env map[string]string) (service.Reply, map[string]any), sleeper *service.Sleeper) {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	up := ports.Report{"ok": json.RawMessage(`true`), "state": json.RawMessage(`"ready"`), "session": json.RawMessage(`"s1"`), "device": json.RawMessage(`"d1"`)}
	reads := psReads(t, map[string]string{"d1": `{"id":"s1","device":"d1","state":"ready","sleep_idle_s":3,"unit":"` + loadUnitD1 +
		`","prefix":"/s/dn-aaaaaa/p","t_up":1000,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5}`})
	reads.StatusHost, reads.HostCPUs = fakeHost{}, func() []int { return []int{0} }
	reads.BgFrozen = func() *lifecycle.BgPause { return nil }
	reads.Load = func(_ context.Context, units []load.Unit) (load.Sample, error) {
		b.units = units
		return load.Sample{}, nil
	}
	gate := &service.PauseGate{}
	b.gate = gate
	family := (&Deps{Reads: &reads, Store: &fakeStore{}, Down: &Down{Sessions: b}, Lent: &service.Lent{}, Host: &RuntimeReads{}, Record: &Record{},
		Runtime: &launcherStub{Runtime: &fake.Runtime{}, started: ports.Launch{Done: up}}, Pause: b, PauseGate: gate}).Family()
	return func(verb, args string, env map[string]string) (service.Reply, map[string]any) {
		at := slices.IndexFunc(family.Verbs, func(n service.Native) bool { return n.Name == verb })
		if at < 0 {
			t.Fatalf("the family has no %s", verb)
		}
		decoded, err := service.SchemaDecoder(&cat, verb)(json.RawMessage(args))
		if err != nil {
			t.Fatal(err)
		}
		var out bytes.Buffer
		mode := wire.OutputJSON
		if b.person {
			mode = wire.OutputHuman
		}
		reply, err := family.Verbs[at].Handle(t.Context(), &service.Request{Output: mode, Stdout: &out, Stderr: &strings.Builder{}, Args: decoded, Device: "d1", Env: env})
		if err != nil {
			t.Fatalf("%s: %v", verb, err)
		}
		var answer map[string]any
		if b.person {
			return reply, map[string]any{"text": out.String()}
		}
		if err := json.Unmarshal(out.Bytes(), &answer); err != nil {
			t.Fatalf("%s answered %q", verb, out.String())
		}
		return reply, answer
	}, gate.Sleep
}

// The whole way of the option: an `up` through the family's own verb, with the word or the machine's setting, leaves a device that falls
// asleep after its idle time; one that says nothing, or 0, does not, and one that says nonsense starts nothing.
func TestAnUpThroughTheFamilyLeavesADeviceThatSleeps(t *testing.T) {
	for name, c := range map[string]struct {
		said      any
		args, env string
		sleeps    bool
		exit      int
	}{
		"the word":              {3.0, `{"target":"Demo","sleep_idle":3}`, "", true, 0},
		"the machine's setting": {3.0, `{"target":"Demo"}`, "3", true, 0},
		"nothing":               {nil, `{"target":"Demo"}`, "", false, 0},
		"0 wins":                {0.0, `{"target":"Demo","sleep_idle":0}`, "3", false, 0},
		"nonsense":              {nil, `{"target":"Demo"}`, "soon", false, 2},
	} {
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				b := &napBox{}
				call, sleeper := napFamily(t, b)
				reply, answer := call("up", c.args, map[string]string{sleepIdleEnv: c.env})
				if reply.Code != c.exit || answer["sleep_idle_s"] != c.said {
					t.Fatalf("exit %d, %v", reply.Code, answer)
				}
				time.Sleep(4 * time.Second)
				synctest.Wait()
				if frozen, marked, _ := b.now(); frozen != c.sleeps || marked != c.sleeps {
					t.Fatalf("4 s without a call: stands still %v, by the core %v; its record: %s", frozen, marked, b.record)
				}
				sleeper.Close()
			})
		})
	}
}

// A person who asks for it reads that their device sleeps, after how long, and that a start comes first.
func TestAnUpTellsAPersonOfTheSleep(t *testing.T) {
	b := &napBox{person: true}
	call, sleeper := napFamily(t, b)
	t.Cleanup(sleeper.Close)
	if _, answer := call("up", `{"target":"Demo","sleep_idle":3}`, nil); !strings.Contains(str(answer, "text"), "without a call, 45 s after its start") {
		t.Errorf("a person reads %v", answer["text"])
	}
}

// napping is a family whose device was asked to sleep and sleeps.
func napping(t *testing.T) (b *napBox, call func(verb, args string, env map[string]string) (service.Reply, map[string]any), sleeper *service.Sleeper) {
	t.Helper()
	b = &napBox{record: `d1 {"sleep_idle_s":3}`, frozen: true, marked: true}
	call, sleeper = napFamily(t, b)
	t.Cleanup(sleeper.Close)
	return b, call, sleeper
}

// `device pause` through the family on a device that sleeps: whatever other call comes in the middle of it, a device that is said to be
// paused stands still, and the calls after it do not wake it.
func TestAPausedSleeperStaysPausedWhoeverCalls(t *testing.T) {
	for _, order := range []string{"nobody else calls", "a call comes in the middle", "a call woke it before"} {
		t.Run(order, func(t *testing.T) {
			b, call, sleeper := napping(t)
			var other sync.WaitGroup
			enter := func() {
				leave, err := sleeper.Enter(t.Context(), "d1")
				if err != nil {
					t.Error(err)
				}
				leave()
			}
			switch order {
			case "a call comes in the middle":
				b.midPause = func() {
					came := make(chan struct{})
					other.Go(func() { enter(); close(came) })
					select {
					case <-came: // it went through between the pause and its answer
					case <-time.After(300 * time.Millisecond): // it waits for the pause to be over
					}
				}
			case "a call woke it before":
				enter()
			}
			_, answer := call("device pause", `{}`, nil)
			other.Wait()
			if answer["paused"] != true || answer["already"] != false {
				t.Errorf("answered %v", answer)
			}
			enter()
			if frozen, marked, did := b.now(); !frozen || marked {
				t.Errorf("said to be paused: stands still %v, still the core's %v; %v", frozen, marked, did)
			}
			if _, again := call("device pause", `{}`, nil); again["already"] != true {
				t.Errorf("a second pause: %v", again)
			}
		})
	}
}

// The gate in front of every call tells a sleep from a pause: a call on a device that sleeps goes through to be the one that wakes it,
// and one on a device that a person paused is refused, in its sleep too.
func TestTheGateLetsACallThroughToASleepingDevice(t *testing.T) {
	b, call, _ := napping(t)
	look := &service.Verb{Name: "look"}
	if refused := b.gate.Refusal(t.Context(), look, "d1"); refused != nil {
		t.Fatalf("a call on a device that sleeps: %v", refused)
	}
	call("device pause", `{}`, nil)
	if refused := b.gate.Refusal(t.Context(), look, "d1"); refused == nil {
		t.Fatal("a call on a device that a person paused went through")
	}
}

// Admission hears from the family which devices really slept: one asleep and one just woken did, one that has stayed awake did not.
func TestAdmissionHearsWhichDevicesSlept(t *testing.T) {
	b, call, sleeper := napping(t)
	slept := func(when string, want bool) {
		t.Helper()
		call("_admit", `{"for_device":"new"}`, nil)
		if len(b.units) != 1 || !b.units[0].Sleeps || b.units[0].Slept != want {
			t.Errorf("%s: %+v", when, b.units)
		}
	}
	slept("asleep", true)
	leave, err := sleeper.Enter(t.Context(), "d1")
	if err != nil {
		t.Fatal(err)
	}
	defer leave()
	slept("just woken", true)

	awake := &napBox{record: `d1 {"sleep_idle_s":3}`}
	call, _ = napFamily(t, awake)
	b = awake
	slept("awake all the time", false)
}

// A device that sleeps says so in its `device list` row, and not that it is paused.
func TestTheDeviceListSaysWhoSleeps(t *testing.T) {
	_, call, _ := napping(t)
	_, answer := call("device list", `{}`, nil)
	rows, _ := answer["devices"].([]any)
	if len(rows) != 1 {
		t.Fatalf("%v", answer)
	}
	row, _ := rows[0].(map[string]any)
	if asleep, _ := row["asleep"].(map[string]any); asleep["why"] == nil || row["paused"] != nil || row["sleep_idle_s"] != 3.0 {
		t.Fatalf("%v", row)
	}
}

// A device whose record cannot be read for the sleep says so in its row, to a program and to a person: it stays awake though it was asked
// to sleep.
func TestTheDeviceListSaysWhoseSettingCannotBeRead(t *testing.T) {
	b := &napBox{unread: true}
	call, sleeper := napFamily(t, b)
	t.Cleanup(sleeper.Close)
	_, answer := call("device list", `{}`, nil)
	rows, _ := answer["devices"].([]any)
	if len(rows) != 1 {
		t.Fatalf("%v", answer)
	}
	row, _ := rows[0].(map[string]any)
	if why, _ := row[sleepUnreadField].(string); !strings.Contains(why, "stays awake: the record is damaged") || row["asleep"] != nil {
		t.Errorf("%v", row)
	}
	if lines := strings.Join(deviceLines(map[string]any{"devices": []map[string]any{row}}), "\n"); !strings.Contains(lines, "stays awake") {
		t.Errorf("a person reads\n%s", lines)
	}
}

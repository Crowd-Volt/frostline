package lifecycleverbs

import (
	"context"
	"encoding/json"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
)

// specLauncher is recLauncher keeping each launch's spec.
type specLauncher struct {
	recLauncher
	specs []ports.BootSpec
}

func (l *specLauncher) Boot(ctx context.Context, t ports.RunAs, s *ports.BootSpec) (ports.Launch, error) {
	l.specs = append(l.specs, *s)
	return l.recLauncher.Boot(ctx, t, s)
}

// queueUpArgs is `up Demo --queue S`.
func queueUpArgs(t *testing.T, s int) service.Args {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	raw, _ := json.Marshal(map[string]any{"target": "Demo", "queue": s})
	args, err := service.NativeDecoders(&cat)["up"](raw)
	if err != nil {
		t.Fatal(err)
	}
	return args
}

// `up --queue` (ARBITER.md "The queue"): a refusal the line can wait out lets the launch go on (its supervise waits its turn);
// one it cannot (not a member) still answers at once; without --queue every refusal answers at once, and a queueable one names
// --queue as a way on with how many already wait.
func TestUpQueueWaitsOutOnlyARefusalTheLineCanWaitOut(t *testing.T) {
	t.Parallel()
	full := &ports.SlotRefusal{Scope: "box", Message: "this box already runs 4 devices, its limit", Held: 1, Slots: 6, BoxHeld: 4,
		BoxSlots: 4, Devices: []string{"d1"}, Queued: 3, Queueable: true}
	stranger := &ports.SlotRefusal{Scope: "not-member", Message: "carol is not on this box's team"}
	for name, tc := range map[string]struct {
		refusal  *ports.SlotRefusal
		next     string
		hint     string
		launched int
		queue    bool
	}{
		"queued, the box full":     {full, "", "", 1, true},
		"queued, not a member":     {stranger, "", "ask an administrator", 0, true},
		"not queued, the box full": {full, "frostline up Demo --queue", "waits in line for a slot, your turn among the members (3 already waiting)", 0, false},
		"not queued, not a member": {stranger, "", "ask an administrator", 0, false},
	} {
		boot := &specLauncher{recLauncher: recLauncher{Runtime: &fake.Runtime{}}}
		h := &Up{Runtime: boot, Sessions: emptySessions{}, Slots: &gateStub{refusal: tc.refusal}}
		h.Judge = func() service.Judge { return service.Judge{} }
		args := upArgs(t)
		if tc.queue {
			args = queueUpArgs(t, 600)
		}
		var out strings.Builder
		c := &service.Request{Output: wire.OutputJSON, Stdout: &out, Stderr: &strings.Builder{}, Args: args}
		if _, err := h.Handle(t.Context(), c); err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		if len(boot.launch) != tc.launched {
			t.Fatalf("%s: boot ran %d times, want %d: %s", name, len(boot.launch), tc.launched, out.String())
		}
		if tc.launched == 1 {
			if got := boot.specs[0].Queue; got == nil || *got != 600 {
				t.Errorf("%s: the launch's wait in line is %v, want 600", name, got)
			}
			continue
		}
		var obj map[string]any
		_ = json.Unmarshal([]byte(out.String()), &obj)
		if said := saidNext(obj); said.Next != tc.next || !strings.Contains(said.Hint, tc.hint) || tc.refusal.Scope == "not-member" && strings.Contains(said.Hint, "--queue") {
			t.Errorf("%s: %+v, want %q, %q", name, said, tc.next, tc.hint)
		}
	}
}

// The way into the line is the caller's own call with --queue, whatever it gave; a call with arguments for the app is not repeated.
func TestTheStepIntoTheLineIsTheCallersOwnUp(t *testing.T) {
	t.Parallel()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	for given, want := range map[string]string{
		`{"target":"My App","queue":0,"scale":1}`: "frostline --device d1 up --scale=1 'My App' --queue",
		`{"app":"/x/a b.app","minutes":5}`:        "frostline --device d1 up --minutes=5 '--app=/x/a b.app' --queue",
		`{"target":"Demo","app_arg":["-token"]}`:  "",
	} {
		args, err := service.NativeDecoders(&cat)["up"](json.RawMessage(given))
		if err != nil {
			t.Fatal(err)
		}
		up, _ := typedArgs[schema.UpArgs](args)
		if got := upInLine(&service.Request{Args: args}, up).Said("d1").Next; got != want {
			t.Errorf("%s: %s, want %s", given, got, want)
		}
	}
}

// The reply says where the launch is in line: counts only, the ordinal of its place, its own cap when that is what holds it,
// nothing once granted; off a terminal a new place is said at once.
func TestTheProgressSaysThePlaceInLine(t *testing.T) {
	t.Parallel()
	q := func(m map[string]any) map[string]any { return map[string]any{"queue": m} }
	for want, doc := range map[string]map[string]any{
		"Waiting for a device slot: 1st in line (4 of 4 in use)":  q(map[string]any{"position": 1.0, "box_held": 4.0, "box_slots": 4.0}),
		"Waiting for a device slot: 2nd in line (4 of 4 in use)":  q(map[string]any{"position": 2.0, "box_held": 4.0, "box_slots": 4.0}),
		"Waiting for a device slot: 13th in line (9 of 9 in use)": q(map[string]any{"position": 13.0, "box_held": 9.0, "box_slots": 9.0}),
		"Waiting for a device slot: 23rd in line (9 of 9 in use)": q(map[string]any{"position": 23.0, "box_held": 9.0, "box_slots": 9.0}),
		"Waiting for a device slot: your own limit is reached (2 of 2); in line once one of your devices ends": q(map[string]any{
			"held": 2.0, "slots": 2.0, "box_held": 3.0, "box_slots": 9.0}),
		"": q(map[string]any{"position": 1.0, "granted": true}),
	} {
		if got := queuePlace(doc); got != want {
			t.Errorf("queuePlace(%v) = %q, want %q", doc, got, want)
		}
	}
	if queuePlace(map[string]any{"state": "launching"}) != "" {
		t.Error("a launch that never waited has a place")
	}
	t0 := time.Unix(1_800_000_000, 0)
	var plain strings.Builder
	p := newLaunchProgress(&plain, false, "Demo", t0)
	p.look(t0.Add(time.Second), "launching", "Waiting for a device slot: 2nd in line (4 of 4 in use)")
	p.look(t0.Add(2*time.Second), "launching", "Waiting for a device slot: 2nd in line (4 of 4 in use)")
	p.look(t0.Add(3*time.Second), "launching", "Waiting for a device slot: 1st in line (4 of 4 in use)")
	p.look(t0.Add(4*time.Second), "launching", "")
	want := "frostline up: waiting for a device slot: 2nd in line (4 of 4 in use), 1 s so far\n" +
		"frostline up: waiting for a device slot: 1st in line (4 of 4 in use), 3 s so far\n" +
		"frostline up: starting iOS, 4 s so far\n"
	if plain.String() != want {
		t.Fatalf("not a terminal: %q\nwant %q", plain.String(), want)
	}
}

type recordSessions struct {
	emptySessions
	doc map[string]any
}

func (r recordSessions) Get(context.Context, string) ([]byte, bool, error) {
	b, err := json.Marshal(r.doc)
	return b, true, err
}

type askStopper struct {
	ports.Stopper
	asked []ports.StopSpec
	to    []ports.RunAs
}

func (a *askStopper) Ask(_ context.Context, to ports.RunAs, w ports.StopSpec, _ string) (ports.StopAsk, error) {
	a.asked = append(a.asked, w)
	a.to = append(a.to, to)
	return ports.StopAsk{}, nil
}

// goneLauncher is a launch whose caller goes away as soon as it starts.
type goneLauncher struct {
	gone context.CancelFunc
	recLauncher
}

func (l *goneLauncher) Boot(ctx context.Context, t ports.RunAs, s *ports.BootSpec) (ports.Launch, error) {
	l.gone()
	return l.recLauncher.Boot(ctx, t, s)
}

// O1: an `up --device auto --queue` whose caller went away in line stops its launch on the device the launch
// took, not on "auto", which names no device's record.
func TestACallerGoneInLineStopsTheDeviceAutoTook(t *testing.T) {
	t.Parallel()
	ctx, gone := context.WithCancel(t.Context())
	defer gone()
	waiting := map[string]any{"position": 1.0, "box_held": 4.0, "box_slots": 4.0}
	boot := &goneLauncher{recLauncher: recLauncher{Runtime: &fake.Runtime{}, device: "d3"}, gone: gone}
	stop := &askStopper{}
	h := &Up{Runtime: boot, Sessions: recordSessions{doc: map[string]any{"id": "s1", "queue": waiting}}, Slots: &gateStub{}, Stopper: stop}
	h.Judge = func() service.Judge { return service.Judge{} }
	var out strings.Builder
	c := &service.Request{Device: "auto", Output: wire.OutputJSON, Stdout: &out, Stderr: &strings.Builder{}, Args: queueUpArgs(t, 600)}
	_, _ = h.Handle(ctx, c) //nolint:errcheck // the caller is gone: only the stop it left behind is checked
	if len(boot.launch) != 1 || len(stop.to) != 1 {
		t.Fatalf("launched %d, stops asked %d, want 1 and 1: %s", len(boot.launch), len(stop.to), out.String())
	}
	if stop.to[0].Device != "d3" || stop.asked[0].Session != "s1" {
		t.Errorf("the stop went to device %q, session %q; want d3, s1", stop.to[0].Device, stop.asked[0].Session)
	}
}

// The connection is the ticket: an `up --queue` whose caller went away before its launch was granted stops that launch, while it
// waited in line or before it got there, so no slot is granted to nobody; a launch already granted or ready, or another
// session's record, is left alone.
func TestACallerGoneWhileInLineStopsItsLaunchOnly(t *testing.T) {
	t.Parallel()
	waiting := map[string]any{"position": 1.0, "box_held": 4.0, "box_slots": 4.0}
	for name, tc := range map[string]struct {
		doc  map[string]any
		want int
	}{
		"still in line":   {map[string]any{"id": "s1", "queue": waiting}, 1},
		"not in line yet": {map[string]any{"id": "s1", "state": "booting"}, 1},
		"granted":         {map[string]any{"id": "s1", "queue": map[string]any{"granted": true}}, 0},
		"granted at once": {map[string]any{"id": "s1", "state": "launching", "queue": map[string]any{"granted": true, "waited_s": 0.0}}, 0},
		"ready":           {map[string]any{"id": "s1", "state": "ready"}, 0},
		"another session": {map[string]any{"id": "s2", "queue": waiting}, 0},
	} {
		stop := &askStopper{}
		h := &Up{Sessions: recordSessions{doc: tc.doc}, Stopper: stop}
		h.leaveLine(t.Context(), ports.RunAs{}, "d1", "s1")
		if len(stop.asked) != tc.want {
			t.Errorf("%s: asked %d stops, want %d", name, len(stop.asked), tc.want)
		}
		if tc.want == 1 && (stop.asked[0].Session != "s1" || !strings.Contains(stop.asked[0].Why, "waited in line")) {
			t.Errorf("%s: the stop %+v", name, stop.asked[0])
		}
	}
	(&Up{Sessions: recordSessions{doc: map[string]any{"id": "s1", "queue": waiting}}}).leaveLine(t.Context(), ports.RunAs{}, "d1", "s1") // no stopper: nothing to ask
}

// REV-2646 #8: `--queue 0` waits in no line, as the launch reads it: a full box answers at once.
func TestUpQueueZeroIsNoQueue(t *testing.T) {
	t.Parallel()
	boot := &specLauncher{recLauncher: recLauncher{Runtime: &fake.Runtime{}}}
	full := &ports.SlotRefusal{Scope: "box", Message: "this box already runs 4 devices, its limit", BoxHeld: 4, BoxSlots: 4, Queueable: true}
	h := &Up{Runtime: boot, Sessions: emptySessions{}, Slots: &gateStub{refusal: full}}
	var out strings.Builder
	c := &service.Request{Output: wire.OutputJSON, Stdout: &out, Stderr: &strings.Builder{}, Args: queueUpArgs(t, 0)}
	if _, err := h.Handle(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	if len(boot.launch) != 0 || !strings.Contains(out.String(), `"error":"full"`) {
		t.Fatalf("--queue 0 on a full box: boot %d, answer %s", len(boot.launch), out.String())
	}
}

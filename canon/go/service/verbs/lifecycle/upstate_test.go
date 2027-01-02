package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"os"
	"reflect"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
)

// stateWorld is prepWorld with the store's compare (a merge's expect) and its move, a screen per device and a flow run kept.
type stateWorld struct {
	*prepWorld
	screens map[string]*fakeScreen
	runs    *memRuns
	engine  *engineAnswers
	downs   chan string
}

func newStateWorld(t *testing.T) *stateWorld {
	t.Helper()
	w := &stateWorld{prepWorld: newPrepWorld(), screens: map[string]*fakeScreen{}, runs: &memRuns{}, downs: make(chan string, 8),
		engine: &engineAnswers{fakeFlows: fakeFlows{ran: ports.FlowRan{Started: true}}, answer: `{"ok": true}` + "\n"}}
	run := map[string]any{"id": "0123456789ab", "file": "/home/mia/f/states.yaml", "root": "/home/mia/f", "app": "Parity",
		"app_id": "dev.frostline.parity.lab", "by": "", "steps": 7}
	doc, err := json.Marshal(run)
	if err != nil {
		t.Fatal(err)
	}
	if err = w.runs.PutFlowRun(t.Context(), "0123456789ab", doc, flowTar(t)); err != nil {
		t.Fatal(err)
	}
	return w
}

func (w *stateWorld) MergeSession(ctx context.Context, key string, doc []byte, fields []string, expect map[string]json.RawMessage,
	box ...lifecycle.BoxState) (bool, int64, error) {
	w.mu.Lock()
	cur := w.docs[key]
	for field, want := range expect {
		var a, b any
		raw, _ := json.Marshal(cur[field])
		_ = json.Unmarshal(raw, &a)
		_ = json.Unmarshal(want, &b)
		if !reflect.DeepEqual(a, b) {
			w.mu.Unlock()
			return false, 1, nil
		}
	}
	w.mu.Unlock()
	return w.prepWorld.MergeSession(ctx, key, doc, fields, expect, box...)
}

func (w *stateWorld) MoveSession(_ context.Context, to, from, id string) error {
	w.mu.Lock()
	defer w.mu.Unlock()
	if cur := w.docs[to]; cur != nil && !recordOver(str(cur, "state")) || w.docs[from] == nil || w.docs[from]["id"] != id {
		return ports.ErrSwapChanged
	}
	w.docs[to] = w.docs[from]
	delete(w.docs, from)
	w.log = append(w.log, "move "+from+" "+to)
	return nil
}

func (w *stateWorld) observe(_ context.Context, d model.DeviceID) (ports.Observer, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	s, ok := w.screens[string(d)]
	if !ok {
		return nil, errors.New("no device " + string(d))
	}
	return s, nil
}

// fakeScreen is one device's screen: its words, and a picture that is a falling (or rising) grey ramp.
type fakeScreen struct {
	ports.Observer
	// cut is what the reads before the third did not read.
	cut    *observe.TreeCut
	labels []string
	// later are the words after the first read (a thawed app that draws its labels a moment late)
	later  []string
	rising bool
	reads  int
}

func (s *fakeScreen) Read(context.Context, bool) (ports.Screen, error) {
	s.reads++
	words, cut := s.labels, s.cut
	if s.later != nil && (s.reads > 1 && cut == nil || s.reads > 2) {
		words, cut = s.later, nil
	}
	var nodes []observe.Node
	for _, l := range words {
		nodes = append(nodes, observe.Node{Label: l})
	}
	return ports.Screen{Nodes: nodes, Cut: cut}, nil
}

// A label that is missing from a part of the screen may be in the rest: the check looks again, and says what it could not read.
func TestAStatesCheckLooksAgainWhenAPartWasNotRead(t *testing.T) {
	w, cut := newStateWorld(t), &observe.TreeCut{Unfinished: true}
	u := w.up().State
	u.Recheck = time.Millisecond
	at := &atState{Labels: []string{"Home", "Save"}}
	for name, tc := range map[string]struct {
		why    string
		screen fakeScreen
		reads  int
	}{
		"it is in the next look": {"", fakeScreen{labels: []string{"Home"}, later: []string{"Home", "Save"}, cut: cut}, 3},
		"no look has all of it":  {"missing “Save”, but part of the app was not read: there was no time for all of it in one look", fakeScreen{labels: []string{"Home"}, cut: cut}, checkLooks},
		"all was read":           {"missing “Save”", fakeScreen{labels: []string{"Home"}}, 1},
	} {
		screen := tc.screen
		w.screens["dev"] = &screen
		if _, why := u.check(t.Context(), "dev", at, false); why != tc.why || screen.reads != tc.reads {
			t.Errorf("%s: %q after %d looks", name, why, screen.reads)
		}
	}
}

func (s *fakeScreen) Frame(context.Context) (ports.Pixels, error) { return ramp(s.rising), nil }

func ramp(rising bool) ports.Pixels {
	const w, h = 90, 80
	p := ports.Pixels{RGBA: make([]byte, w*h*4), Width: w, Height: h}
	for y := range h {
		for x := range w {
			v := byte(250 - x*2)
			if rising {
				v = byte(x * 2)
			}
			o := (y*w + x) * 4
			p.RGBA[o], p.RGBA[o+1], p.RGBA[o+2], p.RGBA[o+3] = v, v, v, 255
		}
	}
	return p
}

func rampHash(rising bool) string {
	sum := dhash(ramp(rising))
	return hex.EncodeToString(sum[:])
}

func (w *stateWorld) stateDown(_ context.Context, c *service.Request) (service.Reply, error) {
	args, _ := typedArgs[schema.DownArgs](c.Args)
	w.downs <- string(c.Device) + " " + deref(args.Session)
	return service.Reply{}, nil
}

func (w *stateWorld) up() *Up {
	sess := &Session{Store: w}
	u := &UpState{Runs: w.runs, Flows: w.engine, Pauser: w, Observe: w.observe, Sessions: sess, Down: w.stateDown,
		Forget: func(d string) { w.say("forget " + d) }, Recheck: time.Millisecond,
		Now: func() time.Time { return time.Unix(1_800_000_000, 0) }}
	cat, err := schema.Commands()
	if err != nil {
		panic(err)
	}
	u.DecodeDown, u.DecodeTest, u.DecodeUp = service.SchemaDecoder(&cat, "down"), service.SchemaDecoder(&cat, "test"), service.SchemaDecoder(&cat, "up")
	u.DecodeRelaunch = service.SchemaDecoder(&cat, "relaunch")
	h := &Up{Sessions: sess, State: u}
	h.Judge = func() service.Judge { return service.Judge{} }
	return h
}

// copyAt puts a paused copy of the run's state at key, made by session by.
func (w *stateWorld) copyAt(key, id, state string, step int, by string, picture string) {
	w.put(key, rec(id, map[string]any{"device": key, "stop_dir": "/s/devices/" + key, "at_state": map[string]any{"run": "0123456789ab", "state": state, "step": step,
		"labels": []string{"Trail running shoes"}, "dhash": picture, "frozen_at": 1.0, "copy": true, "by": by}}))
	w.screens[key] = &fakeScreen{labels: []string{"Trail running shoes", "Back"}}
}

func stateCall(t *testing.T, h *Up, device, raw string, edit func(*service.Request)) (map[string]any, service.Reply) {
	t.Helper()
	return stateCallIn(t.Context(), t, h, device, raw, edit)
}

func stateCallIn(ctx context.Context, t *testing.T, h *Up, device, raw string, edit func(*service.Request)) (map[string]any, service.Reply) {
	t.Helper()
	var out bytes.Buffer
	c := &service.Request{Caller: service.Caller{Principal: principal.Principal{Account: "mia", UID: 1001}}, Args: addArgs0(t, "up", raw),
		Stdout: &out, Stderr: io.Discard, Output: wire.OutputJSON, Device: wire.DeviceID(device)}
	if edit != nil {
		edit(c)
	}
	reply, err := h.Handle(ctx, c)
	if err != nil {
		t.Fatal(err)
	}
	var answer map[string]any
	if reply.Err == nil {
		if err := json.Unmarshal(out.Bytes(), &answer); err != nil {
			t.Fatalf("answer %q: %v", out.String(), err)
		}
	}
	return answer, reply
}

// stateBoot is a launch that makes the device's record.
type stateBoot struct {
	*fake.Runtime
	boot func(*ports.BootSpec)
}

func (b *stateBoot) Boot(_ context.Context, _ ports.RunAs, spec *ports.BootSpec) (ports.Launch, error) {
	b.boot(spec)
	return ports.Launch{Token: json.RawMessage(`{}`), Device: "mia-3", Session: "fresh"}, nil
}

func (b *stateBoot) Settle(context.Context, ports.RunAs, *ports.BootSpec, *ports.Launch, ports.Observed) (ports.Report, error) {
	return ports.Report{"ok": json.RawMessage(`true`), "state": json.RawMessage(`"ready"`), "session": json.RawMessage(`"fresh"`)}, nil
}

func reachedOf(t *testing.T, answer map[string]any) map[string]any {
	t.Helper()
	r, ok := answer["reached"].(map[string]any)
	if !ok {
		t.Fatalf("no reached: %v", answer)
	}
	return r
}

func (w *stateWorld) nextDown(t *testing.T) string {
	t.Helper()
	select {
	case d := <-w.downs:
		return d
	case <-time.After(5 * time.Second):
		t.Fatal("no down")
		return ""
	}
}

// A paused copy of the state is resumed, checked against the picture it was paused on and swapped in under the caller's device:
// the handle is the caller's own, and the session it ran goes down.
func TestUpStateSwapsAPausedCopyIntoTheCallersDevice(t *testing.T) {
	w := newStateWorld(t)
	w.put("mia-1", rec("live", map[string]any{"device": "mia-1"}))
	w.copyAt("mia-1-c1", "copy1", "success", 6, "", rampHash(false))
	answer, reply := stateCall(t, w.up(), "mia-1", `{"state":"0123456789ab:success"}`, nil)
	if reply.Err != nil {
		t.Fatalf("refused: %+v", reply.Err)
	}
	r := reachedOf(t, answer)
	if answer["device"] != "mia-1" || answer["session"] != "copy1" || r["via"] != "copy" || r["copy"] != "mia-1-c1" || r["bits"] != 0.0 ||
		r["state"] != "success" || r["step"] != 6.0 || r["fallback"] != nil {
		t.Fatalf("answer: %v", answer)
	}
	if w.id("mia-1") != "copy1" || w.id("mia-1-c1") != "live" {
		t.Fatalf("records: mia-1 %s, mia-1-c1 %s", w.id("mia-1"), w.id("mia-1-c1"))
	}
	if d := w.nextDown(t); d != "mia-1-c1 live" {
		t.Fatalf("down: %s", d)
	}
	if log := w.said(); !slices.Contains(log, "resume mia-1-c1") || !slices.Contains(log, "swap mia-1 mia-1-c1") {
		t.Fatalf("log: %q", log)
	}
	w.mu.Lock()
	note, _ := w.docs["mia-1"]["at_state"].(map[string]any)
	w.mu.Unlock()
	if note["copy"] != nil || note["taken"] != nil || note["state"] != "success" {
		t.Fatalf("the taken copy's note: %v", note)
	}
	if w.engine.got != nil {
		t.Fatal("a copy taken ran the flow")
	}
}

// A device that runs nothing takes the copy's session itself: nothing is left to stop.
func TestUpStateMovesACopyIntoADeviceThatRunsNothing(t *testing.T) {
	w := newStateWorld(t)
	w.copyAt("mia-1-c1", "copy1", "success", 6, "", rampHash(false))
	answer, reply := stateCall(t, w.up(), "mia-2", `{"state":"0123456789ab:6"}`, nil)
	if reply.Err != nil || reachedOf(t, answer)["via"] != "copy" {
		t.Fatalf("reply %+v answer %v", reply.Err, answer)
	}
	if w.id("mia-2") != "copy1" || w.id("mia-1-c1") != "" || !slices.Contains(w.said(), "move mia-1-c1 mia-2") {
		t.Fatalf("records: %v log %q", w.docs, w.said())
	}
	select {
	case d := <-w.downs:
		t.Fatalf("a move downed %s", d)
	case <-time.After(50 * time.Millisecond):
	}
}

// A copy whose labels are drawn a moment after its thaw passes the one read more.
func TestUpStateRereadsAThawedCopyOnce(t *testing.T) {
	w := newStateWorld(t)
	w.copyAt("mia-1-c1", "copy1", "success", 6, "", rampHash(false))
	screen := w.screens["mia-1-c1"]
	if screen == nil {
		t.Fatal("no screen")
	}
	screen.later, screen.labels = screen.labels, []string{"Back"}
	answer, reply := stateCall(t, w.up(), "mia-2", `{"state":"0123456789ab:success"}`, nil)
	if reply.Err != nil || reachedOf(t, answer)["via"] != "copy" || screen.reads != 2 {
		t.Fatalf("reply %+v answer %v reads %d", reply.Err, answer, screen.reads)
	}
}

// A copy that is not at its state (another picture) goes down, and the flow replays to it on the caller's device, saying why.
func TestUpStateReplaysWhenTheCopyIsNotAtItsState(t *testing.T) {
	w := newStateWorld(t)
	w.put("mia-1", rec("live", map[string]any{"device": "mia-1", "app": map[string]any{"source": "/home/mia/Parity.app", "bundle_id": "dev.x"}}))
	w.screens["mia-1"] = &fakeScreen{labels: []string{"trail RUNNING shoes"}}
	w.copyAt("mia-1-c1", "copy1", "success", 6, "", rampHash(true))
	answer, reply := stateCall(t, w.up(), "mia-1", `{"state":"0123456789ab:success"}`, nil)
	if reply.Err != nil {
		t.Fatalf("refused: %+v", reply.Err)
	}
	r := reachedOf(t, answer)
	if r["via"] != "replay" || !strings.Contains(str(r, "fallback"), "the picture differs (64 of 64 bits)") || answer["session"] != "live" {
		t.Fatalf("answer: %v", answer)
	}
	if d := w.nextDown(t); d != "mia-1-c1 copy1" {
		t.Fatalf("down: %s", d)
	}
	// the device runs the app already: the flow keeps its launchApp, and stops after step 6
	cut := tarFile(t, []byte(w.engine.tree), "states.yaml")
	if !strings.Contains(cut, "- launchApp") || !strings.HasSuffix(strings.TrimSpace(cut), "- takeScreenshot: success") {
		t.Fatalf("the replayed flow:\n%s", cut)
	}
	if w.engine.got.Device != "mia-1" || !slices.Contains(w.engine.got.Args, "--app-id=dev.frostline.parity.lab") {
		t.Fatalf("flow step: %+v", w.engine.got)
	}
}

// A replay that ends on a screen without the state's labels is refused, naming them.
func TestUpStateRefusesAReplayThatMissesTheStatesLabels(t *testing.T) {
	w := newStateWorld(t)
	w.put("mia-1", rec("live", map[string]any{"device": "mia-1", "app": map[string]any{"source": "/home/mia/Parity.app"}}))
	w.screens["mia-1"] = &fakeScreen{labels: []string{"Choose a fixture to load."}}
	_, reply := stateCall(t, w.up(), "mia-1", `{"state":"0123456789ab:success"}`, nil)
	if reply.Err == nil || !strings.Contains(reply.Err.Message, "reached another screen than success: missing “Trail running shoes”") {
		t.Fatalf("reply: %+v", reply.Err)
	}
}

// --paused replays and pauses the device there: a copy whose note holds the picture it was paused on.
func TestUpStatePausedLeavesACopy(t *testing.T) {
	w := newStateWorld(t)
	w.put("mia-1-c1", rec("c1", map[string]any{"device": "mia-1-c1", "stop_dir": "/s/devices/mia-1-c1", "app": map[string]any{"source": "/x/Parity.app"}}))
	w.screens["mia-1-c1"] = &fakeScreen{labels: []string{"Trail running shoes"}}
	answer, reply := stateCall(t, w.up(), "mia-1-c1", `{"state":"0123456789ab:success","paused":true}`, nil)
	if reply.Err != nil || reachedOf(t, answer)["paused"] != true {
		t.Fatalf("reply %+v answer %v", reply.Err, answer)
	}
	w.mu.Lock()
	note, _ := w.docs["mia-1-c1"]["at_state"].(map[string]any)
	w.mu.Unlock()
	if note["copy"] != true || note["frozen_at"] != 1.8e9 || note["dhash"] != rampHash(false) || note["step"] != 6.0 {
		t.Fatalf("note: %v", note)
	}
	if !slices.Contains(w.said(), "pause mia-1-c1") {
		t.Fatalf("log: %q", w.said())
	}
	// and the next up --state takes it
	answer, reply = stateCall(t, w.up(), "mia-2", `{"state":"0123456789ab:success"}`, nil)
	if reply.Err != nil || reachedOf(t, answer)["copy"] != "mia-1-c1" {
		t.Fatalf("take: %+v %v", reply.Err, answer)
	}
}

// A device that runs nothing is started with the run's app, and the flow replays without its own launch.
func TestUpStateStartsTheRunsAppAndDropsTheFlowsLaunch(t *testing.T) {
	w := newStateWorld(t)
	h := w.up()
	w.screens["mia-3"] = &fakeScreen{labels: []string{"Trail running shoes"}}
	var upped []string
	h.Runtime = &stateBoot{Runtime: &fake.Runtime{}, boot: func(spec *ports.BootSpec) {
		upped = append(upped, deref(spec.Target))
		w.put("mia-3", rec("fresh", map[string]any{"device": "mia-3"}))
	}}
	answer, reply := stateCall(t, h, "mia-3", `{"state":"0123456789ab:success"}`, nil)
	if reply.Err != nil {
		t.Fatalf("refused: %+v", reply.Err)
	}
	if !slices.Equal(upped, []string{"Parity"}) || reachedOf(t, answer)["via"] != "replay" {
		t.Fatalf("ups %q answer %v", upped, answer)
	}
	if cut := tarFile(t, []byte(w.engine.tree), "states.yaml"); strings.Contains(cut, "launchApp") {
		t.Fatalf("the launch was replayed:\n%s", cut)
	}
}

// A flow's step may be a call on the device itself (pressKey home): while the flow runs the up stands aside for it, and it has its turn
// again before it looks at the screen.
func TestUpStateStandsAsideWhileTheFlowRuns(t *testing.T) {
	for name, ends := range map[string]bool{"the turn comes back": false, "the call ends first": true} {
		t.Run(name, func(t *testing.T) {
			w := newStateWorld(t)
			h := w.up()
			screen := &fakeScreen{labels: []string{"Trail running shoes"}}
			h.Runtime = &stateBoot{Runtime: &fake.Runtime{}, boot: func(*ports.BootSpec) {
				w.put("mia-3", rec("fresh", map[string]any{"device": "mia-3"}))
			}}
			ctx, end := context.WithCancel(t.Context())
			defer end()
			did := []string{}
			_, reply := stateCallIn(ctx, t, h, "mia-3", `{"state":"0123456789ab:success"}`, func(c *service.Request) {
				c.StandAside = func() func() <-chan struct{} {
					if w.engine.got != nil {
						t.Error("it stood aside after the flow")
					}
					did = append(did, "aside")
					return func() <-chan struct{} {
						if w.engine.got == nil {
							t.Error("it asked for its turn before the flow ran")
						}
						did = append(did, "back")
						if ends {
							end()
							return make(chan struct{})
						}
						w.screens["mia-3"] = screen // nothing reads the screen before the turn is back
						resumed := make(chan struct{})
						close(resumed)
						return resumed
					}
				}
			})
			if !slices.Equal(did, []string{"aside", "back"}) || (reply.Err != nil) != ends {
				t.Fatalf("%q, %+v", did, reply.Err)
			}
		})
	}
}

// A device a take moved a copy's session into does not replay by relaunching it (the relaunched app no longer answered its
// control server: MEASURED lab 4, 30 of 30): that session goes down and the replay starts from a fresh launch.
func TestUpStateReplaysOntoATakenDeviceFromAFreshLaunch(t *testing.T) {
	w := newStateWorld(t)
	h := w.up()
	// what a swap leaves: the record names the device it is now, and the folder of the name it started under
	w.put("mia-3", rec("taken", map[string]any{"device": "mia-3", "stop_dir": "/state/devices/mia-3-c2", "app": map[string]any{"source": "/x/Parity.app"}}))
	w.screens["mia-3"] = &fakeScreen{labels: []string{"Trail running shoes"}}
	h.State.Down = func(ctx context.Context, c *service.Request) (service.Reply, error) {
		reply, err := w.stateDown(ctx, c)
		w.put(string(c.Device), rec("taken", map[string]any{"state": "ended"}))
		return reply, err
	}
	var upped []string
	h.Runtime = &stateBoot{Runtime: &fake.Runtime{}, boot: func(spec *ports.BootSpec) {
		upped = append(upped, deref(spec.Target))
		w.put("mia-3", rec("fresh", map[string]any{"device": "mia-3"}))
	}}
	answer, reply := stateCall(t, h, "mia-3", `{"state":"0123456789ab:success"}`, nil)
	if reply.Err != nil {
		t.Fatalf("refused: %+v", reply.Err)
	}
	if d := w.nextDown(t); d != "mia-3 taken" {
		t.Fatalf("down: %s", d)
	}
	if !slices.Equal(upped, []string{"Parity"}) || reachedOf(t, answer)["via"] != "replay" || answer["session"] != "fresh" {
		t.Fatalf("ups %q answer %v", upped, answer)
	}
	if cut := tarFile(t, []byte(w.engine.tree), "states.yaml"); strings.Contains(cut, "launchApp") {
		t.Fatalf("the launch was replayed:\n%s", cut)
	}
}

// up --state does not change whose localhost the device has: one that is up with another is refused, as by a plain up; a paused copy with another is
// not taken; and a session that makes way for a fresh launch hands its own on.
func TestUpStateKeepsWhoseLocalhostTheDeviceHas(t *testing.T) {
	parity := map[string]any{"source": "/x/Parity.app"}
	for _, c := range []struct{ variant, word, refused string }{
		{"lean", "", ""}, {"lean", `,"own_localhost":true`, "without a localhost of its own"}, {"lean", `,"machine_localhost":true`, ""},
		{"lean+ownlocalhost", "", ""}, {"lean+ownlocalhost", `,"own_localhost":true`, ""},
		{"lean+ownlocalhost", `,"machine_localhost":true`, "without this machine's localhost"},
	} {
		w := newStateWorld(t)
		w.put("mia-1", rec("live", map[string]any{"device": "mia-1", "variant": c.variant, "app": parity}))
		w.screens["mia-1"] = &fakeScreen{labels: []string{"Trail running shoes"}}
		answer, reply := stateCall(t, w.up(), "mia-1", `{"state":"0123456789ab:success"`+c.word+`}`, nil)
		if c.refused == "" && (reply.Err != nil || answer["session"] != "live") ||
			c.refused != "" && (reply.Err == nil || reply.Err.Code != "busy" || !strings.Contains(reply.Err.Message, c.refused)) {
			t.Errorf("%s, asked with %q: %+v %v", c.variant, c.word, reply.Err, answer)
		}
	}
	for _, c := range []struct{ live, paused, via string }{
		{"lean+ownlocalhost", "lean", "replay"}, {"lean", "lean+ownlocalhost", "replay"}, {"lean+ownlocalhost", "ownlocalhost", "copy"}, {"lean", "machinelocalhost", "copy"},
	} {
		w := newStateWorld(t)
		w.put("mia-1", rec("live", map[string]any{"device": "mia-1", "variant": c.live, "app": parity}))
		w.screens["mia-1"] = &fakeScreen{labels: []string{"Trail running shoes"}}
		w.copyAt("mia-1-c1", "copy1", "success", 6, "", rampHash(false))
		if doc := w.docs["mia-1-c1"]; doc != nil {
			doc["variant"] = c.paused
		}
		if answer, reply := stateCall(t, w.up(), "mia-1", `{"state":"0123456789ab:success"}`, nil); reply.Err != nil || reachedOf(t, answer)["via"] != c.via {
			t.Errorf("%s up, a copy of %s: %+v %v", c.live, c.paused, reply.Err, answer)
		}
	}
	for _, c := range []struct{ variant, word, want string }{ // a word that somebody says now is theirs, and no device's
		{"lean+ownlocalhost", "", "own, standing in"}, {"machinelocalhost", "", "machine, standing in"}, {"lean", "", ", standing in"},
		{"lean+ownlocalhost", `,"machine_localhost":true`, "machine"},
	} {
		w := newStateWorld(t)
		h := w.up()
		w.put("mia-3", rec("taken", map[string]any{"device": "mia-3", "variant": c.variant, "stop_dir": "/state/devices/mia-3-c2", "app": parity}))
		w.screens["mia-3"] = &fakeScreen{labels: []string{"Trail running shoes"}}
		h.State.Down = func(ctx context.Context, r *service.Request) (service.Reply, error) {
			reply, err := w.stateDown(ctx, r)
			w.put(string(r.Device), rec("taken", map[string]any{"state": "ended"}))
			return reply, err
		}
		var upped []string
		h.Runtime = &stateBoot{Runtime: &fake.Runtime{}, boot: func(spec *ports.BootSpec) {
			said := localhostOf(&schema.UpArgs{OwnLocalhost: spec.OwnLocalhost, MachineLocalhost: spec.MachineLocalhost})
			if spec.StandsIn {
				said += ", standing in"
			}
			upped = append(upped, said)
			w.put("mia-3", rec("fresh", map[string]any{"device": "mia-3"}))
		}}
		if _, reply := stateCall(t, h, "mia-3", `{"state":"0123456789ab:success"`+c.word+`}`, nil); reply.Err != nil || !slices.Equal(upped, []string{c.want}) {
			t.Errorf("%s goes down for a fresh launch, asked with %q: %q %+v", c.variant, c.word, upped, reply.Err)
		}
	}
}

// A warm-pool standby under the caller's name runs no app for it: the up claims it, and the replay starts after that launch.
func TestUpStateClaimsAStandbyBeforeItReplays(t *testing.T) {
	w := newStateWorld(t)
	h := w.up()
	w.put("mia-4", rec("sb", map[string]any{"device": "mia-4", "state": "standby", "standby": map[string]any{"claimed_at": 0},
		"app": map[string]any{"source": "/x/Parity.app"}}))
	w.screens["mia-4"] = &fakeScreen{labels: []string{"Trail running shoes"}}
	var upped []string
	h.Runtime = &stateBoot{Runtime: &fake.Runtime{}, boot: func(spec *ports.BootSpec) {
		upped = append(upped, deref(spec.Target))
		w.put("mia-4", rec("fresh", map[string]any{"device": "mia-4"}))
	}}
	answer, reply := stateCall(t, h, "mia-4", `{"state":"0123456789ab:success"}`, nil)
	if reply.Err != nil {
		t.Fatalf("refused: %+v", reply.Err)
	}
	if !slices.Equal(upped, []string{"Parity"}) || reachedOf(t, answer)["via"] != "replay" {
		t.Fatalf("ups %q answer %v", upped, answer)
	}
}

// An agent's call takes only copies its own session made; a person's, only those no agent session made. A copy claimed by
// another take meanwhile is left to it.
func TestUpStatePicksOnlyTheCallersCopiesAndClaimsOnce(t *testing.T) {
	w := newStateWorld(t)
	w.copyAt("c-person", "p", "success", 6, "", rampHash(false))
	w.copyAt("c-s1", "a", "success", 6, "s-1", rampHash(false))
	w.copyAt("c-s2", "b", "success", 6, "s-2", rampHash(false))
	w.copyAt("c-other", "o", "start", 4, "", rampHash(false))
	u := w.up().State
	agent := &service.Request{Caller: service.Caller{RunOwnerOnly: true, Session: "s-1"}}
	for _, tc := range []struct {
		c    *service.Request
		want string
	}{{&service.Request{}, "c-person"}, {agent, "c-s1"}} {
		key, rec, raw := u.pick(t.Context(), tc.c, "0123456789ab", 6, "mia-1")
		if key != tc.want || rec == nil {
			t.Fatalf("pick: %q, want %q", key, tc.want)
		}
		if why := u.claim(t.Context(), key, rec, raw); why != "" {
			t.Fatalf("claim: %s", why)
		}
		if why := u.claim(t.Context(), key, rec, raw); why != "copy "+key+" was taken by another up --state" {
			t.Fatalf("second claim: %q", why)
		}
		if again, _, _ := u.pick(t.Context(), tc.c, "0123456789ab", 6, "mia-1"); again != "" {
			t.Fatalf("a claimed copy was picked again: %s", again)
		}
	}
	// a session a take moved off its copy's name is in use, even if its note still says copy (its last write failed)
	w.put("mia-9", rec("mv", map[string]any{"device": "mia-9", "stop_dir": "/s/devices/c-moved", "at_state": map[string]any{
		"run": "0123456789ab", "state": "success", "step": 6, "labels": []string{"Trail running shoes"}, "frozen_at": 0.1, "copy": true}}))
	if key, _, _ := u.pick(t.Context(), &service.Request{}, "0123456789ab", 6, "mia-1"); key != "" {
		t.Fatalf("a moved session was picked as a copy: %q", key)
	}
	// a claim whose take never finished (the core stopped between claim and move) lapses: the copy is taken again
	later := w.up().State
	later.Now = func() time.Time { return time.Unix(1_800_000_000+61, 0) }
	if key, _, _ := later.pick(t.Context(), &service.Request{}, "0123456789ab", 6, "mia-1"); key != "c-person" {
		t.Fatalf("a lapsed claim's copy: %q", key)
	}
}

// SEC-3252: a copy owned by another member, or by one when the caller's device has no owner, is not taken (as a swap refuses the
// pair); the person's own copy is.
func TestUpStateTakesOnlyACopyOfTheSameOwner(t *testing.T) {
	w := newStateWorld(t)
	w.copyAt("c-bob", "b", "success", 6, "", rampHash(false))
	w.copyAt("c-mia", "m", "success", 6, "", rampHash(false))
	bobs, ok := w.docs["c-bob"]["at_state"].(map[string]any)
	if !ok {
		t.Fatal("no note at c-bob")
	}
	bobs["frozen_at"] = 0.5 // bob's is the older: the one picked were owners not compared
	w.owners = map[string]string{"c-bob": "bob", "c-mia": "mia", "mia-1": "mia"}
	u := w.up().State
	if key, _, _ := u.pick(t.Context(), &service.Request{}, "0123456789ab", 6, "mia-1"); key != "c-mia" {
		t.Fatalf("picked %q, want mia's own copy", key)
	}
	if key, _, _ := u.pick(t.Context(), &service.Request{}, "0123456789ab", 6, "fresh"); key != "" {
		t.Fatalf("an unowned device picked owned copy %q", key)
	}
	if err := u.Sessions.move(t.Context(), "fresh", "c-bob", "b"); err == nil || !strings.Contains(err.Error(), "do not belong to the same account") {
		t.Fatalf("an owned copy moved into an unowned name: %v", err)
	}
	if err := u.Sessions.move(t.Context(), "mia-1", "c-mia", "m"); err != nil {
		t.Fatalf("mia's copy into mia's device: %v", err)
	}
}

// SEC-3252: a call through a token pinned to a device replays only the runs that ran on that device, as it restores only that
// device's snapshots.
func TestUpStatePinnedTokenReplaysOnlyItsDevicesRuns(t *testing.T) {
	w := newStateWorld(t)
	doc, _ := json.Marshal(map[string]any{"id": "cccccccccccc", "file": "/f/states.yaml", "root": "/f", "app": "Parity", "device": "mia-1"})
	if err := w.runs.PutFlowRun(t.Context(), "cccccccccccc", doc, flowTar(t)); err != nil {
		t.Fatal(err)
	}
	u := w.up().State
	pinnedTo := func(device string) *service.Request {
		return &service.Request{Caller: service.Caller{Pinned: true}, Device: wire.DeviceID(device)}
	}
	// a run no session made (the person's own, made on no recorded device) and another device's run are both refused
	for _, tc := range []struct{ device, run string }{{"mia-1", "0123456789ab"}, {"mia-2", "cccccccccccc"}} {
		_, _, _, f := u.resolve(t.Context(), pinnedTo(tc.device), tc.run+":success")
		if f == nil || !strings.Contains(f.Message, "did not run on device "+tc.device) || string(f.Fields["refused_by"]) != `"pin"` {
			t.Fatalf("%s on %s: %+v", tc.run, tc.device, f)
		}
	}
	if _, _, _, f := u.resolve(t.Context(), pinnedTo("mia-1"), "cccccccccccc:success"); f != nil {
		t.Fatalf("the pinned device's own run: %+v", f)
	}
	_, reply := stateCall(t, w.up(), "mia-2", `{"state":"cccccccccccc:success"}`, func(c *service.Request) { c.Pinned = true })
	if reply.Err == nil || w.engine.got != nil || len(w.said()) != 0 {
		t.Fatalf("a pinned refusal acted: %+v %q", reply.Err, w.said())
	}
}

func TestUpStateRefusals(t *testing.T) {
	w := newStateWorld(t)
	doc, _ := json.Marshal(map[string]any{"id": "bbbbbbbbbbbb", "file": "/f/states.yaml", "root": "/f", "app": "Parity", "by": "s-1"})
	if err := w.runs.PutFlowRun(t.Context(), "bbbbbbbbbbbb", doc, flowTar(t)); err != nil {
		t.Fatal(err)
	}
	asAgent := func(c *service.Request) { c.RunOwnerOnly, c.Session = true, "s-2" }
	for _, tc := range []struct {
		edit   func(*service.Request)
		device string
		raw    string
		want   string
	}{
		{nil, "mia-1", `{"state":"0123456789ab"}`, "--state takes RUN:STATE"},
		{nil, "mia-1", `{"state":"ffffffffffff:success"}`, "no flow run ffffffffffff is kept here"},
		{nil, "mia-1", `{"state":"0123456789ab:nope"}`, "states: start, success; steps: 1 to 7"},
		{nil, "mia-1", `{"state":"0123456789ab:success","target":"Other"}`, "is a run of Parity, not Other"},
		{nil, "", `{"state":"0123456789ab:success"}`, "up --state starts a named device"},
		{asAgent, "mia-1", `{"state":"bbbbbbbbbbbb:success"}`, "flow run bbbbbbbbbbbb"},
		{nil, "mia-1", `{"target":"Parity","paused":true}`, "--paused"},
	} {
		_, reply := stateCall(t, w.up(), tc.device, tc.raw, tc.edit)
		if reply.Err == nil || !strings.Contains(reply.Err.Message, tc.want) {
			t.Errorf("%s: %+v", tc.raw, reply.Err)
		}
	}
	if w.engine.got != nil || len(w.said()) != 0 {
		t.Fatalf("a refusal acted: %q", w.said())
	}
}

// SEC-3436 FU-3: the warm-up's name prefix is the core's mark of app add's own launch, so a typed up --name cannot carry it.
func TestUpRefusesTheAddWarmUpName(t *testing.T) {
	w := newStateWorld(t)
	_, reply := stateCall(t, w.up(), "mia-1", `{"target":"Parity","name":"add-warm-1-2"}`, nil)
	if reply.Err == nil || !strings.Contains(reply.Err.Message, "add-warm-") || !strings.Contains(reply.Err.Message, "--name") {
		t.Fatalf("up --name add-warm-1-2: %+v", reply.Err)
	}
	if w.engine.got != nil || len(w.said()) != 0 {
		t.Fatalf("the refusal acted: %q", w.said())
	}
	// SEC-3477 FU-B: up --state replays its launch through this same verb, so the name is refused there too
	_, reply = stateCall(t, w.up(), "mia-1", `{"state":"0123456789ab:success","name":"add-warm-1"}`, nil)
	if reply.Err == nil || !strings.Contains(reply.Err.Message, "add-warm-") {
		t.Fatalf("up --state --name add-warm-1: %+v", reply.Err)
	}
	if w.engine.got != nil {
		t.Fatalf("the --state refusal launched: %q", w.said())
	}
}

// A device at a flow run's state keeps no prepared devices: a forked first screen is not its state.
func TestADeviceAtAStateIsNotRefilled(t *testing.T) {
	w := newPrepWorld()
	w.put("dev", rec("live", map[string]any{"at_state": map[string]any{"run": "0123456789ab", "state": "success", "step": 6}}))
	p := w.prepared()
	p.Refill(t.Context(), &service.Request{}, "dev")
	p.work.Wait()
	if log := w.said(); len(log) != 0 {
		t.Fatalf("refilled: %q", log)
	}
}

func TestStateLabelsMatchAsTheFlowReadsThem(t *testing.T) {
	seen := []string{"RNR 312 - Expo", "Tap to log in!", "can't be blank"}
	for _, tc := range []struct {
		want []string
		lost []string
	}{
		{[]string{"RNR .*", "tap TO log in!"}, nil},
		{[]string{"can't be blank", "Tap to log in"}, []string{"Tap to log in"}},
		{[]string{"(unclosed", "RNR"}, []string{"(unclosed", "RNR"}},
		{[]string{`Tap\ to\ log\ in!`, `RNR\ \d+\ \-\ Expo`, `can't\ be\ blank`}, nil}, // Python's re.escape, as Maestro reads it
	} {
		if got := missingLabels(tc.want, seen); !slices.Equal(got, tc.lost) {
			t.Errorf("%q: %q, want %q", tc.want, got, tc.lost)
		}
	}
	if lost := missingLabels([]string{`It's \$5\.00 \(a\+b\)`}, []string{"It's $5.00 (a+b)"}); lost != nil { // review's escapes
		t.Errorf("review's pattern: %q", lost)
	}
	if missingLabels([]string{"(unclosed"}, []string{"(unclosed"}) != nil {
		t.Error("an expression that is not valid does not match itself")
	}
}

func TestDHashTellsPicturesApart(t *testing.T) {
	if rampHash(false) != "ffffffffffffffff" || rampHash(true) != "0000000000000000" {
		t.Fatalf("ramps: %s %s", rampHash(false), rampHash(true))
	}
	if sum := dhash(ports.Pixels{Width: 4, Height: 4, RGBA: make([]byte, 64)}); sum != [8]byte{} {
		t.Fatal("a picture too small hashes")
	}
}

// SEC-3252: a copy is taken on what its note says, so only the core writes the note: a `_session merge` of it is refused, and a
// put carries back the stored note of the same session whatever its doc says (a new session's record starts with none).
func TestOnlyTheCoreWritesTheStateNote(t *testing.T) {
	w := newPrepWorld()
	note := map[string]any{"run": "0123456789ab", "step": 6, "copy": true, "frozen_at": 1.0}
	w.put("dev", rec("s1", map[string]any{"at_state": note}))
	h := &Session{Store: w}
	action, fields, doc := "merge", `["at_state"]`, `{"id":"s1","at_state":{"copy":false}}`
	if _, err := h.run(t.Context(), action, "dev", &schema.InternalSessionArgs{Action: &action, Fields: &fields, Doc: &doc}, nil); !errors.Is(err, errSessionUsage) {
		t.Fatalf("a merge of the note: %v", err)
	}
	stored, err := json.Marshal(note)
	if err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct{ doc, want string }{
		{`{"id":"s1","state":"ready","at_state":{"copy":false,"labels":[]}}`, string(stored)}, // a forged note: the stored one stays
		{`{"id":"s1","state":"ready"}`, string(stored)},                                       // a put that left it out keeps it
		{`{"id":"s2","state":"launching","at_state":{"copy":true}}`, ""},                      // a new session's record: none
	} {
		out, err := h.withCoreNote(t.Context(), "dev", []byte(tc.doc))
		if err != nil {
			t.Fatal(err)
		}
		var got map[string]json.RawMessage
		if err := json.Unmarshal(out, &got); err != nil {
			t.Fatal(err)
		}
		if string(got["at_state"]) != tc.want {
			t.Errorf("put %s: note %s, want %s", tc.doc, got["at_state"], tc.want)
		}
	}
	// a copy whose note records neither labels nor a picture is no copy: its check fails before any screen is read
	u := newStateWorld(t).up().State
	if _, why := u.check(t.Context(), "none", &atState{Copy: true}, true); why == "" {
		t.Fatal("an empty note passed the copy's check")
	}
}

// The CLI sends every up option, at its zero value when it was not given (cli/argparse, `frostline up --state R:S --minutes 60`):
// such a take is a plain one and takes the copy.
func TestUpStateTakesACopyForTheCLIsPlainCall(t *testing.T) {
	w := newStateWorld(t)
	w.put("mia-1", rec("live", map[string]any{"device": "mia-1", "stop_dir": "/s/devices/mia-1", "app": map[string]any{"source": "/x/Parity.app"}}))
	w.copyAt("mia-1-c1", "c1", "success", 6, "", rampHash(false))
	cli := `{"app":null,"app_arg":[],"app_logs":false,"appearance":null,"auto_allow_alerts":false,"clear_state":false,"cpus":null,"date":null,"deadline":null,` +
		`"dev":false,"device_type":null,"ephemeral":false,"exec_host":false,"fixture_route":[],"force":false,"from_device":null,` +
		`"idle":null,"instant_navigation":false,"keep_keychain":false,"keychain":false,"label":null,"language":null,"locale":null,"location":null,"minutes":60,` +
		`"name":null,"no_recipe":false,"no_wait":false,"no_warm":false,"paused":false,"posture":null,"profile":null,"queue":null,` +
		`"requires":null,"scale":null,"secret_env":[],"secrets":null,"sigtrace":false,"slots":null,"standby":false,"standby_idle":null,` +
		`"state":"0123456789ab:success","status_bar_941":false,"status_bar_time":null,"take_over_data":null,"target":null,` +
		`"time_scale":null,"timeout":null,"timezone":null,"ui_timeout":null,"variant":null}`
	answer, reply := stateCall(t, w.up(), "mia-1", cli, nil)
	if reply.Err != nil || reachedOf(t, answer)["via"] != "copy" {
		t.Fatalf("the CLI's plain take: %+v %v", reply.Err, answer)
	}
}

// A call that names how its device is launched is replayed onto a fresh launch, never given a copy launched without it.
func TestUpStateLaunchOptionsNeedAReplay(t *testing.T) {
	str := func(s string) *string { return &s }
	n := int64(30)
	no := false
	for _, tc := range []struct {
		secrets map[string]string
		want    string
		args    schema.UpArgs
	}{
		{nil, "", schema.UpArgs{State: str("0123456789ab:success"), Minutes: &n}},
		{nil, "", schema.UpArgs{State: str("0123456789ab:success"), Dev: &no, Locale: str("")}}, // zero values name nothing
		{nil, "--requires", schema.UpArgs{State: str("0123456789ab:success"), Requires: str("camera")}},
		{nil, "--locale", schema.UpArgs{State: str("0123456789ab:success"), Locale: str("fr_FR")}},
		{map[string]string{"TOKEN": "x"}, "launch secrets", schema.UpArgs{State: str("0123456789ab:success")}},
	} {
		if got := launchShaped(&tc.args, &service.Request{LaunchSecrets: tc.secrets}); got != tc.want {
			t.Errorf("%+v %v: %v, want %v", tc.args, tc.secrets, got, tc.want)
		}
	}
	upload, err := os.CreateTemp(t.TempDir(), "app")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = upload.Close() }()
	if launchShaped(&schema.UpArgs{State: str("0123456789ab:success")}, &service.Request{InputFile: upload}) != "an uploaded app" {
		t.Error("an uploaded app took a copy of the run's")
	}
	// SEC-3258: a copy made with launch options would reach a later plain take that never named them: --paused refuses them
	w := newStateWorld(t)
	_, reply := stateCall(t, w.up(), "mia-1", `{"state":"0123456789ab:success","paused":true,"locale":"fr_FR"}`, nil)
	if reply.Err == nil || !strings.Contains(reply.Err.Message, "takes no launch options") || w.engine.got != nil || len(w.said()) != 0 {
		t.Fatalf("--paused with a locale: %+v %q", reply.Err, w.said())
	}
}

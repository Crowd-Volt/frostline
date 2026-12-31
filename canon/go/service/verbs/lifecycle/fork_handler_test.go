package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"slices"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"testing/synctest"
	"time"

	"frostline/api/wire"
	"frostline/domain/appdata"
	"frostline/domain/model"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
	agentsession "frostline/session"
)

// forkWorld is one fork's world without a box: the parent's record, the hold, the copy, the session book and the forks' ups,
// with every step written to one ordered log.
type forkWorld struct {
	holdErr  error
	copyErr  error
	flushErr error  // the parent's flusher's answer (FlushPrefs); newForkWorld's cannot be asked, so the tick wait runs
	onFlush  func() // what happens on the box while the flusher is asked (a person's up of the target)
	runEnd   chan struct{}
	changed  chan struct{} // closed at the next record write
	records  map[string]string
	upFails  map[string]bool
	labels   map[string][]string
	claims   map[string]*claim
	// localhost: whose localhost the last fork's up asked for ("own", "machine", "" for neither)
	localhost string
	// kind and runtime: the device type and the iOS that the last fork's up named, "" for none
	kind     string
	runtime  string
	log      []string
	slept    []time.Duration
	stores   []appdata.Store
	releases int
	ups      int
	elapsed  atomic.Int64 // how far the handler's clock (Reads.Now) has moved past nowFn, in ns; only the test moves it (onFlush)
	mu       sync.Mutex
	held     bool // the parent's clock is held (a freeze or a frame-step take)
	torn     bool // the hold ended by itself before Release
	panics   bool
	standsIn bool
}

func (w *forkWorld) say(line string) {
	w.mu.Lock()
	defer w.mu.Unlock()
	w.log = append(w.log, line)
}

func (w *forkWorld) Get(_ context.Context, key string) ([]byte, bool, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	doc, ok := w.records[key]
	return []byte(doc), ok, nil
}

func (w *forkWorld) setRecord(device, doc string) {
	w.mu.Lock()
	defer w.mu.Unlock()
	w.records[device] = doc
	if w.changed != nil {
		close(w.changed)
		w.changed = nil
	}
}

func (w *forkWorld) Recover(context.Context) (int, error) {
	w.say("recover")
	return 0, nil
}
func (w *forkWorld) Merge(context.Context, string, []byte, []string, map[string]json.RawMessage) (bool, error) {
	return false, nil
}
func (w *forkWorld) Changed(string) <-chan struct{} {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.changed == nil {
		w.changed = make(chan struct{})
	}
	return w.changed
}

func (w *forkWorld) Hold(_ context.Context, device model.DeviceID, _ time.Duration) (ports.Held, error) {
	if w.holdErr != nil {
		return nil, w.holdErr
	}
	w.say("hold " + string(device))
	return &fakeHeld{w: w}, nil
}

func (w *forkWorld) FlushPrefs(_ context.Context, device model.DeviceID) error {
	w.say("flush " + string(device))
	if w.onFlush != nil {
		w.onFlush()
	}
	return w.flushErr
}

func (w *forkWorld) Clock(context.Context, model.DeviceID) (bool, ports.DeviceClock, error) {
	return w.held, ports.HostClock(), nil
}

func (w *forkWorld) Labels(_ context.Context, device model.DeviceID) ([]string, error) {
	return w.labels[string(device)], nil
}

func (w *forkWorld) Mono() model.MonotonicNS { return model.MonotonicNS(103 * time.Second) }

func (w *forkWorld) RunEnd(_ context.Context, run, session string) (<-chan struct{}, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.runEnd == nil || run != "r-9" || session != "s1" {
		return nil, &ports.ErrForkSource{Why: "run " + run + " is not running"}
	}
	return w.runEnd, nil
}

func (w *forkWorld) down(_ context.Context, c *service.Request) (service.Reply, error) {
	w.say("down " + string(c.Device))
	return service.Reply{}, nil
}

type fakeHeld struct {
	w    *forkWorld
	once sync.Once
}

func (h *fakeHeld) Home() string { return "/proc/1/root/p/Users/runner" }
func (h *fakeHeld) Release() (time.Duration, bool, error) {
	h.once.Do(func() { h.w.say("release"); h.w.releases++ })
	return 60 * time.Millisecond, !h.w.torn, nil
}

// forkSaved is the saved data of a fork: CloneLive and Clear are logged.
type forkSaved struct {
	w *forkWorld
	fakeSaved
}

func (f *forkSaved) CloneLive(_ context.Context, req *ports.LiveClone) (ports.CloneReport, error) {
	if f.w.panics {
		panic("boom")
	}
	f.w.say("clone " + req.Into.Key + " from " + req.Home)
	return ports.CloneReport{Method: "copy", Bytes: 42}, f.w.copyErr
}

func (f *forkSaved) DropStages(context.Context) (int, error) {
	f.w.say("drop stages")
	return 0, nil
}

func (f *forkSaved) DropLostStages(context.Context) (int, error) {
	f.w.say("drop lost stages")
	return 0, nil
}

func (f *forkSaved) Clear(_ context.Context, r ports.StoreRef, _, _ bool) (ports.ClearResult, error) {
	f.w.say("clear " + r.Key)
	return ports.ClearResult{Cleared: true}, nil
}

// claim is one session's claim of a device in the world: run is the run its launch made ("" while under way).
type claim struct {
	id                   agentsession.ID
	run, ends, script, p string
}

// own makes device session id's claim, under way (it holds).
func (w *forkWorld) own(device string, id agentsession.ID) { w.claims[device] = &claim{id: id} }

// heldBy is who holds device (#2017's rule): an a-ID's session, or a claim whose run is still the device's newest. Under w.mu.
func (w *forkWorld) heldBy(device string) agentsession.ID {
	if id, named := agentsession.NamedOwner(device); named {
		return id
	}
	cl := w.claims[device]
	if cl == nil {
		return ""
	}
	if cl.run != "" {
		var doc map[string]any
		if json.Unmarshal([]byte(w.records[device]), &doc) != nil || str(doc, "id") != cl.run {
			return ""
		}
	}
	return cl.id
}

func (w *forkWorld) Owners(device string) []agentsession.ID {
	w.mu.Lock()
	defer w.mu.Unlock()
	if id := w.heldBy(device); id != "" {
		return []agentsession.ID{id}
	}
	return nil
}

// holding is the server's (#2017): an agent session's role for a device; a call of no session holds what no session owns.
func (w *forkWorld) holding(device, caller string) (role, ends string, mine bool) {
	w.mu.Lock()
	defer w.mu.Unlock()
	held := w.heldBy(device)
	if caller == "" {
		return "", "", held == ""
	}
	if string(held) != caller {
		return "", "", false
	}
	if _, named := agentsession.NamedOwner(device); named {
		return "session", agentsession.EndsSession, true
	}
	if cl := w.claims[device]; cl != nil {
		return "started", cl.ends, true
	}
	return "", "", false
}

func (w *forkWorld) claim(caller string, started *agentsession.Started) error {
	w.mu.Lock()
	defer w.mu.Unlock()
	held := w.heldBy(started.Name)
	switch {
	case held != "" && string(held) != caller:
		return agentsession.ErrOwned
	case held != "":
		if started.Parent != "" {
			if cl := w.claims[started.Name]; cl != nil {
				cl.ends, cl.script, cl.p = started.Ends, started.Script, started.Parent
			}
		}
		return nil
	}
	w.claims[started.Name] = &claim{id: agentsession.ID(caller), ends: started.Ends, script: started.Script, p: started.Parent}
	w.log = append(w.log, "claim "+started.Name+" ends "+started.Ends+" run "+started.Script+" parent "+started.Parent)
	return nil
}

func (w *forkWorld) launched(device, caller, run string) error {
	w.mu.Lock()
	defer w.mu.Unlock()
	cl := w.claims[device]
	if cl == nil || string(cl.id) != caller {
		return nil
	}
	if run != "" {
		cl.run = run
		return nil
	}
	if cl.run == "" {
		delete(w.claims, device)
		w.log = append(w.log, "unclaim "+device)
	}
	return nil
}

func (w *forkWorld) AllStarted() map[agentsession.ID][]agentsession.Started {
	w.mu.Lock()
	defer w.mu.Unlock()
	all := map[agentsession.ID][]agentsession.Started{}
	for name, cl := range w.claims {
		if _, named := agentsession.NamedOwner(name); !named && w.heldBy(name) == cl.id {
			all[cl.id] = append(all[cl.id], agentsession.Started{Name: name, Ends: cl.ends, Run: cl.run, Script: cl.script, Parent: cl.p})
		}
	}
	return all
}

// custody gives c the world's custody, as serveCall gives the server's.
func (w *forkWorld) custody(c *service.Request) *service.Request {
	c.SetCustody(w.holding, w.claim, w.launched, nil)
	return c
}

func (w *forkWorld) up(_ context.Context, c *service.Request) (service.Reply, error) {
	w.mu.Lock()
	claimed := c.Session == "" || string(w.heldBy(string(c.Device))) == c.Session
	w.mu.Unlock()
	if !claimed {
		w.say("up " + string(c.Device) + " UNOWNED")
	} else {
		w.say("up " + string(c.Device))
	}
	if w.upFails[string(c.Device)] {
		return service.Reply{Err: &wire.Error{Code: "busy", Message: "slots"}}, nil
	}
	w.mu.Lock()
	w.ups++
	run := "up-" + strconv.Itoa(w.ups)
	w.records[string(c.Device)] = `{"state":"ready","id":"` + run + `"}`
	if args, ok := typedArgs[schema.UpArgs](c.Args); ok && args.Minutes != nil {
		w.log = append(w.log, "minutes "+strconv.FormatInt(*args.Minutes, 10))
	}
	args, ok := typedArgs[schema.UpArgs](c.Args)
	w.localhost, w.standsIn = localhostOf(args), c.StandsIn
	if w.kind, w.runtime = "", ""; ok {
		w.kind, w.runtime = deref(args.DeviceType), deref(args.Runtime)
	}
	if ok && (args.InstantNavigation != nil || args.Variant != nil) {
		w.log = append(w.log, "launch options")
	}
	w.mu.Unlock()
	_ = c.Launched(string(c.Device), run) // up settles its session's claim with the run it made (#2017)
	return service.Reply{Result: json.RawMessage(`{"ok":true,"up_s":4.5}`)}, nil
}

func newForkWorld() *forkWorld {
	return &forkWorld{
		records:  map[string]string{"a-s1": `{"state":"ready","app":{"name":"wiki","bundle_id":"org.w.wiki"}}`},
		flushErr: errors.New("no preferences flusher in this device"),
		claims:   map[string]*claim{},
		upFails:  map[string]bool{},
		labels:   map[string][]string{"a-s1": {"Home", "Search", "10:19", "Explore", "Places", "Saved"}},
	}
}

func (w *forkWorld) handler(t *testing.T) *Fork {
	t.Helper()
	return &Fork{Source: w, Saved: &forkSaved{w: w, fakeSaved: fakeSaved{stores: w.stores}}, Up: w.up, Down: w.down,
		DecodeDown: func(raw json.RawMessage) (service.Args, error) { return decoded(t, "down", string(raw)), nil }, Records: w, DecodeUp: func(raw json.RawMessage) (service.Args, error) { return decoded(t, "up", string(raw)), nil },
		Owners: func(context.Context) SessionOwners { return w },
		Sleep: func(_ context.Context, d time.Duration) error {
			w.slept = append(w.slept, d)
			w.say("wait")
			return nil
		},
		Reads: w.reads()}
}

// reads is the handler's Reads with its clock on w.elapsed: host time passes only when the test says so, never with the box's load.
func (w *forkWorld) reads() Reads {
	r := savedReads()
	r.Now = func() time.Time { return nowFn().Add(time.Duration(w.elapsed.Load())) }
	return r
}

func (w *forkWorld) call(t *testing.T, args string) (service.Reply, map[string]any) {
	t.Helper()
	var out statusOut
	c := memberCall(t, "fork", args, "", &out, wire.OutputJSON)
	c.Device, c.Session, c.RunOwnerOnly = "a-s1", "s1", true
	reply, err := w.handler(t).Handle(t.Context(), w.custody(c))
	if err != nil {
		t.Fatal(err)
	}
	return reply, jsonOut(t, &out)
}

// The order is the custody rule: the preferences wait, then the fork is claimed by the caller's session (after the wait, so a core
// that ends in it leaves no claim: REVIEW-2028b H1) before the parent is held, then the parent is held
// and copied, the hold released, and only then the fork started (a run's with its own time limit). The default name drops the
// parent's a- (a-s1-f1 would be session s1-f1's a-ID).
func TestForkClaimsAfterThePrefsWaitBeforeItHoldsTheParent(t *testing.T) {
	t.Parallel()
	w := newForkWorld()
	w.labels["s1-f1"] = []string{"Home", "Search", "10:20", "Explore", "Places"}
	w.runEnd = make(chan struct{})
	reply, obj := w.call(t, `{"ends":"run","for_run":"r-9"}`)
	if reply.Code != 0 || obj["ok"] != true || obj["device"] != "s1-f1" || obj["paused_ms"] != 60.0 || obj["waited_ms"] != 7150.0 {
		t.Fatalf("%+v %v", reply, obj)
	}
	want := []string{"flush a-s1", "wait", "claim s1-f1 ends run run r-9 parent a-s1", "hold a-s1", "clone s1-f1 from /proc/1/root/p/Users/runner", "release", "up s1-f1", "minutes 11"}
	if !slices.Equal(w.log, want) {
		t.Fatalf("log %q, want %q", w.log, want)
	}
	landed := obj["devices"].([]any)[0].(map[string]any)["landed"].(map[string]any) //nolint:forcetypeassert // the reply's shape
	if landed["matches_parent"] != true || len(landed["missing"].([]any)) != 1 {    //nolint:forcetypeassert // the reply's shape
		t.Fatalf("landed %v: 4 of 5 non-clock labels show", landed)
	}
	if _, missing := obj["recent_writes_may_be_missing"]; missing {
		t.Fatal("a live clock waited for the tick: nothing is missing")
	}
}

// A fork is a fresh up of the app: launch options that hold for one launch stay with the parent, so the fork of a device started with
// --instant-navigation slides.
func TestAForkDoesNotInheritInstantNavigation(t *testing.T) {
	t.Parallel()
	w := newForkWorld()
	w.records["a-s1"] = strings.Replace(w.records["a-s1"], `{`, `{"variant":"lean+instantnav",`, 1)
	if reply, obj := w.call(t, `{}`); reply.Code != 0 || obj["ok"] != true || !slices.Contains(w.log, "up s1-f1") || slices.Contains(w.log, "launch options") {
		t.Fatalf("%+v %v log %q", reply, obj, w.log)
	}
}

// Whose localhost the app has is no matter of taste: the copy of an app that somebody does not trust has the wall of its parent.
func TestAForkHasTheLocalhostOfItsParent(t *testing.T) {
	t.Parallel()
	for variant, want := range map[string]string{"lean+ownlocalhost": "own", "lean+machinelocalhost": "machine", "lean": ""} {
		w := newForkWorld()
		w.records["a-s1"] = strings.Replace(w.records["a-s1"], `{`, `{"variant":"`+variant+`",`, 1)
		if reply, obj := w.call(t, `{}`); reply.Code != 0 || obj["ok"] != true || w.localhost != want || !w.standsIn {
			t.Errorf("%s: whose localhost the fork asked for: %q, as a fork %v (%+v %v)", variant, w.localhost, w.standsIn, reply, obj)
		}
	}
}

// The copied data belongs to a screen: the copy of an iPad is an iPad. A device that named no type has a fork that names none, which
// may take a phone that is ready.
func TestAForkIsADeviceOfItsParentsType(t *testing.T) {
	t.Parallel()
	for variant, want := range map[string]string{"lean+devicetype.ipad-a16": "ipad-a16", "devicetype.iphone-17-pro-max+lean+ownlocalhost": "iphone-17-pro-max", "lean": ""} {
		w := newForkWorld()
		w.records["a-s1"] = strings.Replace(w.records["a-s1"], `{`, `{"variant":"`+variant+`",`, 1)
		if reply, obj := w.call(t, `{}`); reply.Code != 0 || obj["ok"] != true || w.kind != want {
			t.Errorf("%s: the fork is a %q (%+v %v)", variant, w.kind, reply, obj)
		}
	}
}

// The copied data was written by an iOS: the copy of a phone on another iOS than the default runs that one too. One on the default iOS
// has a fork that names none. A type that needs the newer iOS (one that folds) was refused on the default one.
func TestAForkRunsTheIOSOfItsParent(t *testing.T) {
	t.Parallel()
	for variant, want := range map[string]string{
		"runtime.ios-27.2-24B8117-arm64":                                  "ios-27.2-24B8117-arm64",
		"lean+devicetype.iphone-17-pro+runtime.ios-27.2-24B8117-arm64":    "ios-27.2-24B8117-arm64",
		"lean+devicetype.iphone-duo+runtime.ios-27.2-duo-24B91016s-arm64": "ios-27.2-duo-24B91016s-arm64",
		"lean":                      "",
		"lean+devicetype.iphone-17": "",
	} {
		w := newForkWorld()
		w.records["a-s1"] = strings.Replace(w.records["a-s1"], `{`, `{"variant":"`+variant+`",`, 1)
		if reply, obj := w.call(t, `{}`); reply.Code != 0 || obj["ok"] != true || w.runtime != want {
			t.Errorf("%s: the fork runs %q (%+v %v)", variant, w.runtime, reply, obj)
		}
	}
}

// localhostOf is whose localhost the words of an up ask for: "own", "machine", or "" for neither.
func localhostOf(args *schema.UpArgs) string {
	switch {
	case args == nil:
		return ""
	case isSet(args.OwnLocalhost):
		return "own"
	case isSet(args.MachineLocalhost):
		return "machine"
	}
	return ""
}

func TestForkReleasesTheParentOnEveryFailedCopy(t *testing.T) {
	t.Parallel()
	for name, spoil := range map[string]func(*forkWorld){
		"error": func(w *forkWorld) {
			w.copyErr = &ports.SavedError{Kind: "too-big", Message: "the home is over the limit"}
		},
		"panic": func(w *forkWorld) { w.panics = true },
		"torn":  func(w *forkWorld) { w.torn = true },
	} {
		w := newForkWorld()
		spoil(w)
		reply, obj := w.call(t, `{}`)
		if reply.Code == 0 || obj["ok"] != false || w.releases != 1 {
			t.Fatalf("%s: %+v %v releases %d", name, reply, obj, w.releases)
		}
		// only a torn copy was published (and is dropped); a failed clone made nothing, so nothing is cleared
		if slices.Contains(w.log, "clear s1-f1") != (name == "torn") || !slices.Contains(w.log, "unclaim s1-f1") ||
			slices.ContainsFunc(w.log, func(l string) bool { return strings.HasPrefix(l, "up") }) {
			t.Fatalf("%s: a store was cleared that this call did not publish, the claim stayed, or a fork started: %q", name, w.log)
		}
	}
}

func TestForkOfAHeldClockCopiesAtOnceAndSaysSo(t *testing.T) {
	t.Parallel()
	w := newForkWorld()
	w.held = true
	w.onFlush = func() { time.Sleep(2 * time.Millisecond) } // real time passing (a loaded box) is not the handler's clock (12-07 flake)
	_, obj := w.call(t, `{}`)
	if obj["recent_writes_may_be_missing"] != true || obj["waited_ms"] != 0.0 || len(w.slept) != 0 {
		t.Fatalf("%v slept %v", obj, w.slept)
	}
	w = newForkWorld()
	_, obj = w.call(t, `{"wait":0}`)
	if obj["recent_writes_may_be_missing"] != true || obj["waited_ms"] != 0.0 {
		t.Fatalf("wait 0: %v", obj)
	}
}

// A fork whose up fails is no device: its seeded store and its claim go, and the reply is the up's own class.
func TestAForkThatDidNotStartLeavesNothing(t *testing.T) {
	t.Parallel()
	w := newForkWorld()
	w.upFails["s1-f1"] = true
	if reply, obj := w.call(t, `{}`); reply.Code == 0 || obj["ok"] != false || obj["error"] != "busy" {
		t.Fatalf("no fork started, yet %v (want up's own class)", obj)
	}
	if !slices.Contains(w.log, "clear s1-f1") || !slices.Contains(w.log, "unclaim s1-f1") || w.Owners("s1-f1") != nil {
		t.Fatalf("log %q", w.log)
	}
}

func TestForkName(t *testing.T) {
	t.Parallel()
	w := newForkWorld()
	w.records["s1-f1"] = `{"state":"ready"}`            // live: skipped
	w.own("s1-f2", "other")                             // another session's: skipped
	w.records["phone-name-long1"] = `{"state":"ready"}` // a 16-character parent
	w.own("s1-f3", "s1")                                // the caller's own stopped fork, with data: skipped, never cleared
	w.own("kept", "other")
	w.records["pl4"] = `{"state":"starting","id":"person-up"}` // a person's device mid-up (REVIEW-2028b G5)
	w.stores = []appdata.Store{{Key: dataKey("s1-f3"), Bundle: "org.w.wiki", Saved: true}, {Key: dataKey("mine"), Bundle: "org.w.wiki", Saved: true},
		{Key: dataKey("s1-f4"), Bundle: "org.other", Saved: true}}
	h := w.handler(t)
	c := w.custody(&service.Request{Caller: service.Caller{Session: "s1", RunOwnerOnly: true}})
	for _, tc := range []struct {
		parent, name, want, kind, refused string
	}{
		{parent: "a-s1", want: "s1-f4"}, // another app's data does not count
		{parent: "phone-name-long1", want: "phone-name-l-f1"},
		{parent: "a-s1", name: "b", want: "b"},
		{parent: "a-s1", name: "s1-f1", kind: "busy", refused: "starting or running"},
		{parent: "a-s1", name: "pl4", kind: "busy", refused: "starting or running"},
		{parent: "a-s1", name: "mine", kind: "usage", refused: "never replaces"},
		{parent: "a-s1", name: "kept", kind: "permission", refused: "another agent session"},
	} {
		got, kind, refused, release := h.forkName(t.Context(), c, tc.parent, "org.w.wiki", tc.name)
		release()
		if got != tc.want || kind != tc.kind || !strings.Contains(refused, tc.refused) || (tc.refused != "" && refused == "") {
			t.Errorf("forkName(%q, %q) = %q %q %q, want %q %q %q", tc.parent, tc.name, got, kind, refused, tc.want, tc.kind, tc.refused)
		}
	}
	if slices.ContainsFunc(w.log, func(l string) bool { return strings.HasPrefix(l, "clear") }) {
		t.Fatalf("naming a fork cleared a store: %q", w.log)
	}
}

func TestForkRefusals(t *testing.T) {
	t.Parallel()
	for args, want := range map[string]string{
		`{"ends":"run"}`:               "usage",       // a run's fork names its run
		`{"url":"myapp://x"}`:          "unsupported", // no OpenURL on this core
		`{"name":"a-s1"}`:              "usage",
		`{"name":"auto"}`:              "usage", // the default device's data
		`{"name":"default"}`:           "usage",
		`{"name":"x.y"}`:               "usage", // the grammar, before anything is held (F6)
		`{"name":"a-s2"}`:              "usage", // another session's a-ID
		`{"name":"seventeen-chars-x"}`: "usage",
	} {
		w := newForkWorld()
		reply, obj := w.call(t, args)
		if reply.Code == 0 || obj["error"] != want || len(w.log) != 0 {
			t.Errorf("%s: %+v %v log %q", args, reply, obj, w.log)
		}
	}
	w := newForkWorld()
	w.records["a-s1"] = `{"state":"ready","app":{}}`
	if _, obj := w.call(t, `{}`); obj["error"] != "no-session" {
		t.Errorf("a record with no app: %v", obj)
	}
	w = newForkWorld()
	w.holdErr = &ports.ErrForkSource{Why: "no launch unit"}
	if _, obj := w.call(t, `{}`); obj["error"] != "no-session" || !strings.Contains(obj["message"].(string), "no launch unit") { //nolint:forcetypeassert // the reply's shape
		t.Errorf("a parent that cannot be held: %v", obj)
	}
	w = newForkWorld()
	w.own("s1-f1", "other")
	if _, obj := w.call(t, `{"name":"s1-f1"}`); obj["error"] != "permission" || len(w.log) != 0 {
		t.Errorf("a fork onto another session's device: %v log %q", obj, w.log)
	}
}

// A claim another session wins between the name check and the claim is refused before the parent is held: nothing is held,
// copied or cleared; the preferences wait came first (REVIEW-2028b H1).
func TestForkClaimRaceRefusesBeforeTheHold(t *testing.T) {
	t.Parallel()
	w := newForkWorld()
	var out statusOut
	c := memberCall(t, "fork", `{"name":"s1-f1"}`, "", &out, wire.OutputJSON)
	c.Device, c.Session, c.RunOwnerOnly = "a-s1", "s1", true
	c.SetCustody(w.holding, func(string, *agentsession.Started) error { return agentsession.ErrOwned }, w.launched, nil)
	if _, err := w.handler(t).Handle(t.Context(), c); err != nil || jsonOut(t, &out)["error"] != "permission" || !slices.Equal(w.log, []string{"flush a-s1", "wait"}) {
		t.Errorf("%v %s %q", err, out.String(), w.log)
	}
}

// SEC-2028 F3: an agent session forks only its own devices (its a-ID, or one its runs started). A person's device, or one no
// session owns, is refused before anything is read or held; a plain shell (no session) forks any device of the account.
func TestAnAgentForksOnlyItsOwnDevices(t *testing.T) {
	t.Parallel()
	w := newForkWorld()
	w.records["pdev"] = w.records["a-s1"]
	var out statusOut
	c := memberCall(t, "fork", `{"wait":0}`, "", &out, wire.OutputJSON)
	c.Device, c.Session, c.RunOwnerOnly = "pdev", "s1", true
	if _, err := w.handler(t).Handle(t.Context(), w.custody(c)); err != nil || jsonOut(t, &out)["error"] != "permission" || len(w.log) != 0 {
		t.Fatalf("an agent forked a device that is not its session's: %v %s %q", err, out.String(), w.log)
	}
	w.own("s1-f1", "s1") // a device the session's run started: its own
	w.records["s1-f1"] = w.records["a-s1"]
	out = statusOut{}
	c = memberCall(t, "fork", `{"wait":0}`, "", &out, wire.OutputJSON)
	c.Device, c.Session, c.RunOwnerOnly = "s1-f1", "s1", true
	if _, err := w.handler(t).Handle(t.Context(), w.custody(c)); err != nil || jsonOut(t, &out)["ok"] != true {
		t.Fatalf("a fork of the session's own fork: %v %s", err, out.String())
	}
	w = newForkWorld()
	w.records["pdev"] = w.records["a-s1"]
	out = statusOut{}
	c = memberCall(t, "fork", `{"wait":0}`, "", &out, wire.OutputJSON)
	c.Device = "pdev" // a shell: no session
	if _, err := w.handler(t).Handle(t.Context(), c); err != nil || jsonOut(t, &out)["ok"] != true || jsonOut(t, &out)["device"] != "pdev-f1" {
		t.Fatalf("a person's fork of their own device: %v %s", err, out.String())
	}
}

// --url opens the deep link on each fork through the lent open-url, as the caller's own call on the fork, then compares.
func TestForkOpensTheDeepLinkOnTheFork(t *testing.T) {
	t.Parallel()
	w := newForkWorld()
	w.labels["s1-f1"] = w.labels["a-s1"]
	var opened []string
	h := w.handler(t)
	h.OpenURL = func(_ context.Context, c *service.Request, device, url string) error {
		opened = append(opened, device+" "+url+" "+string(c.Device))
		return nil
	}
	var out statusOut
	c := memberCall(t, "fork", `{"url":"wiki://saved"}`, "", &out, wire.OutputJSON)
	c.Device, c.Session = "a-s1", "s1"
	if _, err := h.Handle(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	obj := jsonOut(t, &out)
	landed := obj["devices"].([]any)[0].(map[string]any)["landed"].(map[string]any) //nolint:forcetypeassert // the reply's shape
	if !slices.Equal(opened, []string{"s1-f1 wiki://saved a-s1"}) || landed["on"] != "url" || landed["matches_parent"] != true {
		t.Fatalf("opened %q landed %v", opened, landed)
	}
	decode := service.ArgsDecoder(func(raw json.RawMessage) (service.Args, error) {
		return decoded(t, "device open-url", string(raw)), nil
	})
	var seen *service.Request
	refuse := func(_ context.Context, sub *service.Request) (service.Reply, error) {
		seen = sub
		return service.Reply{Err: &wire.Error{Code: "unsupported", Message: "no app claims the scheme wiki"}}, nil
	}
	if err := openLent(t.Context(), c, refuse, decode, "s1-f1", "wiki://saved"); err == nil || !strings.Contains(err.Error(), "scheme wiki") {
		t.Fatalf("a refused open-url: %v", err)
	}
	if seen == nil {
		t.Fatal("the lent open-url was not called")
	}
	if seen.Device != "s1-f1" || seen.Verb != "device open-url" || seen.Stdout == c.Stdout || seen.Session != "s1" {
		t.Fatalf("the lent call: %+v", seen)
	}
	if err := openLent(t.Context(), c, nil, decode, "s1-f1", "wiki://saved"); err == nil {
		t.Fatal("no lent open-url opened a link")
	}
}

// SEC-2028 F1: a fork never clears or replaces a device's saved data. A default name skips a store that holds the app's data, even
// the caller's own stopped fork's; a named fork onto such a store is refused before the parent is held.
func TestForkNeverTouchesAStoreThatHoldsData(t *testing.T) {
	t.Parallel()
	w := newForkWorld()
	w.own("s1-f1", "s1")
	w.stores = []appdata.Store{{Key: dataKey("s1-f1"), Bundle: "org.w.wiki", Saved: true}}
	if _, obj := w.call(t, `{}`); obj["device"] != "s1-f2" || slices.Contains(w.log, "clear s1-f1") {
		t.Fatalf("%v log %q", obj, w.log)
	}
	w = newForkWorld()
	w.stores = []appdata.Store{{Key: dataKey("pvic"), Bundle: "org.w.wiki", Saved: true}}
	if reply, obj := w.call(t, `{"name":"pvic"}`); reply.Code == 0 || obj["error"] != "usage" || len(w.log) != 0 {
		t.Fatalf("a named fork onto a store with data: %v log %q", obj, w.log)
	}
}

// A run's forks are the core's to stop when the run ends; a fork that names a run that is not running is refused before anything.
func TestForkOfARunIsDownedWhenTheRunEnds(t *testing.T) {
	t.Parallel()
	w := newForkWorld()
	w.runEnd = make(chan struct{})
	if _, obj := w.call(t, `{"ends":"run","for_run":"r-9"}`); obj["ok"] != true {
		t.Fatalf("%v", obj)
	}
	if slices.Contains(w.log, "down s1-f1") {
		t.Fatal("downed before the run ended")
	}
	close(w.runEnd)
	deadline := time.Now().Add(5 * time.Second)
	for {
		w.mu.Lock()
		done := slices.Contains(w.log, "down s1-f1")
		w.mu.Unlock()
		if done {
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("not downed at the run's end: %q", w.log)
		}
		time.Sleep(10 * time.Millisecond)
	}
	w = newForkWorld()
	if reply, obj := w.call(t, `{"ends":"run","for_run":"r-gone"}`); reply.Code == 0 || obj["error"] != "usage" || len(w.log) != 0 {
		t.Fatalf("a fork of a run that is not running: %v log %q", obj, w.log)
	}
}

// SEC-2028 F7: the run's end downs the up this call made, not a later device that took the name.
func TestTheRunEndDownsOnlyItsOwnUp(t *testing.T) {
	t.Parallel()
	w := newForkWorld()
	h := w.handler(t)
	c := &service.Request{} // a script outside any session: no claim to check, only the up itself
	ended := make(chan struct{})
	close(ended)
	w.setRecord("s1-f1", `{"state":"ready","id":"later"}`) // the run's fork was downed and the name taken by another up
	h.downAtRunEnd(t.Context(), c, ended, "s1-f1", "up-1")
	if slices.Contains(w.log, "down s1-f1") {
		t.Fatalf("the run's end downed a later device of the name: %q", w.log)
	}
	w.setRecord("s1-f1", `{"state":"ended","id":"up-1"}`)
	h.downAtRunEnd(t.Context(), c, ended, "s1-f1", "up-1")
	if slices.Contains(w.log, "down s1-f1") {
		t.Fatalf("an ended fork was downed again: %q", w.log)
	}
	// a fork still starting when the run ended (its core ended during the up) is downed once it is ready
	w.setRecord("s1-f1", `{"state":"starting","id":"up-1"}`)
	done := make(chan struct{})
	go func() { h.downAtRunEnd(t.Context(), c, ended, "s1-f1", "up-1"); close(done) }()
	waitChanged(t, w)
	w.setRecord("s1-f1", `{"state":"ready","id":"up-1"}`)
	<-done
	if !slices.Contains(w.log, "down s1-f1") {
		t.Fatalf("the run's own fork was not downed: %q", w.log)
	}
}

// waitChanged waits until a reader took the world's change channel (downAtRunEnd is waiting on it).
func waitChanged(t *testing.T, w *forkWorld) {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for {
		w.mu.Lock()
		taken := w.changed != nil
		w.mu.Unlock()
		if taken {
			return
		}
		if time.Now().After(deadline) {
			t.Fatal("nothing waited for the record")
		}
		time.Sleep(5 * time.Millisecond)
	}
}

// SEC-2028 F2/F4: a core that starts thaws what a hold of an earlier core left frozen, removes half-made copies, downs each
// session's run fork whose run has ended, and watches the run of one whose run still runs. A session's fork is the keeper's.
func TestAtStartEndsWhatAnEndedCoreLeft(t *testing.T) {
	t.Parallel()
	w := newForkWorld()
	w.runEnd = make(chan struct{})
	for name, cl := range map[string]*claim{"s1-old": {run: "u1", script: "r-gone"}, "s1-live": {run: "u2", script: "r-9"},
		"s1-keep": {run: "u3"}, "s1-late": {run: "u4", script: "r-gone"}, "phone": {run: "u5", script: "r-gone"}} {
		cl.id, cl.ends = "s1", agentsession.EndsRun
		if name == "s1-keep" {
			cl.ends = agentsession.EndsSession
		}
		w.claims[name] = cl
	}
	w.records["s1-late"] = `{"state":"starting","id":"u4"}` // its up was under way when the core ended
	w.records["s1-old"] = `{"state":"ready","id":"u1"}`
	w.records["s1-live"] = `{"state":"ready","id":"u2"}`
	w.records["s1-keep"] = `{"state":"ready","id":"u3"}`
	w.records["phone"] = `{"state":"ready","id":"person-up"}` // a person's up took the name of an old run fork (REVIEW-2028b G2)
	h := w.handler(t)
	h.AtStart(t.Context())
	waitFor(t, w, "down s1-old")
	if !slices.Equal(w.log[:2], []string{"recover", "drop stages"}) || slices.Contains(w.log, "down s1-live") || slices.Contains(w.log, "down s1-keep") {
		t.Fatalf("log %q", w.log)
	}
	waitChanged(t, w)
	w.setRecord("s1-late", `{"state":"ready","id":"u4"}`)
	waitFor(t, w, "down s1-late")
	close(w.runEnd)
	waitFor(t, w, "down s1-live")
	if slices.Contains(w.log, "down s1-keep") {
		t.Fatalf("a session's fork was downed at start: %q", w.log)
	}
	if slices.Contains(w.log, "down phone") {
		t.Fatalf("a person's device under an old run fork's name was downed: %q", w.log)
	}
}

// The look for copies nothing wrote down reads every device's folder: it waits for the core's first up and some minutes more. An up
// that failed, and one that was refused (which answers without an error, as Up.Handle does), are none.
func TestTheLookForLostCopiesWaitsForTheFirstUp(t *testing.T) {
	t.Parallel()
	w := newForkWorld()
	failed := errors.New("the core ends")
	reads := w.reads()
	refused := reads.refuseLaunch(&service.Request{}, "up", time.Now(), cliFail("no-room", "no room for another device", nil))
	if refused.Code == 0 {
		t.Fatalf("a refused up answered with exit code 0: %+v", refused)
	}
	reply, answer := service.Reply{}, failed
	verbs := []service.Native{{Name: "down"}, {Name: "up", Handle: func(context.Context, *service.Request) (service.Reply, error) {
		return reply, answer
	}}}
	h := w.handler(t)
	h.FirstUp = firstUp(verbs)
	h.AtStart(t.Context())
	up := func() {
		t.Helper()
		if _, err := verbs[1].Handle(t.Context(), &service.Request{}); !errors.Is(err, answer) {
			t.Fatal(err)
		}
	}
	up()
	reply, answer = refused, nil
	up()
	time.Sleep(50 * time.Millisecond)
	w.mu.Lock()
	early := slices.Contains(w.log, "wait") || slices.Contains(w.log, "drop lost stages")
	w.mu.Unlock()
	if early {
		t.Fatal("the look began before a device was up")
	}
	reply = service.Reply{}
	up()
	up() // a second up closes nothing again
	waitFor(t, w, "drop lost stages")
	if !slices.Equal(w.slept, []time.Duration{lookAfter}) {
		t.Fatalf("the look waited %v after the first up", w.slept)
	}
}

// The family tells its fork of its own up: after the first good answer, and the wait, the look runs.
func TestTheFamilysFirstUpBeginsTheLookForLostCopies(t *testing.T) {
	t.Setenv("FROSTLINE_STATE", t.TempDir()) // not the sessions of the account that runs the test: an agent may be at work there
	synctest.Test(t, func(t *testing.T) {
		w := newForkWorld()
		ctx, end := context.WithCancel(t.Context())
		defer end()
		started := &launcherStub{Runtime: &fake.Runtime{}, started: ports.Launch{Done: ports.Report{"ok": json.RawMessage(`true`),
			"already": json.RawMessage(`true`), "state": json.RawMessage(`"ready"`)}}}
		reads := w.reads()
		family := (&Deps{Reads: &reads, Store: &fakeStore{}, Down: &Down{}, Lent: &service.Lent{}, Host: &RuntimeReads{}, Record: &Record{},
			Runtime: started, Fork: w, Saved: &forkSaved{w: w, fakeSaved: fakeSaved{stores: w.stores}}}).Family()
		family.Start(ctx)
		looked := func() bool {
			synctest.Wait()
			w.mu.Lock()
			defer w.mu.Unlock()
			return slices.Contains(w.log, "drop lost stages")
		}
		time.Sleep(2 * lookAfter)
		if looked() {
			t.Fatal("the look began before a device was up")
		}
		i := slices.IndexFunc(family.Verbs, func(v service.Native) bool { return v.Name == "up" })
		var out statusOut
		if reply, err := family.Verbs[i].Handle(ctx, memberCall(t, "up", `{"app":"Demo"}`, "", &out, wire.OutputJSON)); err != nil || reply.Code != 0 {
			t.Fatalf("up answered %+v, %v: %s", reply, err, out.String())
		}
		time.Sleep(lookAfter - time.Second)
		if looked() {
			t.Fatal("the look began at once")
		}
		time.Sleep(2 * time.Second)
		if !looked() {
			t.Fatal("no look after the family's first up")
		}
	})
}

func waitFor(t *testing.T, w *forkWorld, line string) {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for {
		w.mu.Lock()
		done := slices.Contains(w.log, line)
		w.mu.Unlock()
		if done {
			return
		}
		if time.Now().After(deadline) {
			t.Fatalf("no %q: %q", line, w.log)
		}
		time.Sleep(10 * time.Millisecond)
	}
}

// A store that gained data after the name check (a concurrent fork or up published it) is refused by the clone itself, and the
// refusal clears nothing: only a store this call published is ever dropped.
func TestACloneRefusedForDataClearsNothing(t *testing.T) {
	t.Parallel()
	w := newForkWorld()
	w.copyErr = &ports.SavedError{Kind: "usage", Message: "the fork's device already keeps data for this app"}
	if reply, obj := w.call(t, `{"name":"late"}`); reply.Code == 0 || obj["error"] != "usage" {
		t.Fatalf("%v", obj)
	}
	if slices.ContainsFunc(w.log, func(l string) bool { return strings.HasPrefix(l, "clear") }) || !slices.Contains(w.log, "unclaim late") {
		t.Fatalf("a refused clone cleared a store, or kept its claim: %q", w.log)
	}
}

// REVIEW-2028b H1: the fork claims its name only after the preferences wait, so a call that ends in the wait (a core that ends,
// a caller that gave up) leaves no claim on the name and holds nothing.
func TestAForkThatEndsInThePrefsWaitLeavesNoClaim(t *testing.T) {
	t.Parallel()
	w := newForkWorld()
	h := w.handler(t)
	h.Sleep = func(context.Context, time.Duration) error { w.say("wait"); return context.Canceled }
	var out statusOut
	c := memberCall(t, "fork", `{"name":"s1-f1"}`, "", &out, wire.OutputJSON)
	c.Device, c.Session, c.RunOwnerOnly = "a-s1", "s1", true
	if _, err := h.Handle(t.Context(), w.custody(c)); err == nil {
		t.Fatalf("a wait that ended answered: %s", out.String())
	}
	if !slices.Equal(w.log, []string{"flush a-s1", "wait"}) || w.claims["s1-f1"] != nil {
		t.Fatalf("a fork that ended in its wait claimed or held: %q %v", w.log, w.claims)
	}
}

// #2034 in the fork: the parent's flusher writes its preferences before the claim and the hold, and the copy goes at once, both when
// it wrote them and when it had nothing to write (no preference changed since cfprefsd started). Its answer is not proof (a device
// process can make it), so the fork still says recent writes may be missing (REVIEW-2028b N2). A flusher that cannot be asked falls
// back to the tick wait, and the time the flush took counts in waited_ms; a wait the caller gave is honoured without a flush.
func TestForkFlushesTheParentsPreferencesFirst(t *testing.T) {
	t.Parallel()
	for name, answer := range map[string]error{"written": nil, "nothing to write": ports.ErrPrefsNotWritten} {
		w := newForkWorld()
		w.flushErr = answer
		reply, obj := w.call(t, `{}`)
		if reply.Code != 0 || obj["ok"] != true || len(w.slept) != 0 || obj["waited_ms"] != 0.0 {
			t.Fatalf("%s: %+v %v slept %v", name, reply, obj, w.slept)
		}
		if obj["recent_writes_may_be_missing"] != true {
			t.Fatalf("%s: a flusher's answer was taken as proof: %v", name, obj)
		}
		if want := []string{"flush a-s1", "claim s1-f1 ends session run  parent a-s1", "hold a-s1"}; !slices.Equal(w.log[:3], want) {
			t.Fatalf("%s: log %q, want it to start %q", name, w.log, want)
		}
	}
	w := newForkWorld() // a flusher that took 30 ms and could not say: the tick wait, after it
	w.onFlush = func() { w.elapsed.Add(int64(30 * time.Millisecond)) }
	_, obj := w.call(t, `{}`)
	if obj["waited_ms"] != 7150.0+30 || obj["recent_writes_may_be_missing"] != nil {
		t.Fatalf("a flush that fell back: %v", obj)
	}
	w = newForkWorld()
	w.flushErr = nil
	_, obj = w.call(t, `{"wait":4}`)
	if w.log[0] == "flush a-s1" || obj["waited_ms"] != 4000.0 || len(w.slept) != 1 {
		t.Fatalf("a given wait: %v log %q", obj, w.log)
	}
}

// REVIEW-2028b N3: the name lock does not stop a person's up of the target during the preferences wait, so the target is checked
// again right before the claim: a device that started meanwhile answers busy, and nothing is claimed or held.
func TestATargetThatStartsDuringTheWaitIsBusy(t *testing.T) {
	t.Parallel()
	w := newForkWorld()
	w.onFlush = func() { w.setRecord("s1-f1", `{"state":"starting","app":{"name":"wiki","bundle_id":"org.w.wiki"}}`) }
	_, obj := w.call(t, `{"name":"s1-f1"}`)
	if obj["error"] != "busy" || w.claims["s1-f1"] != nil || slices.ContainsFunc(w.log, func(l string) bool { return strings.HasPrefix(l, "hold") }) {
		t.Fatalf("a target that started in the wait: %v claims %v log %q", obj, w.claims, w.log)
	}
}

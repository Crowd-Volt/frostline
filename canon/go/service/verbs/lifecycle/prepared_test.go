package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"maps"
	"reflect"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"testing/synctest"
	"time"

	"frostline/api/wire"
	"frostline/domain/appdata"
	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// prepWorld is a device's prepared devices without a box: the session store, the host's listings and marks, the freezer, the
// saved stores and the lent fork and down, with every step written to one log.
type prepWorld struct {
	Store
	getErr  error // what the next reads of one record fail with
	docs    map[string]map[string]any
	owners  map[string]string // device -> its owner record (none: unowned)
	live    ports.HomeListing
	seeds   map[string]ports.HomeListing // store key -> its home
	marks   map[string]string
	changed chan struct{} // closed at the next put (SessionsChanged)
	onDown  func()        // runs before a down ends its session
	onList  func()        // runs after a read of every record
	onThaw  func()        // runs as a device is resumed
	forkErr wire.Code     // a fork's refusal ("" forks)
	onFork  func()        // runs as a fork ends (a down of its device meanwhile)
	stores  []appdata.Store
	saves   []string
	log     []string
	downs   int // the downs that stop nothing (a supervisor that does not end)
	mu      sync.Mutex
}

func newPrepWorld() *prepWorld {
	return &prepWorld{docs: map[string]map[string]any{}, live: liveHome(), seeds: map[string]ports.HomeListing{}, marks: map[string]string{},
		changed: make(chan struct{})}
}

func liveHome() ports.HomeListing {
	return ports.HomeListing{"Documents": {Kind: ports.HomeDir}, "Documents/a.txt": {Kind: ports.HomeFile, Size: 10, MtimeNS: 5}}
}

func (w *prepWorld) say(line string) {
	w.mu.Lock()
	defer w.mu.Unlock()
	w.log = append(w.log, line)
}

func (w *prepWorld) said() []string {
	w.mu.Lock()
	defer w.mu.Unlock()
	return slices.Clone(w.log)
}

func (w *prepWorld) put(key string, doc map[string]any) {
	w.mu.Lock()
	defer w.mu.Unlock()
	w.docs[key] = doc
	close(w.changed)
	w.changed = make(chan struct{})
}

func (w *prepWorld) id(key string) string {
	w.mu.Lock()
	defer w.mu.Unlock()
	id, _ := w.docs[key]["id"].(string)
	return id
}

// the session store

func (w *prepWorld) Session(_ context.Context, key string) ([]byte, int64, bool, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	doc, ok := w.docs[key]
	if w.getErr != nil {
		return nil, 0, false, w.getErr
	}
	if !ok {
		return nil, 0, false, nil
	}
	raw, err := json.Marshal(doc)
	return raw, 1, true, err
}

func (w *prepWorld) MovedSession(_ context.Context, from, id string) (string, []byte, int64, bool, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	for key, doc := range w.docs {
		if key != from && doc["id"] == id {
			raw, err := json.Marshal(doc)
			return key, raw, 1, true, err
		}
	}
	return "", nil, 0, false, nil
}

func (w *prepWorld) Sessions(context.Context) (map[string]json.RawMessage, error) {
	if w.onList != nil {
		defer w.onList() // after the lock is let go
	}
	w.mu.Lock()
	defer w.mu.Unlock()
	out := map[string]json.RawMessage{}
	for key, doc := range w.docs {
		raw, err := json.Marshal(doc)
		if err != nil {
			return nil, err
		}
		out[key] = raw
	}
	return out, nil
}

func (w *prepWorld) MergeSession(_ context.Context, key string, doc []byte, fields []string, _ map[string]json.RawMessage,
	_ ...lifecycle.BoxState) (bool, int64, error) {
	var in map[string]any
	if err := json.Unmarshal(doc, &in); err != nil {
		return false, 0, fmt.Errorf("merge: %w", err)
	}
	w.mu.Lock()
	defer w.mu.Unlock()
	cur, ok := w.docs[key]
	if !ok || cur["id"] != in["id"] {
		return false, 1, nil
	}
	for _, f := range fields {
		cur[f] = in[f]
	}
	return true, 2, nil
}

func (w *prepWorld) SwapSessions(_ context.Context, a, b, idA, idB string) error {
	w.mu.Lock()
	defer w.mu.Unlock()
	da, db := w.docs[a], w.docs[b]
	if da == nil || db == nil || da["id"] != idA || db["id"] != idB || da["state"] == "ended" || db["state"] == "ended" { // as the store
		return ports.ErrSwapChanged
	}
	w.docs[a], w.docs[b] = db, da
	w.log = append(w.log, "swap "+a+" "+b)
	return nil
}

func (w *prepWorld) DeviceOwner(_ context.Context, device string) (string, bool, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	owner, ok := w.owners[device]
	return owner, ok, nil
}

func (w *prepWorld) SessionsChanged(string) <-chan struct{} {
	w.mu.Lock()
	defer w.mu.Unlock()
	return w.changed
}
func (w *prepWorld) IsRecordError(error) bool { return false }

// the host

func (w *prepWorld) LiveHome(context.Context, model.DeviceID) (ports.HomeListing, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	return w.live, nil
}

func (w *prepWorld) StoreHome(_ context.Context, store ports.StoreRef) (ports.HomeListing, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	if seed, ok := w.seeds[store.Key]; ok {
		return seed, nil
	}
	return w.live, nil
}

func (w *prepWorld) Settle(_ context.Context, device model.DeviceID) (bool, error) {
	w.say("settle " + string(device))
	return true, nil
}

func (w *prepWorld) Mark(device, bundle string) error {
	w.mu.Lock()
	defer w.mu.Unlock()
	w.marks[device] = bundle
	return nil
}

func (w *prepWorld) Marked(device, bundle string) bool {
	w.mu.Lock()
	defer w.mu.Unlock()
	return w.marks[device] == bundle
}

func (w *prepWorld) Unmark(device string) {
	w.mu.Lock()
	defer w.mu.Unlock()
	delete(w.marks, device)
}

func (w *prepWorld) SaveAfterSwap(_ context.Context, run model.GuestPath, store string) error {
	w.mu.Lock()
	defer w.mu.Unlock()
	name := "?"
	for _, known := range []string{"/r/fresh", "/r/used"} {
		if run == model.NewGuestPath(known) {
			name = known
		}
	}
	w.saves = append(w.saves, name+"="+store)
	return nil
}

// the freezer

func (w *prepWorld) Pause(_ context.Context, d model.DeviceID) (bool, error) {
	w.say("pause " + string(d))
	return false, nil
}

func (w *prepWorld) Resume(_ context.Context, d model.DeviceID) (bool, error) {
	w.say("resume " + string(d))
	if w.onThaw != nil {
		w.onThaw()
	}
	return false, nil
}

func (w *prepWorld) Paused(context.Context, model.DeviceID) (bool, error) { return false, nil }

// the saved data

type prepSaved struct {
	ports.SavedData
	w *prepWorld
}

func (s prepSaved) Stores(context.Context) ([]appdata.Store, error) {
	w := s.w
	w.mu.Lock()
	defer w.mu.Unlock()
	return slices.Clone(w.stores), nil
}

func (s prepSaved) Clear(_ context.Context, ref ports.StoreRef, _, _ bool) (ports.ClearResult, error) {
	w := s.w
	w.say("clear " + ref.Key)
	w.mu.Lock()
	defer w.mu.Unlock()
	w.stores = slices.DeleteFunc(w.stores, func(s appdata.Store) bool { return s.Key == ref.Key && s.Bundle == ref.Bundle })
	return ports.ClearResult{Cleared: true}, nil
}

// the lent verbs

func (w *prepWorld) fork(_ context.Context, c *service.Request) (service.Reply, error) {
	args, _ := typedArgs[schema.ForkArgs](c.Args)
	name := deref(args.Name)
	w.say("fork " + string(c.Device) + " " + name)
	if w.forkErr != "" {
		return service.Reply{Err: &wire.Error{Code: w.forkErr, Message: "refused"}}, nil
	}
	w.put(name, map[string]any{"id": "s-" + name, "state": "ready", "app": map[string]any{"bundle_id": "dev.x", "receipt_sha256": "r1"},
		"device_type": map[string]any{"profile_sha256": "p"}, "up_words": map[string]any{"words": map[string]any{"app": "X"}},
		"t_up": unixSeconds(time.Now())})
	if w.onFork != nil {
		w.onFork()
	}
	return service.Reply{Result: json.RawMessage(`{"ok":true}`)}, nil
}

func (w *prepWorld) down(_ context.Context, c *service.Request) (service.Reply, error) {
	args, _ := typedArgs[schema.DownArgs](c.Args)
	w.say("down " + string(c.Device) + " " + deref(args.Session) + fmt.Sprint(" no_refill=", isSet(args.NoRefill)))
	if w.onDown != nil {
		w.onDown()
	}
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.downs--; w.downs >= 0 {
		return service.Reply{Err: &wire.Error{Code: wire.CodeBusy, Message: "still tearing down"}}, nil
	}
	if doc := w.docs[string(c.Device)]; doc != nil && doc["id"] == deref(args.Session) { // another session is never stopped (TestADownMeantForAnotherSessionLeavesTheDeviceAlone)
		w.docs[string(c.Device)] = withState(doc, "ended")
		close(w.changed)
		w.changed = make(chan struct{})
	}
	return service.Reply{}, nil
}

func withState(doc map[string]any, state string) map[string]any {
	out := maps.Clone(doc)
	out["state"] = state
	return out
}

func (w *prepWorld) prepared() *Prepared {
	return newPrepared(w, w, prepSaved{w: w}, &Session{Store: w}, w.fork, w.down, func(d string) { w.say("forget " + d) })
}

func rec(id string, extra map[string]any) map[string]any {
	doc := map[string]any{"id": id, "state": "ready", "app": map[string]any{"receipt_sha256": "r1", "bundle_id": "dev.x"},
		"variant": "", "device_type": map[string]any{"profile_sha256": "p"},
		"up_words": map[string]any{"words": map[string]any{"minutes": 30, "target": "X", "dev": false}},
		"app_run":  "/r/" + id,
		"app_data": map[string]any{"store": "/s/" + id + "/dev.x"},
	}
	for k, v := range extra {
		doc[k] = v
	}
	return doc
}

// prepare puts a running device dev and its prepared, frozen dev-p1, forked from the data seed.
func (w *prepWorld) prepare(seed ports.HomeListing) {
	w.put("dev", rec("used", map[string]any{"device": "dev"}))
	w.put("dev-p1", rec("fresh", map[string]any{"device": "dev-p1",
		"prepared": map[string]any{"for": "dev", "seed": homeDigest(seed), "frozen_at": 1.0}}))
}

func TestAMatchingPreparedDeviceIsThawedAndSwappedIn(t *testing.T) {
	w := newPrepWorld()
	w.prepare(liveHome())
	w.forkErr = wire.CodeBusy // the refill after the take finds no name free
	w.downs = 1               // the used one holds its name while it goes down
	p := w.prepared()
	took := p.Take(t.Context(), &service.Request{}, "dev", preparedAsk{Plain: true})
	if !took.Swapped || took.Used != "dev-p1" || took.From != "dev-p1" {
		t.Fatalf("take: %+v", took)
	}
	p.work.Wait()
	if w.id("dev") != "fresh" || w.id("dev-p1") != "used" {
		t.Fatalf("records: dev %s, dev-p1 %s", w.id("dev"), w.id("dev-p1"))
	}
	log := w.said()
	if !slices.Contains(log, "resume dev-p1") || !slices.Contains(log, "down dev-p1 used no_refill=true") {
		t.Fatalf("log: %q", log)
	}
	// the taken session saves to the device's own store at its end, the used one saves nothing
	if !slices.Equal(w.saves, []string{"/r/fresh=/s/used/dev.x", "/r/used="}) {
		t.Fatalf("teardown saves: %q", w.saves)
	}
	// the refill forks the next one under a name no session holds: not dev, not dev-p1 (the used session's)
	if forks := slices.DeleteFunc(log, func(l string) bool { return !strings.HasPrefix(l, "fork ") }); len(forks) == 0 || forks[0] != "fork dev dev-p2" {
		t.Fatalf("refill forks: %q", forks)
	}
}

func TestWhatFallsBackToARelaunchAndWhy(t *testing.T) {
	w := newPrepWorld()
	w.prepare(liveHome())
	p := w.prepared()
	for _, c := range []struct {
		want string
		ask  preparedAsk
	}{
		{"clearState", preparedAsk{ClearState: true, Plain: true}},
		{"its own arguments", preparedAsk{}},
	} {
		if took := p.Take(t.Context(), &service.Request{}, "dev", c.ask); took.Swapped || !strings.Contains(took.Why, c.want) {
			t.Errorf("%+v: %+v", c.ask, took)
		}
	}
	other := rec("used", map[string]any{"app": map[string]any{"receipt_sha256": "r2", "bundle_id": "dev.x"}})
	w.put("dev", other)
	if took := p.Take(t.Context(), &service.Request{}, "dev", preparedAsk{Plain: true}); took.Swapped || !strings.Contains(took.Why, "another build") {
		t.Errorf("another build: %+v", took)
	}
	for _, device := range []string{"", soloKey, bgDevice} {
		if took := p.Take(t.Context(), &service.Request{}, device, preparedAsk{Plain: true}); took != (preparedTake{}) {
			t.Errorf("%q has no prepared devices: %+v", device, took)
		}
	}
	p.work.Wait()
	if log := w.said(); len(log) != 0 || w.id("dev") != "used" {
		t.Fatalf("a fallback acted: %q", log)
	}
}

// A prepared device started with what the app's data had then: a test's first start does not take one that got a scene back.
func TestATestsFirstStartTakesNoDeviceWithAKeptScene(t *testing.T) {
	for _, kept := range []bool{false, true} {
		w := newPrepWorld()
		home := liveHome()
		if kept {
			home["Library/Saved Application State/dev.x.savedState/org.ios-linux-lab.host.scene/data.data"] = ports.HomeEntry{Kind: ports.HomeFile, Size: 9}
		}
		w.prepare(home)
		w.live = home
		w.forkErr = wire.CodeBusy
		p := w.prepared()
		if took := p.Take(t.Context(), &service.Request{}, "dev", preparedAsk{Plain: true, ForgetScene: true}); took.Swapped == kept ||
			kept && !strings.Contains(took.Why, "kept scene") {
			t.Errorf("kept %v: %+v", kept, took)
		}
		p.work.Wait()
	}
}

func TestChangedAppDataIsNeverSwappedAndTheStaleOneGoes(t *testing.T) {
	w := newPrepWorld()
	seed := ports.HomeListing{"Documents": {Kind: ports.HomeDir}}
	w.prepare(seed)
	w.seeds["dev-p1"] = seed
	w.forkErr = wire.CodeBusy
	p := w.prepared()
	took := p.Take(t.Context(), &service.Request{}, "dev", preparedAsk{Plain: true})
	if took.Swapped || took.Stale != "dev-p1" || !strings.Contains(took.Why, "app data changed since dev-p1 was prepared (1 entries: Documents/a.txt)") {
		t.Fatalf("take: %+v", took)
	}
	p.work.Wait()
	if w.id("dev") != "used" {
		t.Fatal("swapped over changed data")
	}
	if log := w.said(); !slices.Contains(log, "down dev-p1 fresh no_refill=true") || slices.Contains(log, "swap dev dev-p1") {
		t.Fatalf("log: %q", log)
	}
}

func TestADeviceStillBeingPreparedIsNotTaken(t *testing.T) {
	w := newPrepWorld()
	w.put("dev", rec("used", nil))
	w.put("dev-p1", rec("fresh", map[string]any{"prepared": map[string]any{"for": "dev", "seed": homeDigest(liveHome())}}))
	took := w.prepared().Take(t.Context(), &service.Request{}, "dev", preparedAsk{Plain: true})
	if took != (preparedTake{Why: "dev-p1 is still being prepared"}) {
		t.Fatalf("take: %+v", took)
	}
}

// dev-p1's record is the session that ran as dev: it was itself a prepared one (it keeps its note), started in dev-p2's folder;
// the live dev was started in dev-p1's.
func TestAUsedSessionSwappedOutIsNeverTakenBackAndHoldsItsName(t *testing.T) {
	w := newPrepWorld()
	note := map[string]any{"for": "dev", "seed": homeDigest(liveHome()), "frozen_at": 1.0}
	w.put("dev", rec("live", map[string]any{"stop_dir": "/st/frostline-agent/devices/dev-p1"}))
	w.put("dev-p1", rec("used", map[string]any{"prepared": note, "stop_dir": "/st/frostline-agent/devices/dev-p2"}))
	p := w.prepared()
	all, err := p.records(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	if pool := preparedPool(all, "dev"); len(pool) != 0 {
		t.Fatalf("pool: %v", pool)
	}
	if took := p.Take(t.Context(), &service.Request{}, "dev", preparedAsk{Plain: true}); took != (preparedTake{Why: "no prepared device yet"}) {
		t.Fatalf("take: %+v", took)
	}
	busy := preparedBusy(all)
	for _, name := range []string{"dev", "dev-p1", "dev-p2"} {
		if !busy[name] {
			t.Errorf("%s is free", name)
		}
	}
}

func TestPreparedNamesFitTheDeviceNameLimit(t *testing.T) {
	for _, device := range []string{"a-very-long-name", "d1", "a-7bbd300d"} {
		for _, name := range preparedNamesOf(device) {
			if len(name) > forkNameMax || forkNameProblem(name, device) != "" {
				t.Errorf("%s: %s (%s)", device, name, forkNameProblem(name, device))
			}
		}
	}
	if got := preparedNamesOf("d1")[0]; got != "d1-p1" {
		t.Errorf("first name %s", got)
	}
	if got := preparedNamesOf("a-7bbd300d")[0]; got != "7bbd300d-p1" {
		t.Errorf("an agent session's device: %s", got)
	}
}

func TestAPreparedDeviceOfAnotherLocalhostIsNotTheSameLaunch(t *testing.T) {
	own, machine := launchKey{variant: "lean+ownlocalhost"}, launchKey{variant: "lean"}
	if own.same(&machine) || machine.same(&own) {
		t.Error("a flow's launchApp takes a prepared device with another localhost")
	}
}

// A launch's key leaves aside what sets nothing (false, 0, "", [] and {}), the app's name and the minutes.
func TestTheLaunchKeyComparesOnlyWhatALaunchSets(t *testing.T) {
	key := func(words map[string]any) launchKey {
		var r preparedRecord
		raw, err := json.Marshal(rec("x", map[string]any{"up_words": map[string]any{"words": words}}))
		if err != nil {
			t.Fatal(err)
		}
		if err := json.Unmarshal(raw, &r); err != nil {
			t.Fatal(err)
		}
		return r.launchKey()
	}
	plainUp, forked := key(map[string]any{"minutes": 30, "target": "X", "dev": false, "env": []any{}, "n": 0, "s": ""}), key(map[string]any{"app": "X"})
	if !plainUp.same(&forked) {
		t.Fatal("a plain up differs from a fork's")
	}
	if own, machine := key(map[string]any{"own_localhost": true}), key(map[string]any{"machine_localhost": true}); !own.same(&forked) || !machine.same(&forked) {
		t.Fatal("whose localhost an app has is told by the variant, whoever decided it, and by no word of the launch")
	}
	if withFlag := key(map[string]any{"dev": true}); withFlag.same(&forked) {
		t.Fatal("a launch option that is set was left aside")
	}
}

func TestHomeDigestAndDifferences(t *testing.T) {
	other := liveHome()
	other["Documents/a.txt"] = ports.HomeEntry{Kind: ports.HomeFile, Size: 11, MtimeNS: 6}
	if d := homeDifferences(liveHome(), liveHome()); len(d) != 0 {
		t.Fatalf("same listings differ: %q", d)
	}
	other["Media"] = ports.HomeEntry{Kind: ports.HomeDir}
	if d := homeDifferences(liveHome(), other); !slices.Equal(d, []string{"Documents/a.txt", "Media"}) {
		t.Fatalf("differences: %q", d)
	}
	if digest := homeDigest(liveHome()); digest != homeDigest(liveHome()) || digest == homeDigest(other) {
		t.Fatal("digest")
	}
}

// A refill forks a free name, marks it as the core's, notes its seed, waits for it to be still and freezes it; a name whose data
// an earlier prepared device left is cleared first, and one whose data is anyone else's is never touched.
func TestARefillPreparesAFreeNameAndClearsOnlyItsOwnLeftovers(t *testing.T) {
	w := newPrepWorld()
	w.put("dev", rec("live", nil))
	w.stores = []appdata.Store{{Key: "dev-p1", Bundle: "dev.x", Saved: true}, {Key: "dev-p2", Bundle: "dev.x", Saved: true}}
	w.marks["dev-p2"] = "dev.x" // dev-p2's data is an earlier prepared device's; dev-p1's is a person's
	p := w.prepared()
	if !p.Refill(t.Context(), &service.Request{}, "dev") {
		t.Fatal("no refill")
	}
	p.work.Wait()
	log := w.said()
	want := []string{"clear dev-p2", "fork dev dev-p2", "settle dev-p2", "pause dev-p2", "forget dev-p2"}
	if !slices.Equal(log, want) {
		t.Fatalf("log %q\nwant %q", log, want)
	}
	all, err := p.records(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	pool := preparedPool(all, "dev")
	if len(pool) != 1 || pool[0].key != "dev-p2" || pool[0].rec.Prepared.FrozenAt == 0 || pool[0].rec.Prepared.Seed != homeDigest(liveHome()) {
		t.Fatalf("pool: %+v", pool)
	}
	if !w.Marked("dev-p2", "dev.x") || !slices.ContainsFunc(w.stores, func(s appdata.Store) bool { return s.Key == "dev-p1" }) {
		t.Fatal("marks or stores")
	}
	// enough prepared: a second refill forks nothing
	p.Refill(t.Context(), &service.Request{}, "dev")
	p.work.Wait()
	if again := w.said(); len(again) != len(log) {
		t.Fatalf("a full pool was refilled: %q", again[len(log):])
	}
}

func TestATakeRefusesNoDocOfAnotherShape(t *testing.T) {
	w := newPrepWorld()
	if _, err := w.prepared().handle(t.Context(), &service.Request{}, "prepared-take", "dev", "[]"); !errors.Is(err, errSessionUsage) {
		t.Fatalf("doc of another shape: %v", err)
	}
}

// A supervisor whose session a swap moved to another key reads it there: `_session get KEY --expect {"id": S}` answers the record
// of S under the key that holds it now, with that key and its rev (the supervisor's repin re-reads a record when its rev moves);
// a key that still holds S answers as a plain get.
func TestAGetForASessionFollowsItToTheKeyASwapMovedItTo(t *testing.T) {
	w := newPrepWorld()
	w.put("dev", rec("fresh", nil))
	w.put("dev-p1", rec("used", nil))
	h := &Session{Store: w}
	idOf := func(got map[string]any) any {
		doc, _ := got["doc"].(map[string]any)
		return doc["id"]
	}
	get := func(key, expect string) map[string]any {
		t.Helper()
		action := "get"
		out, err := h.run(t.Context(), action, key, &schema.InternalSessionArgs{Action: &action, Expect: &expect}, nil)
		if err != nil {
			t.Fatal(err)
		}
		raw, err := json.Marshal(out)
		if err != nil {
			t.Fatal(err)
		}
		var got map[string]any
		if err := json.Unmarshal(raw, &got); err != nil {
			t.Fatal(err)
		}
		return got
	}
	if got := get("dev-p1", `{"id":"fresh"}`); got["key"] != "dev" || idOf(got) != "fresh" || got["rev"] != float64(1) {
		t.Fatalf("followed: %v", got)
	}
	if got := get("dev", `{"id":"fresh"}`); got["key"] != nil || idOf(got) != "fresh" {
		t.Fatalf("in place: %v", got)
	}
	if got := get("dev", `{"id":"gone"}`); got["doc"] != nil || got["key"] != nil {
		t.Fatalf("a session no key holds: %v", got)
	}
}

// Lab 6 12-16: forks admitted late on a busy box ended after `down --all --wait` had returned, and their frozen devices stayed
// up with no device to serve.
func TestAForkThatEndsAfterItsDeviceWentDownIsDownedNotKept(t *testing.T) {
	for _, gone := range []map[string]any{nil, rec("live", map[string]any{"state": "ended"})} {
		w := newPrepWorld()
		w.put("dev", rec("live", nil))
		w.onFork = func() { w.put("dev", gone) }
		if gone == nil {
			w.onFork = func() { w.mu.Lock(); delete(w.docs, "dev"); w.mu.Unlock() }
		}
		p := w.prepared()
		if !p.Refill(t.Context(), &service.Request{}, "dev") {
			t.Fatal("no refill")
		}
		p.work.Wait()
		want := []string{"fork dev dev-p1", "down dev-p1 s-dev-p1 no_refill=true"}
		if log := w.said(); !slices.Equal(log, want) {
			t.Fatalf("device %v: log %q\nwant %q", gone, log, want)
		}
	}
}

// standbyRec is a warm-pool standby (session sb) under the device's name: booting ("launching"), idle ("standby"), or claimed by a launch.
func standbyRec(state string, claimedAt float64) map[string]any {
	sb := map[string]any{"idle_s": 600}
	if claimedAt > 0 {
		sb["claimed_at"] = claimedAt
	}
	return rec("sb", map[string]any{"state": state, "standby": sb})
}

// kit-cut lab 14 12-17 (kit 4.38.46): a `down` of s46r0 while s46r0-p1 was still being forked; the down asked the warm pool for a
// standby, which was up under s46r0 before the fork ended. The prepared device read a device that was up, froze and stayed up.
func TestAForkThatEndsAfterAStandbyTookItsDevicesNameIsDowned(t *testing.T) {
	for _, standby := range []map[string]any{standbyRec("launching", 0), standbyRec("standby", 0)} {
		w := newPrepWorld()
		w.put("dev", rec("live", nil))
		w.onFork = func() { w.put("dev", standby) }
		p := w.prepared()
		if !p.Refill(t.Context(), &service.Request{}, "dev") {
			t.Fatal("no refill")
		}
		p.work.Wait()
		want := []string{"fork dev dev-p1", "down dev-p1 s-dev-p1 no_refill=true"}
		if log := w.said(); !slices.Equal(log, want) {
			t.Fatalf("standby %v: log %q\nwant %q", standby["state"], log, want)
		}
	}
}

// A `down` of the device while its prepared device's fork still runs stops that launch at once (by its session), rather than when
// the fork ends: MEASURED lab 14 12-17, 6 of 10 such prepared devices were still stopping 5 s after the down.
func TestADownStopsAPreparedDeviceWhoseForkStillRuns(t *testing.T) {
	w := newPrepWorld()
	w.put("dev", rec("live", nil))
	p := w.prepared()
	var left []string
	w.onFork = func() {
		w.onFork = nil
		w.put("dev", rec("live", map[string]any{"state": "ended"}))
		left = p.Retire(t.Context(), &service.Request{}, "dev", time.Minute)
		w.say("down of dev returned")
	}
	p.Refill(t.Context(), &service.Request{}, "dev")
	p.work.Wait()
	log := w.said()
	want := []string{"fork dev dev-p1", "resume dev-p1", "forget dev-p1", "down dev-p1 s-dev-p1 no_refill=true", "down of dev returned"}
	if len(log) < len(want) || !slices.Equal(log[:len(want)], want) {
		t.Fatalf("log %q\nwant it to begin %q", log, want)
	}
	if got := w.stateOf("dev-p1", "s-dev-p1"); got != "ended" || len(left) != 0 {
		t.Fatalf("dev-p1 is %q, left %q, log %q", got, left, log)
	}
}

// Only the fork's own launch is stopped: a session at the name that began before the fork, one of another device's fork, and
// one that has a prepared note (the pool's to stop) are not.
func TestARetireStopsOnlyTheLaunchOfAForkItsDeviceMakes(t *testing.T) {
	for name, at := range map[string]map[string]any{
		"older":  rec("person", map[string]any{"t_up": 1.0}),
		"noted":  rec("noted", map[string]any{"t_up": 4e9, "prepared": map[string]any{"for": "other"}}),
		"folder": rec("moved", map[string]any{"t_up": 4e9, "stop_dir": "/d/dev"}),
	} {
		t.Run(name, func(t *testing.T) {
			w := newPrepWorld()
			w.put("dev", rec("live", nil))
			w.put("other", rec("up", nil))
			p := w.prepared()
			w.onFork = func() {
				w.onFork = nil
				w.put("dev-p1", at)
				w.put("dev", rec("live", map[string]any{"state": "ended"}))
				p.Retire(t.Context(), &service.Request{}, "dev", time.Minute)
				p.Retire(t.Context(), &service.Request{}, "other", time.Minute)
				w.say("retired")
			}
			p.Refill(t.Context(), &service.Request{}, "dev")
			p.work.Wait()
			if log := w.said(); len(log) < 2 || log[1] != "retired" {
				t.Fatalf("log %q", log)
			}
		})
	}
}

// A refill finds no device to prepare for under a standby no launch has claimed: it forks nothing, and does not wait for it.
func TestARefillPreparesNothingForAnUnclaimedStandby(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		w := newPrepWorld()
		w.put("dev", standbyRec("ready", 0))
		p := w.prepared()
		p.Refill(t.Context(), &service.Request{}, "dev")
		p.work.Wait()
		if log := w.said(); len(log) != 0 {
			t.Fatalf("log %q", log)
		}
	})
}

// The watch of a prepared device that is frozen already sees a standby take its device's name, with no ended record between.
func TestAPreparedDeviceGoesWhenAStandbyTakesItsDevicesName(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		w := newPrepWorld()
		w.put("dev", rec("live", nil))
		p := w.prepared()
		p.Refill(t.Context(), &service.Request{}, "dev")
		p.work.Wait()
		w.put("dev", standbyRec("standby", 0))
		synctest.Wait()
		if got := w.stateOf("dev-p1", "s-dev-p1"); got != "ended" {
			t.Fatalf("dev-p1 is %q, log %q", got, w.said())
		}
	})
}

func TestARefillWaitsOutADownAll(t *testing.T) {
	w := newPrepWorld()
	w.put("dev", rec("live", nil))
	p := w.prepared()
	release := p.Halt()
	if p.Refill(t.Context(), &service.Request{}, "dev") {
		t.Fatal("a refill started while a down --all runs")
	}
	release()
	release() // a second release changes nothing
	if !p.Refill(t.Context(), &service.Request{}, "dev") {
		t.Fatal("no refill after the down --all ended")
	}
	p.work.Wait()
	if log := w.said(); len(log) == 0 || log[0] != "fork dev dev-p1" {
		t.Fatalf("log %q", log)
	}
}

func TestAForkThatEndsDuringADownAllIsDownedAndNoOtherStarts(t *testing.T) {
	w := newPrepWorld()
	w.put("dev", rec("live", nil))
	p := w.prepared()
	var release func()
	w.onFork = func() { release = p.Halt() } // lab 6 12-16: down --all began while dev-p1 was copied; dev itself is still up
	if !p.Refill(t.Context(), &service.Request{}, "dev") {
		t.Fatal("no refill")
	}
	p.work.Wait()
	release()
	want := []string{"fork dev dev-p1", "down dev-p1 s-dev-p1 no_refill=true"}
	if log := w.said(); !slices.Equal(log, want) {
		t.Fatalf("log %q\nwant %q", log, want)
	}
}

func TestANilPreparedHaltsNothing(t *testing.T) {
	var p *Prepared
	p.Halt()()
}

// A device that is over takes its prepared devices with it: CI runners, 12-16/17, where the frozen suite-N-p1 of the job before
// held the box, so `app add` skipped the new build's warm launch. A relaunch is never over.
func TestADeviceThatIsOverRetiresItsPreparedDevices(t *testing.T) {
	stopped := []string{"resume dev-p1", "forget dev-p1", "down dev-p1 fresh no_refill=true"}
	for name, c := range map[string]struct {
		dev  map[string]any // dev's record (nil: none)
		want []string
	}{
		"ended":    {rec("used", map[string]any{"state": "ended"}), stopped},
		"stopping": {rec("used", map[string]any{"state": "stopping"}), stopped},
		"gone":     {nil, stopped},
		"up":       {rec("used", nil), nil},
		"starting": {rec("used", map[string]any{"state": "starting"}), nil},
		"relaunch": {rec("used", map[string]any{"state": "relaunching"}), nil},
		"launch":   {rec("used", map[string]any{"state": "launching"}), nil},
		// a warm-pool standby a down asked for is up under dev's name: no session of dev's; one a launch claimed is that launch
		"standby booting": {standbyRec("launching", 0), stopped},
		"standby idle":    {standbyRec("standby", 0), stopped},
		"standby ready":   {standbyRec("ready", 0), stopped},
		"standby claimed": {standbyRec("launching", 1.7e9), nil},
		"standby noted":   {rec("used", map[string]any{"standby": false}), nil},
	} {
		t.Run(name, func(t *testing.T) {
			w := newPrepWorld()
			w.prepare(liveHome())
			w.put("other-p1", rec("person", nil)) // someone's own device, of a name that looks like one
			if w.put("dev", c.dev); c.dev == nil {
				delete(w.docs, "dev")
			}
			p := w.prepared()
			p.Retire(t.Context(), &service.Request{}, "dev", time.Minute)
			p.Retire(t.Context(), &service.Request{}, "other", time.Minute)
			if log := w.said(); !slices.Equal(log, c.want) {
				t.Fatalf("log %q\nwant %q", log, c.want)
			}
		})
	}
	var none *Prepared
	none.Retire(t.Context(), &service.Request{}, "dev", time.Minute)
}

// A used session a take swapped out to dev-p1 is not a prepared device: the take's own down ends it.
func TestRetireLeavesAUsedSessionAtAPreparedName(t *testing.T) {
	w := newPrepWorld()
	w.put("dev", rec("fresh", map[string]any{"state": "ended"}))
	w.put("dev-p1", rec("used", map[string]any{"stop_dir": "/d/dev"}))
	w.prepared().Retire(t.Context(), &service.Request{}, "dev", time.Minute)
	if log := w.said(); len(log) != 0 {
		t.Fatalf("log %q", log)
	}
}

// The device's end is seen by the watch, which usually begins the stop before a `down` of the device asks for it: both records say
// `stopping` first, as their supervisors write it. The down waits for that stop, also when its record is over already, and no
// longer than it was given.
func TestADownWaitsForAStopTheWatchBegan(t *testing.T) {
	for name, stuck := range map[string]bool{"it ends": false, "it does not end in time": true} {
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				w := newPrepWorld()
				w.put("dev", rec("live", nil))
				p := w.prepared()
				p.Refill(t.Context(), &service.Request{}, "dev")
				p.work.Wait()
				before := len(w.said())
				let := make(chan struct{})
				w.onDown = sync.OnceFunc(func() {
					w.state("dev-p1", "s-dev-p1", "stopping")
					<-let
				})
				w.state("dev", "live", "stopping")
				synctest.Wait() // the watch's stop runs
				w.state("dev", "live", "ended")
				var ended atomic.Int64 // after how long the down answered (0: not yet)
				started := time.Now()
				go func() {
					p.Retire(t.Context(), &service.Request{}, "dev", 20*time.Second)
					ended.Store(int64(time.Since(started)))
				}()
				if time.Sleep(3 * time.Second); ended.Load() != 0 {
					t.Error("a down returned while its prepared device was still being stopped")
				}
				if stuck {
					if time.Sleep(time.Minute); ended.Load() != int64(20*time.Second) {
						t.Errorf("a down given 20 s answered after %s", time.Duration(ended.Load()))
					}
				}
				close(let)
				synctest.Wait()
				if !stuck && ended.Load() != int64(3*time.Second) {
					t.Errorf("the down ended %s after it began, its prepared device after 3 s", time.Duration(ended.Load()))
				}
				p.watches.Wait()
				want := []string{"resume dev-p1", "forget dev-p1", "down dev-p1 s-dev-p1 no_refill=true"}
				if log := w.said()[before:]; !slices.Equal(log, want) {
					t.Fatalf("log %q\nwant %q", log, want)
				}
			})
		})
	}
}

// The wait ends with the call's own deadline, early enough to answer, and a caller that left is not waited for; the stop goes on.
func TestARetireEndsWithItsCaller(t *testing.T) {
	for name, want := range map[string]time.Duration{"deadline": 8 * time.Second, "left": time.Second, "bound": preparedRetireWait} {
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				w := newPrepWorld()
				w.prepare(liveHome())
				w.state("dev", "used", "ended")
				let := make(chan struct{})
				w.onDown = func() { <-let }
				p := w.prepared()
				ctx, cancel := context.WithCancel(t.Context())
				defer cancel()
				switch name {
				case "deadline":
					var done context.CancelFunc
					ctx, done = context.WithTimeout(ctx, 10*time.Second)
					defer done()
				case "left":
					time.AfterFunc(time.Second, cancel)
				}
				started := time.Now()
				p.Retire(ctx, &service.Request{}, "dev", time.Hour)
				if took := time.Since(started); took != want {
					t.Errorf("it waited %s, not %s", took, want)
				}
				close(let)
				p.watches.Wait()
				if got := w.stateOf("dev-p1", "fresh"); got != "ended" {
					t.Fatalf("dev-p1 is %q", got)
				}
			})
		})
	}
}

// `down` itself retires, also when the device was over before it.
func TestADownRetiresItsPreparedDevices(t *testing.T) {
	w := newPrepWorld()
	w.prepare(liveHome())
	w.state("dev", "used", "ended")
	d := newDown(t, map[string]string{"dev": `{"id":"used","device":"dev","state":"ended","ended":1050,"t_up":1000}`}).down()
	d.Prepared = w.prepared()
	if _, err := d.Handle(t.Context(), &service.Request{Device: "dev", Args: downArgs(t, `{}`), Stdout: io.Discard, Output: wire.OutputJSON}); err != nil {
		t.Fatal(err)
	}
	if got := w.stateOf("dev-p1", "fresh"); got != "ended" {
		t.Fatalf("dev-p1 is %q, log %q", got, w.said())
	}
}

// A spare whose stop failed, or did not end in what --timeout leaves, is named in the answer: the next solo launch meets it.
func TestADownNamesThePreparedDeviceItLeftUp(t *testing.T) {
	for name, slow := range map[string]bool{"stopping": true, "failed": false} {
		t.Run(name, func(t *testing.T) {
			w := newPrepWorld()
			w.prepare(liveHome())
			w.state("dev", "used", "ended")
			let := make(chan struct{})
			if slow {
				w.onDown = func() { w.state("dev-p1", "fresh", "stopping"); <-let }
			} else {
				w.downs = 1
			}
			d := newDown(t, map[string]string{"dev": `{"id":"used","device":"dev","state":"ended","ended":1050,"t_up":1000}`}).down()
			d.Prepared = w.prepared()
			var out bytes.Buffer
			started := time.Now()
			_, err := d.Handle(t.Context(), &service.Request{Device: "dev", Args: downArgs(t, `{"timeout":0.2}`), Stdout: &out, Output: wire.OutputJSON})
			took := time.Since(started)
			close(let)
			d.Prepared.watches.Wait()
			var answer struct {
				Left []string `json:"prepared_left"`
			}
			if err != nil || json.Unmarshal(out.Bytes(), &answer) != nil || !slices.Equal(answer.Left, []string{"dev-p1"}) {
				t.Fatalf("%v, answer %s", err, out.Bytes())
			}
			if took > preparedRetireWait/3 {
				t.Fatalf("it waited %s with --timeout 0.2", took)
			}
			human := strings.Join(downLines(status.UnicodeMarks, map[string]any{"already": true, "prepared_left": answer.Left}, "dev"), "\n")
			if !strings.Contains(human, "Still up: dev-p1") || !strings.Contains(human, "frostline --device dev-p1 down") {
				t.Fatalf("human answer %q", human)
			}
		})
	}
}

func TestAWatchEndsWhenATakeSwapsItsDeviceIn(t *testing.T) {
	w := newPrepWorld()
	w.put("dev", rec("live", nil))
	p := w.prepared()
	p.Refill(t.Context(), &service.Request{}, "dev")
	p.work.Wait()
	before := len(w.said())
	w.put("dev-p1", rec("used", nil))
	p.watches.Wait()
	if log := w.said()[before:]; len(log) != 0 {
		t.Fatalf("log %q", log)
	}
}

// A launch from cleared data never takes a prepared device, so none is made after one (a CI suite: 1848 launches, all so).
func TestNoDeviceIsPreparedAfterALaunchFromClearedData(t *testing.T) {
	for doc, want := range map[string]bool{`{"clear_state":true,"plain":true}`: false, `{"clear_state":false,"plain":true}`: true, "": true} {
		w := newPrepWorld()
		w.put("dev", rec("live", nil))
		p := w.prepared()
		got, err := p.handle(t.Context(), &service.Request{}, "prepared-refill", "dev", doc)
		p.work.Wait()
		if forked := len(w.said()) > 0; err != nil || !reflect.DeepEqual(got, map[string]any{"refill": want}) || forked != want {
			t.Fatalf("%s: %v %v, log %q", doc, got, err, w.said())
		}
	}
}

// stateOf is the state of the session at key, "" when it holds another session than id.
func (w *prepWorld) stateOf(key, id string) string {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.docs[key]["id"] != id {
		return ""
	}
	state, _ := w.docs[key]["state"].(string)
	return state
}

// state writes the state of session id at key, as its supervisor does.
func (w *prepWorld) state(key, id, state string) {
	w.mu.Lock()
	doc := w.docs[key]
	w.mu.Unlock()
	if doc["id"] == id {
		w.put(key, withState(doc, state))
	}
}

// The take comes while the stop runs: the device's next session is up and its launchApp finds the prepared device of the one
// before. It is relaunched, not given a session that is going down.
func TestATakeLeavesAPreparedDeviceThatIsBeingStopped(t *testing.T) {
	w := newPrepWorld()
	w.prepare(liveHome())
	w.put("dev", rec("used", map[string]any{"state": "ended"}))
	p := w.prepared()
	var took preparedTake
	w.onDown = sync.OnceFunc(func() {
		w.put("dev", rec("next", nil))
		took = p.Take(t.Context(), &service.Request{}, "dev", preparedAsk{Plain: true})
	})
	p.Retire(t.Context(), &service.Request{}, "dev", time.Minute)
	if took.Swapped || took.Why != "dev-p1 is being stopped" {
		t.Fatalf("take: %+v", took)
	}
	if w.stateOf("dev", "next") != "ready" || w.stateOf("dev-p1", "fresh") != "ended" {
		t.Fatalf("docs %v", w.docs)
	}
}

// The stop comes while the take runs: it waits for the take. A take that swapped leaves nothing to stop, one whose device ended
// meanwhile (the store refuses the swap) leaves the prepared device, which then goes.
func TestARetireWaitsForATake(t *testing.T) {
	for name, ends := range map[string]bool{"the take swaps": false, "the device ends first": true} {
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				w := newPrepWorld()
				w.prepare(liveHome())
				w.forkErr = wire.CodeBusy
				p := w.prepared()
				retired := make(chan struct{})
				w.onThaw = sync.OnceFunc(func() { // the take has the prepared device in hand
					w.put("dev", rec("used", map[string]any{"state": "ended"}))
					go func() { p.Retire(t.Context(), &service.Request{}, "dev", time.Minute); close(retired) }()
					synctest.Wait()
					if slices.ContainsFunc(w.said(), func(l string) bool { return strings.HasPrefix(l, "down") }) {
						t.Error("a prepared device was stopped while a take had it")
					}
					if !ends {
						w.put("dev", rec("used", nil))
					}
				})
				took := p.Take(t.Context(), &service.Request{}, "dev", preparedAsk{Plain: true})
				<-retired
				p.work.Wait()
				if took.Swapped == ends {
					t.Fatalf("take: %+v", took)
				}
				if ends && w.stateOf("dev-p1", "fresh") != "ended" || !ends && w.stateOf("dev", "fresh") != "ready" {
					t.Fatalf("docs %v, log %q", w.docs, w.said())
				}
			})
		})
	}
}

// A session that takes the prepared name after the records were read is not the one the stop names.
func TestARetireStopsOnlyTheSessionItRead(t *testing.T) {
	w := newPrepWorld()
	w.prepare(liveHome())
	w.put("dev", rec("used", map[string]any{"state": "ended"}))
	w.onList = sync.OnceFunc(func() {
		w.put("dev", rec("next", nil))
		w.put("dev-p1", rec("other", nil))
	})
	w.prepared().Retire(t.Context(), &service.Request{}, "dev", time.Minute)
	if w.stateOf("dev", "next") != "ready" || w.stateOf("dev-p1", "other") != "ready" {
		t.Fatalf("docs %v, log %q", w.docs, w.said())
	}
}

// A core that starts watches what the one before it prepared: the device's end (its time limit, an app that quit) is seen, also
// when it came while no core ran.
func TestAStartedCoreWatchesTheDevicesAnEarlierOnePrepared(t *testing.T) {
	for _, down := range []bool{false, true} {
		synctest.Test(t, func(t *testing.T) {
			w := newPrepWorld()
			w.prepare(liveHome())
			w.put("other-p1", rec("person", nil))
			over := rec("used", map[string]any{"state": "ended"})
			if down {
				w.put("dev", over)
			}
			p := w.prepared()
			p.AtStart(t.Context())
			synctest.Wait()
			if !down {
				if log := w.said(); len(log) != 0 {
					t.Fatalf("log %q", log)
				}
				w.put("dev", over)
			}
			p.watches.Wait()
			if w.stateOf("dev-p1", "fresh") != "ended" || w.stateOf("other-p1", "person") != "ready" {
				t.Fatalf("docs %v", w.docs)
			}
		})
	}
	var none *Prepared
	none.AtStart(t.Context())
}

// A read that fails ends no watch, and a stop that fails is tried again.
func TestAWatchGoesOnAfterAFailure(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		w := newPrepWorld()
		w.prepare(liveHome())
		w.getErr = errors.New("the store is busy")
		w.downs = 1
		p := w.prepared()
		p.AtStart(t.Context())
		time.Sleep(3 * preparedRetry)
		w.mu.Lock()
		w.getErr = nil
		w.mu.Unlock()
		w.put("dev", rec("used", map[string]any{"state": "ended"}))
		p.watches.Wait()
		if w.stateOf("dev-p1", "fresh") != "ended" {
			t.Fatalf("docs %v, log %q", w.docs, w.said())
		}
	})
}

// A prepared device that never ends is not asked for ever.
func TestAWatchGivesUpOnADeviceThatDoesNotStop(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		w := newPrepWorld()
		w.prepare(liveHome())
		w.put("dev", rec("used", map[string]any{"state": "ended"}))
		w.downs = 100
		p := w.prepared()
		p.AtStart(t.Context())
		p.watches.Wait()
		if downs := len(slices.DeleteFunc(w.said(), func(l string) bool { return !strings.HasPrefix(l, "down") })); downs != preparedRetires {
			t.Fatalf("%d stops, log %q", downs, w.said())
		}
	})
}

// The refill that prepares a device starts its watch: the device's end is seen with no `down` of it (its time limit, an app that
// quit).
func TestAPreparedDeviceGoesWhenItsDeviceEndsByItself(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		w := newPrepWorld()
		w.put("dev", rec("live", nil))
		p := w.prepared()
		p.Refill(t.Context(), &service.Request{}, "dev")
		p.work.Wait()
		w.state("dev", "live", "ended")
		synctest.Wait()
		if got := w.stateOf("dev-p1", "s-dev-p1"); got != "ended" {
			t.Fatalf("dev-p1 is %q, log %q", got, w.said())
		}
	})
}

// A take that panics (the server answers for it and the core goes on) lets its prepared device go.
func TestATakeThatPanicsHoldsNothing(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		w := newPrepWorld()
		w.prepare(liveHome())
		p := w.prepared()
		w.onThaw = func() { panic("the freezer") }
		func() {
			defer func() { _ = recover() }()
			p.Take(t.Context(), &service.Request{}, "dev", preparedAsk{Plain: true})
		}()
		w.onThaw = nil
		w.state("dev", "used", "ended")
		p.Retire(t.Context(), &service.Request{}, "dev", time.Minute)
		if got := w.stateOf("dev-p1", "fresh"); got != "ended" {
			t.Fatalf("dev-p1 is %q", got)
		}
	})
}

// A stale prepared device is stopped behind the take's answer; a `down` waits for that stop too.
func TestADownWaitsForAStalePreparedDevice(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		w := newPrepWorld()
		w.prepare(nil)
		p := w.prepared()
		w.onDown = sync.OnceFunc(func() {
			w.state("dev-p1", "fresh", "stopping")
			time.Sleep(10 * time.Second)
		})
		if took := p.Take(t.Context(), &service.Request{}, "dev", preparedAsk{Plain: true}); took.Stale != "dev-p1" {
			t.Fatalf("take: %+v", took)
		}
		synctest.Wait()
		w.state("dev", "used", "ended")
		p.Retire(t.Context(), &service.Request{}, "dev", time.Minute)
		if got := w.stateOf("dev-p1", "fresh"); got != "ended" {
			t.Fatalf("the down ended while dev-p1 is %q", got)
		}
		p.work.Wait()
	})
}

// A watch's tries are for one end of its device: stops that failed for earlier sessions do not count against the next.
func TestAWatchTriesAgainAtEachEndOfItsDevice(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		w := newPrepWorld()
		w.prepare(liveHome())
		w.downs = preparedRetires
		p := w.prepared()
		p.AtStart(t.Context())
		for range preparedRetires {
			synctest.Wait()
			w.put("dev", rec("used", map[string]any{"state": "ended"}))
			synctest.Wait()
			w.put("dev", rec("used", nil))
			time.Sleep(2 * preparedRetry)
		}
		w.put("dev", rec("used", map[string]any{"state": "ended"}))
		time.Sleep(2 * preparedRetry)
		if got := w.stateOf("dev-p1", "fresh"); got != "ended" {
			t.Fatalf("dev-p1 is %q, log %q", got, w.said())
		}
	})
}

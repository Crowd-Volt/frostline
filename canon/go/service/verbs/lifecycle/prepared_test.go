package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"slices"
	"strings"
	"sync"
	"testing"

	"frostline/api/wire"
	"frostline/domain/appdata"
	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// prepWorld is a device's prepared devices without a box: the session store, the host's listings and marks, the freezer, the
// saved stores and the lent fork and down, with every step written to one log.
type prepWorld struct {
	Store
	docs    map[string]map[string]any
	owners  map[string]string // device -> its owner record (none: unowned)
	live    ports.HomeListing
	seeds   map[string]ports.HomeListing // store key -> its home
	marks   map[string]string
	forkErr wire.Code // a fork's refusal ("" forks)
	onFork  func()    // runs as a fork ends (a down of its device meanwhile)
	stores  []appdata.Store
	saves   []string
	log     []string
	mu      sync.Mutex
}

func newPrepWorld() *prepWorld {
	return &prepWorld{docs: map[string]map[string]any{}, live: liveHome(), seeds: map[string]ports.HomeListing{}, marks: map[string]string{}}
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
	if da == nil || db == nil || da["id"] != idA || db["id"] != idB {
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

func (w *prepWorld) SessionsChanged(string) <-chan struct{} { return make(chan struct{}) }
func (w *prepWorld) IsRecordError(error) bool               { return false }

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
		"device_type": map[string]any{"profile_sha256": "p"}, "up_words": map[string]any{"words": map[string]any{"app": "X"}}})
	if w.onFork != nil {
		w.onFork()
	}
	return service.Reply{Result: json.RawMessage(`{"ok":true}`)}, nil
}

func (w *prepWorld) down(_ context.Context, c *service.Request) (service.Reply, error) {
	args, _ := typedArgs[schema.DownArgs](c.Args)
	w.say("down " + string(c.Device) + " " + deref(args.Session) + fmt.Sprint(" no_refill=", isSet(args.NoRefill)))
	return service.Reply{}, nil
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

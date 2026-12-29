package lifecycleverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"slices"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/appdata"
	"frostline/ports"
	"frostline/service"
)

const (
	demoApp = "com.demo.App"
	on27    = "phone.ios-27.2" // what the apps of the device phone save under iOS 27.2
)

// twoHomes is an app that saved something on one device under each iOS, beside a device whose name begins the same way.
func twoHomes() *fakeSaved {
	store := func(key string) appdata.Store {
		return appdata.Store{Key: key, Bundle: demoApp, Path: "/s/appdata/" + key + "/" + demoApp, Saved: true}
	}
	return &fakeSaved{stores: []appdata.Store{store("phone"), store(on27), store("phone-2"), store("phone-2.ios-27.2")}}
}

// ranOn is the record of a device that is down and last ran bundle with its data under key.
func ranOn(key, bundle string) string {
	return fmt.Sprintf(`{"id":"s5","device":"phone","state":"down","t_up":5,"app_data":{"store":"/s/appdata/%s/%s"}}`, key, bundle)
}

func stateOn(f *fakeSaved, records map[string]string) *State {
	reads := savedReads()
	reads.Sessions = func(context.Context) (map[string]json.RawMessage, error) {
		docs := map[string]json.RawMessage{}
		for device, record := range records {
			docs[device] = json.RawMessage(record)
		}
		return docs, nil
	}
	return &State{Reads: reads, Saved: f}
}

func onPhone(t *testing.T, verb, args string, out *statusOut) *service.Request {
	t.Helper()
	c := team(t, verb, args, out)
	c.Device = "phone"
	return c
}

// A snapshot is taken of what the app has on the iOS it last ran on, and says which.
func TestStateSaveTakesTheHomeOfTheIOSTheAppLastRanOn(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct {
		runtime any
		record  string
		key     string
		only27  bool
	}{
		"it ran on the default iOS":                       {record: ranOn("phone", demoApp), key: "phone"},
		"it ran on 27.2":                                  {record: ranOn(on27, demoApp), key: on27, runtime: "27.2"},
		"the device ran another app on 27.2 since":        {record: ranOn(on27, "com.other.App"), key: on27, runtime: "27.2"},
		"nothing is recorded":                             {key: "phone"},
		"nothing is recorded and it has data of one only": {only27: true, key: on27, runtime: "27.2"},
		"another device ran it on 27.2":                   {record: ranOn("phone-2.ios-27.2", demoApp), key: "phone"},
	} {
		f := twoHomes()
		if tc.only27 {
			f.stores = f.stores[1:]
		}
		records := map[string]string{}
		if tc.record != "" {
			records["phone"] = tc.record
		}
		var out statusOut
		reply, err := stateOn(f, records).save(t.Context(), onPhone(t, "state save", `{"action":"save","name":"login","app":"Demo"}`, &out))
		if err != nil || reply.Code != 0 || len(f.saves) != 1 || f.saves[0].From != (ports.StoreRef{Key: tc.key, Bundle: demoApp}) {
			t.Errorf("%s: %+v %v %+v", name, reply, err, f.saves)
			continue
		}
		if obj := jsonOut(t, &out); obj["device"] != "phone" || obj["runtime"] != tc.runtime {
			t.Errorf("%s: %v", name, obj)
		}
	}
}

// An app that runs on an iOS it has saved nothing on yet is refused as any running one is: what it saved on the other iOS is not what was meant.
func TestStateSaveOfARunningAppNeverTakesWhatItSavedOnAnotherIOS(t *testing.T) {
	t.Parallel()
	f := twoHomes()
	f.stores = f.stores[:1]
	h := stateOn(f, nil)
	apps := h.Apps
	h.Reads = psReads(t, map[string]string{"phone": `{"id":"s1","device":"phone","state":"ready","prefix":"/s/dn-aaaaaa/p","t_up":1000,"bound_end":1300,` +
		`"supervisor_pid":4242,"supervisor_t":1099.5,"app_data":{"store":"/s/appdata/` + on27 + "/" + demoApp + `"}}`})
	h.Apps = apps
	var out statusOut
	reply, err := h.save(t.Context(), onPhone(t, "state save", `{"action":"save","name":"login","app":"Demo"}`, &out))
	if err != nil || reply.Code == 0 || len(f.saves) != 0 || jsonOut(t, &out)["error"] != "busy" {
		t.Fatalf("%+v %v %+v", reply, err, f.saves)
	}
}

// What one iOS saved goes back to that iOS.
func TestStateRestoreGoesToTheHomeOfTheIOSThatSaved(t *testing.T) {
	t.Parallel()
	for from, into := range map[string]string{"other": "phone", "other.ios-27.2": on27, "": "phone"} {
		bundle := demoApp
		f := &fakeSaved{bundles: map[string]string{"local/login": demoApp},
			snapshots: map[string][]appdata.Snapshot{"local": {{Name: "older", Device: "other.ios-27.3"}, {Name: "login", Bundle: &bundle, Device: from}}}}
		var out statusOut
		reply, err := stateOn(f, nil).restore(t.Context(), onPhone(t, "state restore", `{"action":"restore","name":"login"}`, &out))
		if err != nil || reply.Code != 0 || len(f.restores) != 1 || f.restores[0].Into != (ports.StoreRef{Key: into, Bundle: demoApp}) {
			t.Errorf("saved from %q: %+v %v %+v", from, reply, err, f.restores)
		}
	}
}

// state clear leaves nothing of the app on the device, whichever iOS it ran on, and touches no other device; what runs is refused before
// anything goes.
func TestStateClearErasesTheHomesOfEveryIOS(t *testing.T) {
	t.Parallel()
	for _, args := range []string{`{"action":"clear","app":"com.demo.App"}`, `{"action":"clear","all":true}`} {
		f := twoHomes()
		var out statusOut
		reply, err := stateOn(f, nil).clear(t.Context(), onPhone(t, "state clear", args, &out))
		if err != nil || reply.Code != 0 || !slices.Equal(f.cleared, []ports.StoreRef{{Key: "phone", Bundle: demoApp}, {Key: on27, Bundle: demoApp}}) {
			t.Fatalf("%s: %+v %v %v", args, reply, err, f.cleared)
		}
		rows, _ := jsonOut(t, &out)["cleared"].([]any)
		second, _ := rows[1].(map[string]any)
		if len(rows) != 2 || second["device"] != "phone" || second["runtime"] != "27.2" {
			t.Fatalf("%s: %v", args, rows)
		}
	}
	f := twoHomes()
	h := stateOn(f, nil)
	live := `{"id":"s1","device":"phone","state":"ready","prefix":"/s/dn-aaaaaa/p","t_up":1000,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5,"app_data":{"store":"` + f.stores[1].Path + `"}}`
	apps := h.Apps
	h.Reads = psReads(t, map[string]string{"phone": live})
	h.Apps = apps
	var out statusOut
	reply, err := h.clear(t.Context(), onPhone(t, "state clear", `{"action":"clear","app":"com.demo.App"}`, &out))
	if err != nil || reply.Code == 0 || len(f.cleared) != 0 || jsonOut(t, &out)["error"] != "busy" {
		t.Fatalf("it runs on 27.2: %+v %v %v", reply, err, f.cleared)
	}
}

// state list names the device as it is called, with the iOS beside it, in both forms of the answer.
func TestStateListNamesTheIOSBesideTheDevice(t *testing.T) {
	t.Parallel()
	var out statusOut
	h := stateOn(twoHomes(), nil)
	if _, err := h.list(t.Context(), onPhone(t, "state list", `{}`, &out)); err != nil {
		t.Fatal(err)
	}
	rows, _ := jsonOut(t, &out)["data"].([]any)
	if len(rows) != 2 {
		t.Fatalf("%v", rows)
	}
	for i, want := range []any{nil, "27.2"} {
		if row, _ := rows[i].(map[string]any); row["device"] != "phone" || row["runtime"] != want {
			t.Errorf("row %d: %v", i, row)
		}
	}
	out.Reset()
	c := onPhone(t, "state list", `{}`, &out)
	c.Output = wire.OutputHuman
	if _, err := h.list(t.Context(), c); err != nil || !strings.Contains(out.String(), "phone (iOS 27.2) com.demo.App") {
		t.Errorf("%v %q", err, out.String())
	}
}

// A file goes where the app will look for it: into the home of the iOS it last ran on, and the next step starts that one.
func TestAPushGoesToTheHomeOfTheIOSTheAppLastRanOn(t *testing.T) {
	h := &pushHarness{files: &fakeFiles{entries: []ports.PushEntry{{Name: "a"}}}, apps: probeApps(),
		docs: map[string]string{"phone": ranOn(on27, "dev.test.probe")}}
	reply, out := h.call(t, member, "phone", `{"app":"Probe","source":"/c/a"}`, wire.FDInFile, nil, wire.OutputJSON)
	o := decode(t, out)
	if reply.Code != 0 || h.files.homes.Store != "/state/appdata/"+on27+"/dev.test.probe" || o["device"] != "phone" || o["runtime"] != "27.2" ||
		o["next"] != "frostline --device phone up Probe --runtime 27.2" {
		t.Fatalf("%+v %v", h.files.homes, o)
	}
}

// The copy of a phone on 27.2 starts on 27.2, so its data has to lie where that start looks, and a name that has data of any iOS is no name
// for a fork.
func TestAForkCopiesIntoTheHomeOfItsParentsIOS(t *testing.T) {
	t.Parallel()
	for variant, key := range map[string]string{"lean": "s1-f1", "runtime.ios-27.2-24B8117-arm64": "s1-f1.ios-27.2"} {
		w := newForkWorld()
		w.records["a-s1"] = strings.Replace(w.records["a-s1"], `{`, `{"variant":"`+variant+`",`, 1)
		if reply, obj := w.call(t, `{}`); reply.Code != 0 || obj["device"] != "s1-f1" || !slices.ContainsFunc(w.log, func(line string) bool { return strings.HasPrefix(line, "clone "+key+" from ") }) {
			t.Errorf("%s: %v (%+v %v)", variant, w.log, reply, obj)
		}
	}
	w := newForkWorld()
	w.stores = []appdata.Store{{Key: "s1-f1.ios-27.2", Bundle: "org.w.wiki", Saved: true}}
	if _, obj := w.call(t, `{}`); obj["device"] != "s1-f2" {
		t.Errorf("the fork took a device that has data: %v", obj)
	}
}

// A prepared device is judged by the data it was forked with, which lies in the home of its own iOS: when it is prepared and when it is refused.
func TestAPreparedDeviceIsReadInTheHomeOfItsIOS(t *testing.T) {
	const variant = "runtime.ios-27.2-24B8117-arm64"
	w := newPrepWorld()
	w.put("dev", rec("live", map[string]any{"variant": variant}))
	w.onFork = func() {
		w.mu.Lock()
		defer w.mu.Unlock()
		w.docs["dev-p1"]["variant"] = variant
	}
	seed := ports.HomeListing{"Documents": {Kind: ports.HomeDir}}
	w.seeds["dev-p1.ios-27.2"] = seed
	p := w.prepared()
	if !p.Refill(t.Context(), &service.Request{}, "dev") {
		t.Fatal("no refill")
	}
	p.work.Wait()
	all, err := p.records(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	if pool := preparedPool(all, "dev"); len(pool) != 1 || pool[0].rec.Prepared.Seed != homeDigest(seed) {
		t.Fatalf("pool: %+v", pool)
	}
	w = newPrepWorld()
	w.prepare(seed)
	for _, key := range []string{"dev", "dev-p1"} {
		doc := w.docs[key]
		if doc == nil {
			t.Fatalf("no record of %s", key)
		}
		doc["variant"] = variant
	}
	w.seeds["dev-p1.ios-27.2"], w.forkErr = seed, wire.CodeBusy
	p = w.prepared()
	if took := p.Take(t.Context(), &service.Request{}, "dev", preparedAsk{Plain: true}); took.Swapped || !strings.Contains(took.Why, "(1 entries: Documents/a.txt)") {
		t.Fatalf("take: %+v", took)
	}
	p.work.Wait()
}

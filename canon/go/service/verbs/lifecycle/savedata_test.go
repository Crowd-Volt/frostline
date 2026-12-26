package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/appdata"
	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
	"frostline/ports"
	"frostline/service"
)

// fakeSaved is the saved data without a disk: its stores and snapshots, and every call it was asked.
type fakeSaved struct {
	err       error
	snapshots map[string][]appdata.Snapshot
	bundles   map[string]string
	stores    []appdata.Store
	cleared   []ports.StoreRef
	saves     []ports.SnapshotSave
	restores  []ports.SnapshotRestore
	removed   []string
	keep      []bool
	forced    []bool
	calls     []string // the device of each call that reached the store, for the gate's tests
	quota     appdata.Quota
	inUseSeen bool
	anyBundle bool // every snapshot name holds an app (the gate's tests)
}

func (f *fakeSaved) Root() string { return "/s/appdata" }
func (f *fakeSaved) Store(r ports.StoreRef) string {
	return appdata.StorePath("/s", r.Key, r.Bundle)
}
func (f *fakeSaved) Quota() appdata.Quota { return f.quota }
func (f *fakeSaved) Stores(context.Context) ([]appdata.Store, error) {
	return f.stores, f.err
}

func (f *fakeSaved) Clear(_ context.Context, r ports.StoreRef, keep, force bool) (ports.ClearResult, error) {
	f.cleared, f.keep, f.forced = append(f.cleared, r), append(f.keep, keep), append(f.forced, force)
	return ports.ClearResult{Cleared: true, Store: f.Store(r), Keychain: map[bool]string{true: "kept", false: "removed"}[keep]}, f.err
}

func (f *fakeSaved) Snapshots(_ context.Context, member string) ([]appdata.Snapshot, error) {
	f.calls = append(f.calls, "")
	return f.snapshots[member], f.err
}

func (f *fakeSaved) CloneLive(context.Context, *ports.LiveClone) (ports.CloneReport, error) {
	return ports.CloneReport{}, nil
}
func (f *fakeSaved) DropStages(context.Context) (int, error)     { return 0, nil }
func (f *fakeSaved) DropLostStages(context.Context) (int, error) { return 0, nil }

func (f *fakeSaved) SnapshotBundle(_ context.Context, member, name string) (string, bool, error) {
	b, ok := f.bundles[member+"/"+name]
	if f.anyBundle {
		b, ok = "com.demo.App", true
	}
	return b, ok, f.err
}

func (f *fakeSaved) Save(_ context.Context, r *ports.SnapshotSave) (ports.CloneReport, error) {
	f.calls = append(f.calls, "")
	f.saves = append(f.saves, *r)
	replaced := r.Replace
	return ports.CloneReport{CloneMode: "copy", Method: "copy", Files: 2, Bytes: 20, Replaced: &replaced}, f.err
}

func (f *fakeSaved) Restore(ctx context.Context, r *ports.SnapshotRestore) (ports.CloneReport, error) {
	f.restores = append(f.restores, *r)
	f.calls = append(f.calls, r.Device)
	if busy, err := r.InUse(ctx); err != nil || busy {
		f.inUseSeen = true
		return ports.CloneReport{}, &ports.SavedError{Kind: "busy", Message: "the target app data is in use", Step: nextstep.Frostline("status")}
	}
	return ports.CloneReport{CloneMode: "copy", Method: "copy", Files: 2}, f.err
}

func (f *fakeSaved) Remove(_ context.Context, member, name string) error {
	f.removed = append(f.removed, member+"/"+name)
	delete(f.bundles, member+"/"+name)
	return f.err
}

func savedReads() Reads {
	apps := []lifecycle.App{{Name: "alice/Demo", Path: "/apps/alice/Demo.app", Owner: strptr("alice"), Display: "Demo", BundleID: strptr("com.demo.App")}}
	return Reads{Now: nowFn,
		Apps:     func() ([]lifecycle.App, error) { return apps, nil },
		Sessions: func(context.Context) (map[string]json.RawMessage, error) { return map[string]json.RawMessage{}, nil },
		Judge:    func() service.Judge { return service.Judge{} }}
}

func strptr(s string) *string { return &s }

func team(t *testing.T, verb, args string, out *statusOut) *service.Request {
	t.Helper()
	return memberCall(t, verb, args, "", out, wire.OutputJSON)
}

func TestStateClearRefusesWhatItWillNotErase(t *testing.T) {
	t.Parallel()
	for _, args := range []string{
		`{"action":"clear"}`,                        // no app, no --all
		`{"action":"clear","all":true,"app":"App"}`, // both
		`{"action":"clear","app":"/etc"}`,           // a path
		`{"action":"clear","app":"../x.app"}`,
		`{"action":"clear","app":"~/App.app"}`,
	} {
		f := &fakeSaved{}
		h := &State{Reads: savedReads(), Saved: f}
		var out statusOut
		reply, err := h.clear(t.Context(), team(t, "state clear", args, &out))
		if err != nil || reply.Code != 2 || reply.Err == nil || len(f.cleared) != 0 {
			t.Fatalf("%s: %+v %v", args, reply, err)
		}
		if obj := jsonOut(t, &out); obj["error"] != "usage" || obj["ok"] != false || obj["cmd"] != "state clear" {
			t.Fatalf("%s: %v", args, obj)
		}
	}
}

func TestStateClearRefusesAnAppThatIsRunningAndAnUnnamedStore(t *testing.T) {
	t.Parallel()
	store := "/s/appdata/alice/com.demo.App"
	f := &fakeSaved{stores: []appdata.Store{{Key: "alice", Bundle: "com.demo.App", Path: store, Saved: true}}}
	live := `{"id":"s1","device":"alice","state":"ready","prefix":"/s/dn-aaaaaa/p","t_up":1000,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5,"app_data":{"store":"` + store + `"}}`
	reads := psReads(t, map[string]string{"alice": live})
	base := savedReads()
	reads.Apps = base.Apps
	h := &State{Reads: reads, Saved: f}
	var out statusOut
	c := team(t, "state clear", `{"action":"clear","app":"com.demo.App"}`, &out)
	c.Device = "alice"
	reply, err := h.clear(t.Context(), c)
	if err != nil || reply.Code == 0 || len(f.cleared) != 0 {
		t.Fatalf("%+v %v %v %s", reply, err, f.cleared, out.String())
	}
	if obj := jsonOut(t, &out); obj["error"] != "busy" || obj["message"] != "com.demo.App is running on device alice: its data can be erased once it is down" ||
		obj["next"] != "frostline --device alice status" {
		t.Fatalf("%v", obj)
	}
	out.Reset()
	c = team(t, "state clear", `{"action":"clear","app":"com.nothing.Here"}`, &out)
	c.Device = "alice"
	if reply, err = h.clear(t.Context(), c); err != nil || reply.Code != 0 {
		t.Fatalf("%+v %v", reply, err)
	}
	if obj := jsonOut(t, &out); obj["note"] != "no saved data for com.nothing.Here on device alice" || len(f.cleared) != 0 {
		t.Fatalf("%v", obj)
	}
}

// The runtime's own apps are in no registry: the names `up` starts them by name their saved data too.
func TestStateClearFindsTheRuntimesOwnAppsByTheNamesUpTakes(t *testing.T) {
	t.Parallel()
	for name, bundle := range map[string]string{"settings": "com.apple.Preferences", "iOS Settings": "com.apple.Preferences", "Safari": "com.apple.mobilesafari"} {
		f := &fakeSaved{stores: []appdata.Store{{Key: "alice", Bundle: bundle, Path: "/s/appdata/alice/" + bundle, Saved: true}}}
		h := &State{Reads: savedReads(), Saved: f}
		var out statusOut
		c := team(t, "state clear", fmt.Sprintf(`{"action":"clear","app":%q}`, name), &out)
		c.Device = "alice"
		if reply, err := h.clear(t.Context(), c); err != nil || reply.Code != 0 || !slices.Equal(f.cleared, []ports.StoreRef{{Key: "alice", Bundle: bundle}}) {
			t.Fatalf("%s: %+v %v %v %s", name, reply, err, f.cleared, out.String())
		}
	}
}

// A part of a name erases nothing, and a word that is no app and no bundle id is refused: "ok, nothing saved" would hide the slip.
func TestStateClearRefusesAWordThatNamesNothing(t *testing.T) {
	t.Parallel()
	for _, name := range []string{"Dem", "emo", "setings", "Gone.app"} {
		f := &fakeSaved{stores: []appdata.Store{{Key: "alice", Bundle: "com.demo.App", Path: "/s/appdata/alice/com.demo.App", Saved: true}}}
		h := &State{Reads: savedReads(), Saved: f}
		var out statusOut
		c := team(t, "state clear", fmt.Sprintf(`{"action":"clear","app":%q}`, name), &out)
		c.Device = "alice"
		reply, err := h.clear(t.Context(), c)
		if err != nil || reply.Code == 0 || len(f.cleared) != 0 {
			t.Fatalf("%s: %+v %v %v %s", name, reply, err, f.cleared, out.String())
		}
		if obj := jsonOut(t, &out); obj["error"] != "not-found" || obj["next"] != "frostline --device alice state list" {
			t.Fatalf("%s: %v", name, obj)
		}
	}
}

func TestStateClearHandsTheKeychainWordToTheErase(t *testing.T) {
	t.Parallel()
	f := &fakeSaved{stores: []appdata.Store{{Key: "bob-dev", Bundle: "com.demo.App"}, {Key: "bob-dev", Bundle: "com.other.App"}, {Key: "default", Bundle: "com.x"}}}
	h := &State{Reads: savedReads(), Saved: f}
	var out statusOut
	c := memberCall(t, "state clear", `{"action":"clear","all":true,"keep_keychain":true}`, "", &out, wire.OutputJSON)
	c.Device = "bob-dev"
	if reply, err := h.clear(t.Context(), c); err != nil || reply.Code != 0 {
		t.Fatalf("%+v %v %s", reply, err, out.String())
	}
	if len(f.cleared) != 2 || f.cleared[0].Key != "bob-dev" || !f.keep[0] || f.forced[0] || f.forced[1] {
		t.Fatalf("%v %v %v", f.cleared, f.keep, f.forced)
	}
}

func TestStateSnapshotVerbsRefuseNamesAndAppsThatCouldReachAPath(t *testing.T) {
	t.Parallel()
	for _, c := range []struct{ verb, args string }{
		{"state rm", `{"action":"rm","name":"../other"}`},
		{"state rm", `{"action":"rm","name":"a/b"}`},
		{"state save", `{"action":"save","name":".hidden","app":"Demo"}`},
		{"state save", `{"action":"save","name":"` + strings.Repeat("a", 65) + `","app":"Demo"}`},
		{"state save", `{"action":"save","name":"ok","app":"/etc/passwd"}`},
		{"state save", `{"action":"save","name":"ok","app":"../App.app"}`},
		{"state save", `{"action":"save","name":"ok"}`},
		{"state restore", `{"action":"restore","name":"a b"}`},
	} {
		f := &fakeSaved{}
		h := &State{Reads: savedReads(), Saved: f}
		var out statusOut
		call := team(t, c.verb, c.args, &out)
		var reply service.Reply
		var err error
		switch c.verb {
		case "state rm":
			reply, err = h.rm(t.Context(), call)
		case "state save":
			reply, err = h.save(t.Context(), call)
		default:
			reply, err = h.restore(t.Context(), call)
		}
		if err != nil || reply.Code != 2 || len(f.saves)+len(f.removed)+len(f.restores) != 0 {
			t.Fatalf("%s %s: %+v %v", c.verb, c.args, reply, err)
		}
	}
}

func TestStateListIsOneReplyOfTheDataAndTheSnapshotsAndTheQuota(t *testing.T) {
	t.Parallel()
	bundle := "com.demo.App"
	f := &fakeSaved{quota: appdata.Quota{Count: 16, MiB: 8192}, snapshots: map[string][]appdata.Snapshot{
		"local": {{Name: "fresh", Bundle: &bundle, Bytes: 1000000}}},
		stores:  []appdata.Store{{Key: "alice", Bundle: bundle, Path: "/s/appdata/alice/com.demo.App", Saved: true}},
		bundles: map[string]string{"local/fresh": bundle}}
	h := &State{Reads: savedReads(), Saved: f}
	var out statusOut
	c := team(t, "state list", `{}`, &out)
	c.Output = wire.OutputHuman
	if reply, err := h.list(t.Context(), c); err != nil || reply.Code != 0 || !strings.Contains(out.String(), "fresh") || !strings.Contains(out.String(), bundle) {
		t.Fatalf("%+v %v %q", reply, err, out.String())
	}
	out.Reset()
	_, _ = h.list(t.Context(), team(t, "state list", `{}`, &out))
	obj := jsonOut(t, &out)
	q, _ := obj["quota"].(map[string]any)
	data, _ := obj["data"].([]any)
	snaps, _ := obj["snapshots"].([]any)
	if obj["cmd"] != "state list" || obj["count"] != 1.0 || q["max_count"] != 16.0 || q["max_mib"] != 8192.0 || len(data) != 1 || len(snaps) != 1 ||
		obj["next"] != nil || !strings.HasPrefix(fmt.Sprint(obj["hint"]), "`state rm`") {
		t.Fatalf("%v", obj)
	}
}

// state list merges the listing of an erasable store (it was `data list`: exempt) with the caller's snapshots (`snapshot list`: owner
// gated). It must show the snapshots of the caller only, and the data of the device a call names (a pinned token's) only: no other
// member's data or snapshots.
func TestStateListShowsNeitherAnotherMembersSnapshotsNorAnotherDevicesData(t *testing.T) {
	t.Parallel()
	bundle := "com.demo.App"
	f := &fakeSaved{quota: appdata.Quota{Count: 16, MiB: 8192}, snapshots: map[string][]appdata.Snapshot{
		"local":   {{Name: "mine", Bundle: &bundle, Bytes: 10}},
		"mallory": {{Name: "mallorys-login", Bundle: &bundle, Bytes: 10}},
		"bob":     {{Name: "bobs", Bundle: &bundle, Bytes: 10}}},
		stores: []appdata.Store{{Key: "alice", Bundle: bundle, Path: "/s/appdata/alice/com.demo.App"}, {Key: "u1002-a", Bundle: "com.bob.App", Path: "/s/appdata/u1002-a/com.bob.App"}}}
	h := &State{Reads: savedReads(), Saved: f}
	var out statusOut
	c := team(t, "state list", `{}`, &out)
	c.Device = "alice"
	if reply, err := h.list(t.Context(), c); err != nil || reply.Code != 0 {
		t.Fatalf("%+v %v %q", reply, err, out.String())
	}
	body := out.String()
	for _, secret := range []string{"mallorys-login", "bobs", "com.bob.App", "u1002-a"} {
		if strings.Contains(body, secret) {
			t.Errorf("state list shows %q to a caller who may not see it: %s", secret, body)
		}
	}
	if !strings.Contains(body, "mine") || !strings.Contains(body, "com.demo.App") {
		t.Errorf("state list leaves out the caller's own: %s", body)
	}
}

func TestStateRmAndTheSnapshotsAreTheCallersOwn(t *testing.T) {
	t.Parallel()
	bundle := "com.demo.App"
	f := &fakeSaved{quota: appdata.Quota{Count: 16, MiB: 8192}, snapshots: map[string][]appdata.Snapshot{
		"local": {{Name: "fresh", Bundle: &bundle, Bytes: 1000000}}},
		bundles: map[string]string{"local/fresh": bundle, "bob/bobs": bundle}}
	h := &State{Reads: savedReads(), Saved: f}
	var out statusOut
	reply, err := h.rm(t.Context(), team(t, "state rm", `{"action":"rm","name":"bobs"}`, &out))
	if err != nil || reply.Code == 0 || len(f.removed) != 0 { // the caller has no snapshot of that name: it is not found, and bob's is untouched
		t.Fatalf("%+v %v %v", reply, err, f.removed)
	}
	if obj := jsonOut(t, &out); obj["error"] != "not-found" || obj["message"] != "no snapshot called bobs" {
		t.Fatalf("%v", obj)
	}
	out.Reset()
	if reply, err = h.rm(t.Context(), team(t, "state rm", `{"action":"rm","name":"fresh"}`, &out)); err != nil || reply.Code != 0 {
		t.Fatalf("%+v %v", reply, err)
	}
	if obj := jsonOut(t, &out); obj["removed"] != "fresh" || obj["action"] != "rm" || len(f.removed) != 1 || f.removed[0] != "local/fresh" {
		t.Fatalf("%v %v", obj, f.removed)
	}
}

func TestStateSaveAndRestoreAskTheSavedDataForTheCallersOwnStore(t *testing.T) {
	t.Parallel()
	f := &fakeSaved{bundles: map[string]string{"local/login": "com.demo.App"}}
	h := &State{Reads: savedReads(), Saved: f}
	var out statusOut
	c := team(t, "state save", `{"action":"save","name":"login","app":"Demo","replace":true}`, &out)
	c.Device = "alice"
	if reply, err := h.save(t.Context(), c); err != nil || reply.Code != 0 || len(f.saves) != 1 {
		t.Fatalf("%+v %v %s", reply, err, out.String())
	}
	if s := f.saves[0]; s.Member != "local" || s.Name != "login" || s.App != "Demo" || s.From != (ports.StoreRef{Key: "alice", Bundle: "com.demo.App"}) || !s.Replace {
		t.Fatalf("%+v", s)
	}
	obj := jsonOut(t, &out)
	if obj["cmd"] != "state save" || obj["action"] != "save" || obj["snapshot"] != "login" || obj["bundle_id"] != "com.demo.App" || obj["device"] != "alice" || obj["replaced"] != true {
		t.Fatalf("%v", obj)
	}
	out.Reset()
	c = team(t, "state restore", `{"action":"restore","name":"login"}`, &out)
	c.Device = "alice-2"
	if reply, err := h.restore(t.Context(), c); err != nil || reply.Code != 0 || len(f.restores) != 1 {
		t.Fatalf("%+v %v %s", reply, err, out.String())
	}
	if r := f.restores[0]; r.Member != "local" || r.Name != "login" || r.Device != "alice-2" || r.Into != (ports.StoreRef{Key: "alice-2", Bundle: "com.demo.App"}) {
		t.Fatalf("%+v", r)
	}
	out.Reset()
	c = team(t, "state restore", `{"action":"restore","name":"nothing"}`, &out)
	reply, _ := h.restore(t.Context(), c)
	if obj := jsonOut(t, &out); reply.Code == 0 || obj["error"] != "not-found" || obj["next"] != "frostline state list" {
		t.Fatalf("%+v %v", reply, obj)
	}
}

func TestASavedRefusalIsAnsweredAsTheCLIAnsweredIt(t *testing.T) {
	t.Parallel()
	f := &fakeSaved{err: &ports.SavedError{Kind: "usage", Message: "the saved data exceeds the limit of 1048576 bytes", Bytes: 3145728, Limit: 1048576,
		Step: nextstep.Words("retry with a smaller app (the data is at least 3145728 bytes)")}}
	h := &State{Reads: savedReads(), Saved: f}
	var out statusOut
	c := team(t, "state save", `{"action":"save","name":"x","app":"Demo"}`, &out)
	c.Device = "alice"
	reply, err := h.save(t.Context(), c)
	obj := jsonOut(t, &out)
	if err != nil || reply.Code != 2 || obj["error"] != "usage" || obj["bytes"] != 3145728.0 || obj["limit"] != 1048576.0 || obj["next"] != nil || !strings.HasPrefix(obj["hint"].(string), "retry with a smaller app") { //nolint:forcetypeassert // a test reads the JSON it asked for
		t.Fatalf("%+v %v %v", reply, err, obj)
	}
	var saved *ports.SavedError
	if !errors.As(f.err, &saved) {
		t.Fatal("setup")
	}
}

func nowFn() time.Time { return time.Unix(1000, 0) }

// A Code Mode run never lists, restores, removes or overwrites a snapshot another agent session saved (the device custody rule for
// records, service.Caller.Foreign). Its own session's and one no session saved are its; a shell call reaches them all. A save
// records the saving session.
func TestStateSnapshotsOfAnotherSessionAreNotACodeModeRuns(t *testing.T) {
	t.Parallel()
	bundle := "com.demo.App"
	f := &fakeSaved{quota: appdata.Quota{Count: 16, MiB: 8192}, snapshots: map[string][]appdata.Snapshot{"local": {
		{Name: "theirs", Bundle: &bundle, Bytes: 10, Session: "sessb"},
		{Name: "mine", Bundle: &bundle, Bytes: 20, Session: "sessa"},
		{Name: "shell", Bundle: &bundle, Bytes: 40},
	}}, bundles: map[string]string{"local/theirs": bundle, "local/mine": bundle, "local/shell": bundle}}
	h := &State{Reads: savedReads(), Saved: f}
	run := func(verb, args string, origin wire.Origin, session string) (service.Reply, map[string]any) {
		t.Helper()
		var out statusOut
		c := team(t, verb, args, &out)
		c.Origin, c.Session, c.Device = origin, session, "a-sessa"
		c.RunOwnerOnly = origin == wire.OriginCodeMode
		var reply service.Reply
		var err error
		switch verb {
		case "state list":
			reply, err = h.list(t.Context(), c)
		case "state restore":
			reply, err = h.restore(t.Context(), c)
		case "state rm":
			reply, err = h.rm(t.Context(), c)
		case "state save":
			reply, err = h.save(t.Context(), c)
		}
		if err != nil {
			t.Fatal(err)
		}
		return reply, jsonOut(t, &out)
	}
	_, listed := run("state list", `{"action":"list"}`, wire.OriginCodeMode, "sessa")
	var names []string
	rows, _ := listed["snapshots"].([]any)
	for _, row := range rows {
		fields, _ := row.(map[string]any)
		name, _ := fields["name"].(string)
		names = append(names, name)
	}
	if !slices.Equal(names, []string{"mine", "shell"}) || listed["count"] != 2.0 || listed["bytes"] != 60.0 {
		t.Fatalf("a Code Mode run of sessa listed %v (%v)", names, listed)
	}
	if quota, _ := listed["quota"].(map[string]any); quota["used_count"] != 3.0 {
		t.Fatalf("the quota is the account's: %v", quota)
	}
	for _, refused := range []struct{ verb, args string }{
		{"state restore", `{"action":"restore","name":"theirs"}`},
		{"state rm", `{"action":"rm","name":"theirs"}`},
		{"state save", `{"action":"save","name":"theirs","app":"Demo","replace":true}`},
	} {
		for _, session := range []string{"sessa", ""} {
			reply, obj := run(refused.verb, refused.args, wire.OriginCodeMode, session)
			if reply.Code == 0 || obj["error"] != "permission" || obj["refused_by"] != "custody" ||
				!strings.Contains(fmt.Sprint(obj["message"]), "snapshot theirs belongs to another agent session") ||
				strings.Contains(fmt.Sprint(obj["message"]), "sessb") { // the owner is never named (REVIEW-2006b H5)
				t.Errorf("%s from session %q: %+v %v", refused.verb, session, reply, obj)
			}
		}
	}
	if len(f.restores)+len(f.removed)+len(f.saves) != 0 {
		t.Fatalf("a refused call reached the saved data: %v %v %v", f.restores, f.removed, f.saves)
	}
	for _, name := range []string{"mine", "shell"} {
		if reply, obj := run("state restore", `{"action":"restore","name":"`+name+`"}`, wire.OriginCodeMode, "sessa"); reply.Code != 0 {
			t.Errorf("restore %s from sessa: %v", name, obj)
		}
	}
	if reply, obj := run("state rm", `{"action":"rm","name":"mine"}`, wire.OriginCodeMode, "sessa"); reply.Code != 0 ||
		strings.Contains(fmt.Sprint(obj["snapshots"]), "theirs") || obj["count"] != 2.0 { // REVIEW-2008 J4: rm's listing is list's
		t.Errorf("sessa's rm of its own snapshot listed another session's: %v", obj)
	}
	if reply, obj := run("state rm", `{"action":"rm","name":"theirs"}`, wire.OriginCLI, ""); reply.Code != 0 {
		t.Errorf("a shell call could not remove theirs: %v", obj)
	}
	if reply, obj := run("state save", `{"action":"save","name":"new","app":"Demo"}`, wire.OriginCodeMode, "sessa"); reply.Code != 0 ||
		len(f.saves) != 1 || f.saves[0].Session != "sessa" {
		t.Fatalf("a save did not record its session: %v %+v", obj, f.saves)
	}
}

// A call through a token pinned to a device lists, restores, removes and overwrites only the snapshots saved from that device: one
// saved from another device, and one whose receipt records no device (an older snapshot), are refused as the pin's, with no
// change to the saved data. Neither the agent mark nor its absence opens them, a pinned call naming no device reaches none, and an
// unpinned member's call reaches every one as before.
func TestStateSnapshotsOfAnotherDeviceAreNotAPinnedTokens(t *testing.T) {
	t.Parallel()
	bundle := "com.demo.App"
	snaps := []appdata.Snapshot{
		{Name: "other", Bundle: &bundle, Bytes: 10, Device: "alice-1"},
		{Name: "mine", Bundle: &bundle, Bytes: 20, Device: "alice-2"},
		{Name: "old", Bundle: &bundle, Bytes: 40},
	}
	fresh := func() *fakeSaved {
		return &fakeSaved{quota: appdata.Quota{Count: 16, MiB: 8192}, snapshots: map[string][]appdata.Snapshot{"local": snaps},
			bundles: map[string]string{"local/other": bundle, "local/mine": bundle, "local/old": bundle}}
	}
	type call struct {
		device       wire.DeviceID
		verb, args   string
		pinned, mark bool
	}
	run := func(f *fakeSaved, k call) (service.Reply, map[string]any) {
		t.Helper()
		h := &State{Reads: savedReads(), Saved: f}
		var out statusOut
		c := team(t, k.verb, k.args, &out)
		c.Origin, c.Device, c.Pinned, c.RunOwnerOnly = wire.OriginServe, k.device, k.pinned, k.mark
		handle := map[string]func(context.Context, *service.Request) (service.Reply, error){
			"state list": h.list, "state restore": h.restore, "state rm": h.rm, "state save": h.save}[k.verb]
		reply, err := handle(t.Context(), c)
		if err != nil {
			t.Fatal(err)
		}
		return reply, jsonOut(t, &out)
	}
	listed := func(obj map[string]any) []string {
		var names []string
		rows, _ := obj["snapshots"].([]any)
		for _, row := range rows {
			fields, _ := row.(map[string]any)
			name, _ := fields["name"].(string)
			names = append(names, name)
		}
		return names
	}
	verbs := []struct{ verb, args string }{
		{"state restore", `{"action":"restore","name":"%s"}`},
		{"state rm", `{"action":"rm","name":"%s"}`},
		{"state save", `{"action":"save","name":"%s","app":"Demo","replace":true}`},
	}
	for _, mark := range []bool{false, true} {
		_, obj := run(fresh(), call{"alice-2", "state list", `{"action":"list"}`, true, mark})
		if names := listed(obj); !slices.Equal(names, []string{"mine"}) || obj["count"] != 1.0 || obj["bytes"] != 20.0 {
			t.Errorf("a pinned list (agent mark %v) showed %v (%v)", mark, names, obj)
		}
		if quota, _ := obj["quota"].(map[string]any); quota["used_count"] != 3.0 {
			t.Errorf("the quota is the account's: %v", quota)
		}
		for _, v := range verbs {
			for _, name := range []string{"other", "old"} {
				f := fresh()
				reply, obj := run(f, call{"alice-2", v.verb, fmt.Sprintf(v.args, name), true, mark})
				if reply.Code == 0 || obj["error"] != "permission" || obj["refused_by"] != "pin" ||
					!strings.Contains(fmt.Sprint(obj["message"]), "snapshot "+name+" was not saved from device alice-2") {
					t.Errorf("pinned %s %s (agent mark %v): %+v %v", v.verb, name, mark, reply, obj)
				}
				if len(f.restores)+len(f.removed)+len(f.saves) != 0 {
					t.Errorf("pinned %s %s reached the saved data: %v %v %v", v.verb, name, f.restores, f.removed, f.saves)
				}
			}
			f := fresh()
			if reply, obj := run(f, call{"alice-2", v.verb, fmt.Sprintf(v.args, "mine"), true, mark}); reply.Code != 0 ||
				len(f.restores)+len(f.removed)+len(f.saves) != 1 {
				t.Errorf("pinned %s of its own device's snapshot (agent mark %v): %+v %v", v.verb, mark, reply, obj)
			}
		}
	}
	if _, obj := run(fresh(), call{"", "state list", `{"action":"list"}`, true, false}); len(listed(obj)) != 0 {
		t.Errorf("a pinned call naming no device listed %v", listed(obj))
	}
	if reply, obj := run(fresh(), call{"", "state restore", `{"action":"restore","name":"old"}`, true, false}); reply.Code == 0 || obj["refused_by"] != "pin" {
		t.Errorf("a pinned call naming no device restored a snapshot of no device: %+v %v", reply, obj)
	}
	if _, obj := run(fresh(), call{"alice-2", "state list", `{"action":"list"}`, false, false}); !slices.Equal(listed(obj), []string{"other", "mine", "old"}) {
		t.Errorf("an unpinned list showed %v", listed(obj))
	}
	for _, v := range verbs {
		for _, name := range []string{"other", "old", "mine"} {
			if reply, obj := run(fresh(), call{"alice-2", v.verb, fmt.Sprintf(v.args, name), false, false}); reply.Code != 0 {
				t.Errorf("unpinned %s %s: %+v %v", v.verb, name, reply, obj)
			}
		}
	}
}

// A pinned call whose device is auto or default (a token stored before serve refused such a pin) reaches none of the snapshots
// saved from the device started without --device, whose data key both share; an unpinned call on either reaches them.
func TestAPinToTheUnnamedDeviceReachesNoSnapshot(t *testing.T) {
	t.Parallel()
	bundle := "com.demo.App"
	snaps := []appdata.Snapshot{{Name: "solo", Bundle: &bundle, Device: "default"}, {Name: "mine", Bundle: &bundle, Device: "alice-2"}}
	run := func(verb, args string, device wire.DeviceID, pinned bool) (*fakeSaved, service.Reply, map[string]any) {
		t.Helper()
		f := &fakeSaved{quota: appdata.Quota{Count: 16, MiB: 8192}, snapshots: map[string][]appdata.Snapshot{"local": snaps},
			bundles: map[string]string{"local/solo": bundle, "local/mine": bundle}}
		h := &State{Reads: savedReads(), Saved: f}
		var out statusOut
		c := team(t, verb, args, &out)
		c.Origin, c.Device, c.Pinned = wire.OriginServe, device, pinned
		handle := map[string]func(context.Context, *service.Request) (service.Reply, error){"state list": h.list, "state restore": h.restore}[verb]
		reply, err := handle(t.Context(), c)
		if err != nil {
			t.Fatal(err)
		}
		return f, reply, jsonOut(t, &out)
	}
	for _, device := range []wire.DeviceID{"auto", "default"} {
		if _, _, obj := run("state list", `{"action":"list"}`, device, true); obj["count"] != 0.0 {
			t.Errorf("a call pinned to %s listed %v", device, obj)
		}
		if f, reply, obj := run("state restore", `{"action":"restore","name":"solo"}`, device, true); reply.Code == 0 || obj["refused_by"] != "pin" || len(f.restores) != 0 {
			t.Errorf("a call pinned to %s restored the unnamed device's snapshot: %+v %v", device, reply, obj)
		}
		if f, reply, obj := run("state restore", `{"action":"restore","name":"solo"}`, device, false); reply.Code != 0 || len(f.restores) != 1 {
			t.Errorf("an unpinned call on %s could not restore: %+v %v", device, reply, obj)
		}
	}
}

// The pin marker only takes reach away, so the core honours it from any caller: a member's own Code Mode run (no token, no agent
// session) whose inner call is marked pinned (callerio.PinnedEnv sets wire.Call.Pinned) restores and lists only the call device's
// snapshots and is refused another device's, while the same run unmarked reaches every one. No marked call reaches more.
func TestAMembersOwnRunThatMarksItselfPinnedOnlyLosesReach(t *testing.T) {
	t.Parallel()
	bundle := "com.demo.App"
	snaps := []appdata.Snapshot{{Name: "other", Bundle: &bundle, Device: "alice-1"}, {Name: "mine", Bundle: &bundle, Device: "alice-2"}}
	run := func(verb, args string, pinned bool) (*fakeSaved, service.Reply, map[string]any) {
		t.Helper()
		f := &fakeSaved{quota: appdata.Quota{Count: 16, MiB: 8192}, snapshots: map[string][]appdata.Snapshot{"local": snaps},
			bundles: map[string]string{"local/other": bundle, "local/mine": bundle}}
		h := &State{Reads: savedReads(), Saved: f}
		var out statusOut
		c := team(t, verb, args, &out)
		c.Caller = service.NewCaller(c.Principal, wire.OriginCodeMode, true, pinned, "")
		c.Device = "alice-2"
		handle := map[string]func(context.Context, *service.Request) (service.Reply, error){"state list": h.list, "state restore": h.restore}[verb]
		reply, err := handle(t.Context(), c)
		if err != nil {
			t.Fatal(err)
		}
		return f, reply, jsonOut(t, &out)
	}
	restore := func(name string) string { return `{"action":"restore","name":"` + name + `"}` }
	for _, name := range []string{"other", "mine"} {
		if f, reply, obj := run("state restore", restore(name), false); reply.Code != 0 || len(f.restores) != 1 {
			t.Errorf("the member's own unmarked run could not restore %s: %+v %v", name, reply, obj)
		}
	}
	if f, reply, obj := run("state restore", restore("other"), true); reply.Code == 0 || obj["refused_by"] != "pin" || len(f.restores) != 0 {
		t.Errorf("the member's own marked run restored another device's snapshot: %+v %v", reply, obj)
	}
	if f, reply, obj := run("state restore", restore("mine"), true); reply.Code != 0 || len(f.restores) != 1 {
		t.Errorf("the member's own marked run could not restore its device's snapshot: %+v %v", reply, obj)
	}
	if _, _, obj := run("state list", `{"action":"list"}`, true); obj["count"] != 1.0 {
		t.Errorf("the member's own marked run listed %v", obj)
	}
}

// REVIEW-2008d N5: a person's state restore or clear writes the device's saved data, so it ends every agent session's ended claim
// of that device (the session's end then leaves the person's data alone); an agent's own write and a session keeper's teardown
// keep it.
func TestAPersonsRestoreOrClearEndsAnAgentsEndedClaim(t *testing.T) {
	t.Parallel()
	f := &fakeSaved{bundles: map[string]string{"local/psnap": "com.demo.App"},
		stores: []appdata.Store{{Key: "rs7", Bundle: "com.demo.App"}}}
	h := &State{Reads: savedReads(), Saved: f}
	call := func(verb, args string, agent bool, session string) []string {
		t.Helper()
		var out statusOut
		var released []string
		c := team(t, verb, args, &out)
		c.Device, c.Session = "rs7", session
		if agent {
			c.Origin, c.RunOwnerOnly = wire.OriginCodeMode, true
		}
		c.SetCustody(nil, nil, nil, func(device string) error { released = append(released, device); return nil })
		handle := h.restore
		if verb == "state clear" {
			handle = h.clear
		}
		if reply, err := handle(t.Context(), c); err != nil || reply.Code != 0 {
			t.Fatalf("%s: %+v %v %s", verb, reply, err, out.String())
		}
		return released
	}
	restore, clearAll := `{"action":"restore","name":"psnap"}`, `{"action":"clear","all":true}`
	if got := call("state restore", restore, false, ""); !slices.Equal(got, []string{"rs7"}) {
		t.Errorf("a person's restore into rs7 released %v", got)
	}
	if got := call("state clear", clearAll, false, ""); !slices.Equal(got, []string{"rs7"}) {
		t.Errorf("a person's clear of rs7 released %v", got)
	}
	if got := append(call("state restore", restore, true, "sessa"), call("state clear", clearAll, true, "sessa")...); len(got) != 0 {
		t.Errorf("an agent's own write ended a claim: %v", got)
	}
	// the session keeper's teardown clear carries its session and runs under that session's lock: releasing there waited on the
	// lock under the account's claims lock while the keeper waited on the clear (lab, 12-04: the keeper's clear hung)
	if got := call("state clear", clearAll, false, "sessa"); len(got) != 0 {
		t.Errorf("a session keeper's teardown clear ended a claim: %v", got)
	}
}

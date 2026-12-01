package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/appdata"
	"frostline/domain/lifecycle"
	"frostline/domain/principal"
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
		return ports.CloneReport{}, &ports.SavedError{Kind: "busy", Message: "the target app data is in use", Next: "frostline down"}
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
	return Reads{Now: nowFn, Facts: statusFacts{owners: map[string]string{"alice": "alice", "bob": "bob"}, members: []string{"alice", "bob"}},
		Owners: func(context.Context) (map[string]string, error) {
			return map[string]string{"alice": "alice", "bob": "bob"}, nil
		},
		Apps:     func(string) ([]lifecycle.App, error) { return apps, nil },
		Sessions: func(context.Context) (map[string]json.RawMessage, error) { return map[string]json.RawMessage{}, nil },
		Judge:    func() service.Judge { return service.Judge{} }}
}

func strptr(s string) *string { return &s }

func team(t *testing.T, verb, args, account string, role principal.Role, out *statusOut) *service.Request {
	t.Helper()
	c := memberCall(t, verb, args, role, account, out, wire.OutputJSON)
	c.Team = true
	return c
}

func TestDataRefusesWhatItWillNotErase(t *testing.T) {
	t.Parallel()
	for _, args := range []string{
		`{"action":"clear"}`,                           // no app, no --all
		`{"action":"clear","all":true,"target":"App"}`, // both
		`{"action":"clear","target":"/etc"}`,           // a path
		`{"action":"clear","target":"../x.app"}`,
		`{"action":"clear","target":"~/App.app"}`,
		`{"action":"wipe"}`,
	} {
		f := &fakeSaved{}
		h := &Data{Reads: savedReads(), Saved: f}
		var out statusOut
		reply, err := h.Handle(t.Context(), team(t, "data", args, "alice", principal.RoleMember, &out))
		if err != nil || reply.Code != 2 || reply.Err == nil || len(f.cleared) != 0 {
			t.Fatalf("%s: %+v %v", args, reply, err)
		}
		if obj := jsonOut(t, &out); obj["error"] != "usage" || obj["ok"] != false {
			t.Fatalf("%s: %v", args, obj)
		}
	}
}

func TestAMemberListsOnlyTheirOwnSavedDataAnAdminEvery(t *testing.T) {
	t.Parallel()
	f := &fakeSaved{stores: []appdata.Store{
		{Key: "@alice", Bundle: "com.a.b", Path: "/s/appdata/@alice/com.a.b", Saved: true, Bytes: json.RawMessage(`2500000`), SavedAt: json.RawMessage(`"t"`)},
		{Key: "@alice@alice-2", Bundle: "com.a.c", Path: "/s/appdata/@alice@alice-2/com.a.c"},
		{Key: "@bob", Bundle: "com.b.b", Path: "/s/appdata/@bob/com.b.b"},
	}}
	h := &Data{Reads: savedReads(), Saved: f}
	var out statusOut
	if reply, err := h.Handle(t.Context(), team(t, "data", `{"action":"list"}`, "alice", principal.RoleMember, &out)); err != nil || reply.Code != 0 {
		t.Fatalf("%+v %v", reply, err)
	}
	obj := jsonOut(t, &out)
	rows, _ := obj["data"].([]any)
	if obj["cmd"] != "data" || obj["dir"] != "/s/appdata" || len(rows) != 2 {
		t.Fatalf("%v", obj)
	}
	if first, _ := rows[0].(map[string]any); first["device"] != "@alice" || first["bundle_id"] != "com.a.b" || first["bytes"] != 2500000.0 || first["saved"] != true {
		t.Fatalf("%v", first)
	}
	out.Reset()
	c := team(t, "data", `{"action":"list"}`, "root", principal.RoleService, &out)
	c.Principal.Account = ""
	c.Output = wire.OutputHuman
	if _, err := h.Handle(t.Context(), c); err != nil || strings.Count(out.String(), "\n") < 4 || !strings.Contains(out.String(), "com.b.b") || !strings.Contains(out.String(), "2.5 MB") ||
		!strings.Contains(out.String(), "Erase one: frostline data clear NAME") {
		t.Fatalf("%v %q", err, out.String())
	}
}

// data clear --device X on a device nobody owns and nothing runs is the caller's to erase (it was refused before: authz could not
// decide it without the device's live state); another member's device, and one an old session runs, are not.
func TestDataClearOnADeviceWithNoRecordedOwnerIsAllowedUnlessASessionRunsIt(t *testing.T) {
	t.Parallel()
	f := &fakeSaved{stores: []appdata.Store{{Key: "@alice@scratch", Bundle: "com.demo.App", Path: "/s/appdata/@alice@scratch/com.demo.App", Saved: true}}}
	reads := savedReads()
	h := &Data{Reads: reads, Saved: f}
	var out statusOut
	c := team(t, "data", `{"action":"clear","target":"Demo"}`, "alice", principal.RoleMember, &out)
	c.Device = "scratch"
	reads.Owners = func(context.Context) (map[string]string, error) {
		return map[string]string{"alice": "alice", "bob": "bob"}, nil
	}
	reply, err := h.Handle(t.Context(), c)
	if err != nil || reply.Code != 0 || len(f.cleared) != 1 || f.cleared[0] != (ports.StoreRef{Key: "@alice@scratch", Bundle: "com.demo.App"}) {
		t.Fatalf("%+v %v %v: %s", reply, err, f.cleared, out.String())
	}
	obj := jsonOut(t, &out)
	cleared, _ := obj["cleared"].([]any)
	if row, _ := cleared[0].(map[string]any); len(cleared) != 1 || row["bundle_id"] != "com.demo.App" || row["device"] != "@alice@scratch" || row["cleared"] != true {
		t.Fatalf("%v", obj)
	}
}

// an admin's --force reaches another member's device and erases that member's data, and a device an old session runs belongs to
// the admins (authz refuses another member's device before the handler runs).
func TestDataClearActsForAnAdminsForceAndRefusesADeviceAnOldSessionRuns(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct {
		args, account, device, doc, wantErr string
		role                                principal.Role
		cleared                             int
	}{
		"an admin forces": {args: `{"action":"clear","all":true,"force":true}`, account: "carol", device: "bob", role: principal.RoleAdmin, cleared: 1},
		"an old session": {args: `{"action":"clear","all":true}`, account: "alice", device: "oldie", role: principal.RoleMember, wantErr: "permission",
			doc: `{"id":"s1","device":"oldie","state":"ready","prefix":"/s/dn-aaaaaa/p","t_up":1000,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5}`},
		"an unused device": {args: `{"action":"clear","all":true}`, account: "alice", device: "oldie", role: principal.RoleMember, cleared: 1},
	} {
		f := &fakeSaved{stores: []appdata.Store{{Key: "@bob", Bundle: "com.demo.App", Path: "/s/appdata/@bob/com.demo.App"},
			{Key: "@alice@oldie", Bundle: "com.demo.App", Path: "/s/appdata/@alice@oldie/com.demo.App"}}}
		docs := map[string]string{}
		if tc.doc != "" {
			docs["oldie"] = tc.doc
		}
		reads := psReads(t, docs)
		base := savedReads()
		reads.Facts, reads.Apps = teamFacts{}, base.Apps
		reads.Owners = func(context.Context) (map[string]string, error) {
			return map[string]string{"alice": "alice", "bob": "bob"}, nil
		}
		h := &Data{Reads: reads, Saved: f}
		var out statusOut
		c := team(t, "data", tc.args, tc.account, tc.role, &out)
		c.Device = wire.DeviceID(tc.device)
		reply, err := h.Handle(t.Context(), c)
		if err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		obj := jsonOut(t, &out)
		if tc.wantErr != "" && (reply.Code == 0 || obj["error"] != tc.wantErr || len(f.cleared) != 0) || tc.wantErr == "" && (reply.Code != 0 || len(f.cleared) != tc.cleared) {
			t.Errorf("%s: %+v %v %v", name, reply, obj, f.cleared)
		}
	}
}

func TestDataClearRefusesAnAppThatIsRunningAndAnUnnamedStore(t *testing.T) {
	t.Parallel()
	store := "/s/appdata/@alice/com.demo.App"
	f := &fakeSaved{stores: []appdata.Store{{Key: "@alice", Bundle: "com.demo.App", Path: store, Saved: true}}}
	live := `{"id":"s1","device":"alice","state":"ready","prefix":"/s/dn-aaaaaa/p","t_up":1000,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5,"app_data":{"store":"` + store + `"}}`
	reads := psReads(t, map[string]string{"alice": live})
	base := savedReads()
	reads.Facts, reads.Apps, reads.Owners = base.Facts, base.Apps, base.Owners
	h := &Data{Reads: reads, Saved: f}
	var out statusOut
	c := team(t, "data", `{"action":"clear","target":"com.demo.App"}`, "alice", principal.RoleMember, &out)
	c.Device = "alice"
	reply, err := h.Handle(t.Context(), c)
	if err != nil || reply.Code == 0 || len(f.cleared) != 0 {
		t.Fatalf("%+v %v %v %s", reply, err, f.cleared, out.String())
	}
	if obj := jsonOut(t, &out); obj["error"] != "busy" || obj["message"] != "com.demo.App is running on device @alice; end it first (frostline down)" {
		t.Fatalf("%v", obj)
	}
	out.Reset()
	c = team(t, "data", `{"action":"clear","target":"com.nothing.Here"}`, "alice", principal.RoleMember, &out)
	c.Device = "alice"
	if reply, err = h.Handle(t.Context(), c); err != nil || reply.Code != 0 {
		t.Fatalf("%+v %v", reply, err)
	}
	if obj := jsonOut(t, &out); obj["note"] != "no saved data for com.nothing.Here on device @alice" || len(f.cleared) != 0 {
		t.Fatalf("%v", obj)
	}
}

func TestDataClearHandsTheKeychainAndForceWordsToTheErase(t *testing.T) {
	t.Parallel()
	f := &fakeSaved{stores: []appdata.Store{{Key: "bob-dev", Bundle: "com.demo.App"}, {Key: "bob-dev", Bundle: "com.other.App"}, {Key: "default", Bundle: "com.x"}}}
	reads := savedReads()
	reads.Facts = statusFacts{}
	h := &Data{Reads: reads, Saved: f}
	var out statusOut
	c := memberCall(t, "data", `{"action":"clear","all":true,"keep_keychain":true,"force":true}`, principal.RoleService, "", &out, wire.OutputJSON)
	c.Device = "bob-dev"
	if reply, err := h.Handle(t.Context(), c); err != nil || reply.Code != 0 {
		t.Fatalf("%+v %v %s", reply, err, out.String())
	}
	if len(f.cleared) != 2 || f.cleared[0].Key != "bob-dev" || !f.keep[0] || !f.forced[1] {
		t.Fatalf("%v %v %v", f.cleared, f.keep, f.forced)
	}
}

func TestSnapshotRefusesNamesAndAppsThatCouldReachAPath(t *testing.T) {
	t.Parallel()
	for _, args := range []string{
		`{"action":"rm","snapshot_name":"../other"}`,
		`{"action":"rm","snapshot_name":"a/b"}`,
		`{"action":"save","snapshot_name":".hidden","snapshot_app":"Demo"}`,
		`{"action":"save","snapshot_name":"` + strings.Repeat("a", 65) + `","snapshot_app":"Demo"}`,
		`{"action":"save","snapshot_name":"ok","snapshot_app":"/etc/passwd"}`,
		`{"action":"save","snapshot_name":"ok","snapshot_app":"../App.app"}`,
	} {
		f := &fakeSaved{}
		h := &Snapshot{Reads: savedReads(), Saved: f}
		var out statusOut
		reply, err := h.Handle(t.Context(), team(t, "snapshot", args, "alice", principal.RoleMember, &out))
		if err != nil || reply.Code != 2 || len(f.saves)+len(f.removed) != 0 {
			t.Fatalf("%s: %+v %v", args, reply, err)
		}
	}
}

func TestSnapshotsAreTheMembersOwnAndTheListSaysTheQuota(t *testing.T) {
	t.Parallel()
	bundle := "com.demo.App"
	f := &fakeSaved{quota: appdata.Quota{Count: 16, MiB: 8192}, snapshots: map[string][]appdata.Snapshot{
		"@alice": {{Name: "fresh", Bundle: &bundle, Bytes: 1000000}}, "@bob": {{Name: "bobs", Bundle: &bundle}}},
		bundles: map[string]string{"@alice/fresh": bundle, "@bob/bobs": bundle}}
	h := &Snapshot{Reads: savedReads(), Saved: f}
	var out statusOut
	c := team(t, "snapshot", `{"action":"list"}`, "alice", principal.RoleMember, &out)
	c.Output = wire.OutputHuman
	if reply, err := h.Handle(t.Context(), c); err != nil || reply.Code != 0 || !strings.Contains(out.String(), "fresh") || strings.Contains(out.String(), "bobs") {
		t.Fatalf("%+v %v %q", reply, err, out.String())
	}
	out.Reset()
	_, _ = h.Handle(t.Context(), team(t, "snapshot", `{"action":"list"}`, "alice", principal.RoleMember, &out))
	obj := jsonOut(t, &out)
	if q, _ := obj["quota"].(map[string]any); obj["count"] != 1.0 || q["max_count"] != 16.0 || q["max_mib"] != 8192.0 || obj["next"] != "frostline snapshot rm NAME   (frees one)" {
		t.Fatalf("%v", obj)
	}
	out.Reset()
	reply, err := h.Handle(t.Context(), team(t, "snapshot", `{"action":"rm","snapshot_name":"bobs"}`, "alice", principal.RoleMember, &out))
	if err != nil || reply.Code == 0 || len(f.removed) != 0 { // alice has no snapshot of that name: it is not found, and bob's is untouched
		t.Fatalf("%+v %v %v", reply, err, f.removed)
	}
	if obj := jsonOut(t, &out); obj["error"] != "not-found" || obj["message"] != "no snapshot called bobs" {
		t.Fatalf("%v", obj)
	}
	out.Reset()
	if reply, err = h.Handle(t.Context(), team(t, "snapshot", `{"action":"rm","snapshot_name":"fresh"}`, "alice", principal.RoleMember, &out)); err != nil || reply.Code != 0 {
		t.Fatalf("%+v %v", reply, err)
	}
	if obj := jsonOut(t, &out); obj["removed"] != "fresh" || obj["action"] != "rm" || len(f.removed) != 1 || f.removed[0] != "@alice/fresh" {
		t.Fatalf("%v %v", obj, f.removed)
	}
}

func TestSnapshotSaveAndRestoreAskTheSavedDataForTheCallersOwnStore(t *testing.T) {
	t.Parallel()
	f := &fakeSaved{bundles: map[string]string{"@alice/login": "com.demo.App"}}
	h := &Snapshot{Reads: savedReads(), Saved: f}
	var out statusOut
	c := team(t, "snapshot", `{"action":"save","snapshot_name":"login","snapshot_app":"Demo","force":true,"limit_mib":64}`, "alice", principal.RoleMember, &out)
	c.Device = "alice"
	if reply, err := h.Handle(t.Context(), c); err != nil || reply.Code != 0 || len(f.saves) != 1 {
		t.Fatalf("%+v %v %s", reply, err, out.String())
	}
	if s := f.saves[0]; s.Member != "@alice" || s.Name != "login" || s.App != "Demo" || s.From != (ports.StoreRef{Key: "@alice", Bundle: "com.demo.App"}) || !s.Replace || s.LimitMiB != 64 {
		t.Fatalf("%+v", s)
	}
	obj := jsonOut(t, &out)
	if obj["action"] != "save" || obj["snapshot"] != "login" || obj["bundle_id"] != "com.demo.App" || obj["device"] != "@alice" || obj["replaced"] != true {
		t.Fatalf("%v", obj)
	}
	out.Reset()
	c = team(t, "snapshot", `{"action":"restore","snapshot_name":"login"}`, "alice", principal.RoleMember, &out)
	c.Device = "alice-2"
	if reply, err := h.Handle(t.Context(), c); err != nil || reply.Code != 0 || len(f.restores) != 1 {
		t.Fatalf("%+v %v %s", reply, err, out.String())
	}
	if r := f.restores[0]; r.Member != "@alice" || r.Name != "login" || r.Device != "alice-2" || r.Into != (ports.StoreRef{Key: "@alice@alice-2", Bundle: "com.demo.App"}) {
		t.Fatalf("%+v", r)
	}
	out.Reset()
	c = team(t, "snapshot", `{"action":"restore","snapshot_name":"nothing"}`, "alice", principal.RoleMember, &out)
	reply, _ := h.Handle(t.Context(), c)
	if obj := jsonOut(t, &out); reply.Code == 0 || obj["error"] != "not-found" || obj["next"] != "frostline snapshot list" {
		t.Fatalf("%+v %v", reply, obj)
	}
}

func TestASavedRefusalIsAnsweredAsTheCLIAnsweredIt(t *testing.T) {
	t.Parallel()
	f := &fakeSaved{err: &ports.SavedError{Kind: "usage", Message: "the saved data exceeds the limit of 1048576 bytes", Bytes: 3145728, Limit: 1048576,
		Next: "retry with --limit-mib N (the data is at least 3145728 bytes)"}}
	h := &Snapshot{Reads: savedReads(), Saved: f}
	var out statusOut
	c := team(t, "snapshot", `{"action":"save","snapshot_name":"x","snapshot_app":"Demo"}`, "alice", principal.RoleMember, &out)
	c.Device = "alice"
	reply, err := h.Handle(t.Context(), c)
	obj := jsonOut(t, &out)
	if err != nil || reply.Code != 2 || obj["error"] != "usage" || obj["bytes"] != 3145728.0 || obj["limit"] != 1048576.0 || !strings.HasPrefix(obj["next"].(string), "retry with --limit-mib N") { //nolint:forcetypeassert // a test reads the JSON it asked for
		t.Fatalf("%+v %v %v", reply, err, obj)
	}
	var saved *ports.SavedError
	if !errors.As(f.err, &saved) {
		t.Fatal("setup")
	}
}

func TestTheThreadSnapshotAsksTheRuntimeAndTakesNoOutPath(t *testing.T) {
	t.Parallel()
	var asked float64
	h := &Snapshot{Reads: savedReads(), Saved: &fakeSaved{}}
	h.State = stepReader(func(phase string, flags []string) (map[string]json.RawMessage, error) {
		if phase == "threads" {
			asked = 20
			return map[string]json.RawMessage{"ok": json.RawMessage(`true`), "snapshot": json.RawMessage(`"/runs/r1/stallsnap/1-manual"`), "processes": json.RawMessage(`4`)}, nil
		}
		return nil, errors.New("unexpected " + phase)
	})
	var out statusOut
	reply, err := h.Handle(t.Context(), memberCall(t, "snapshot", `{"out":"/home/bob/x"}`, principal.RoleMember, "alice", &out, wire.OutputJSON))
	if err != nil || reply.Code != 2 || asked != 0 || jsonOut(t, &out)["error"] != "usage" {
		t.Fatalf("%+v %v %v %q", reply, err, asked, out.String())
	}
	out.Reset()
	if reply, err = h.Handle(t.Context(), memberCall(t, "snapshot", `{}`, principal.RoleMember, "alice", &out, wire.OutputJSON)); err != nil || reply.Code != 0 || asked != 20 ||
		jsonOut(t, &out)["snapshot"] != "/runs/r1/stallsnap/1-manual" {
		t.Fatalf("%+v %v %v %q", reply, err, asked, out.String())
	}
}

func nowFn() time.Time { return time.Unix(1000, 0) }

// fillStores gives a Reads the registry, owner and session reads the actions on saved data ask.
func fillStores(r *Reads) {
	base := savedReads()
	r.Apps, r.Owners, r.Sessions, r.Judge = base.Apps, base.Owners, base.Sessions, base.Judge
}

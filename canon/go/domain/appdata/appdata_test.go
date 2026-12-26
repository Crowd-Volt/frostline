//nolint:gosec // a test of the table it reads
package appdata

import (
	"encoding/json"
	"reflect"
	"testing"
)

func TestAMemberListsOnlyTheirOwnKeys(t *testing.T) {
	t.Parallel()
	stores := []Store{{Key: "@alice"}, {Key: "@alice@alice-2"}, {Key: "@alicex"}, {Key: "@alicex@d"}, {Key: "@bob"}, {Key: "default"}}
	keys := func(s []Store) (out []string) {
		for i := range s {
			out = append(out, s[i].Key)
		}
		return out
	}
	if got := keys(VisibleTo(stores, "alice", false)); !reflect.DeepEqual(got, []string{"@alice", "@alice@alice-2"}) {
		t.Errorf("a member: %v", got)
	}
	if len(VisibleTo(stores, "alice", true)) != 6 || len(VisibleTo(stores, "", false)) != 6 {
		t.Error("an admin and a box with no accounts list every store")
	}
}

func TestAnEraseKeepsTheKeychainOnlyWhenAskedAndSharedGroupsUnlessForced(t *testing.T) {
	t.Parallel()
	facts := ClearFacts{HasKeychain: true, Shared: []string{"group.b", "group.a", "group.gone"}, Present: []string{"group.a", "group.b"}}
	for name, tc := range map[string]struct {
		want         ClearPlan
		keep, forced bool
	}{
		"default": {want: ClearPlan{Keep: []string{GroupsRel + "/group.a", GroupsRel + "/group.b"},
			Shared: &SharedNote{Kept: []string{GroupsRel + "/group.a", GroupsRel + "/group.b"}, Groups: []string{"group.a", "group.b", "group.gone"}, Why: SharedWhy}}},
		"keep keychain": {keep: true, want: ClearPlan{Keep: []string{KeychainRel, GroupsRel + "/group.a", GroupsRel + "/group.b"},
			Shared: &SharedNote{Kept: []string{GroupsRel + "/group.a", GroupsRel + "/group.b"}, Groups: []string{"group.a", "group.b", "group.gone"}, Why: SharedWhy}}},
		"forced": {forced: true, want: ClearPlan{Shared: &SharedNote{Deleted: []string{"group.a", "group.b", "group.gone"}}}},
	} {
		if got := PlanClear(&facts, tc.keep, tc.forced); !reflect.DeepEqual(got, tc.want) {
			t.Errorf("%s: %+v want %+v", name, got, tc.want)
		}
	}
	if got := PlanClear(&ClearFacts{HasKeychain: true}, true, false); !reflect.DeepEqual(got, ClearPlan{Keep: []string{KeychainRel}}) {
		t.Errorf("no shared group: %+v", got)
	}
	if got := PlanClear(&ClearFacts{}, true, false); len(got.Keep) != 0 || got.Shared != nil {
		t.Errorf("nothing to keep: %+v", got)
	}
}

func TestSnapshotAndBundleNames(t *testing.T) {
	t.Parallel()
	for name, ok := range map[string]bool{"a": true, "A1-b": true, "0": true, "": false, "-a": false, "a.b": false, "a/b": false, "..": false,
		"a b": false, "ééé": false, "x234567890123456789012345678901234567890123456789012345678901234": true,
		"x2345678901234567890123456789012345678901234567890123456789012345": false} {
		if ValidSnapshotName(name) != ok {
			t.Errorf("snapshot name %q", name)
		}
	}
	for b, ok := range map[string]bool{"com.apple.Foo": true, "a": true, "": false, "-a": false, "a..b": false, "a/b": false} {
		if ValidBundleID(b) != ok {
			t.Errorf("bundle %q", b)
		}
	}
	for b, ok := range map[string]bool{"com.apple.Foo": true, "com..loopkit.Loop": true, "": false, "..": false, ".a": false, "a/b": false,
		"x; touch /tmp/pwned #": false, "a$(id)": false, "a\nb": false} {
		if IsBundleIdentifier(b) != ok {
			t.Errorf("bundle identifier %q", b)
		}
	}
}

func TestTheListingIsTheQuotaAndWhatToDoNext(t *testing.T) {
	t.Parallel()
	empty := List(nil, DefaultQuota)
	if empty.Next != "frostline state save NAME --app APP   (after frostline down)" || empty.Count != 0 || empty.Snapshots == nil {
		t.Errorf("%v", empty)
	}
	b := "com.x"
	rows := []Snapshot{{Name: "a", Bundle: &b, Bytes: 3 << 19}, {Name: "b", Bundle: &b, Bytes: 1 << 20}}
	got := List(rows, Quota{Count: 4, MiB: 100})
	if got.Next != "frostline state rm NAME   (frees one)" || got.Bytes != 5<<19 || got.Quota.UsedMiB != 2.5 || got.Quota.MaxCount != 4 {
		t.Errorf("%v", got)
	}
	raw, _ := json.Marshal(rows[0])
	if string(raw) != `{"bundle_id":"com.x","name":"a","saved_at":null,"clone_mode":null,"bytes":1572864,"files":0}` {
		t.Errorf("%s", raw)
	}
}

func TestASaveNeedsForceToReplaceAndStaysUnderTheQuota(t *testing.T) {
	t.Parallel()
	rows := []Snapshot{{Name: "a", Bytes: 6 << 20}, {Name: "b", Bytes: 2 << 20}}
	q := Quota{Count: 3, MiB: 10}
	if d := Save(rows, "c", "App", false, q); d.Refusal != nil || d.Replace || d.Left != 2<<20 {
		t.Errorf("new: %+v", d)
	}
	if d := Save(rows, "a", "My App", false, q); d.Refusal == nil || d.Refusal.Class != "usage" || d.Refusal.Message != "snapshot a already exists" ||
		d.Refusal.Next != "frostline state save a --app 'My App' --replace   (replaces it), or frostline state rm a" {
		t.Errorf("exists: %+v", d)
	}
	if d := Save(rows, "a", "App", true, q); d.Refusal != nil || !d.Replace || d.Left != 8<<20 {
		t.Errorf("replace: %+v", d)
	}
	if d := Save(append(rows, Snapshot{Name: "c"}), "d", "App", false, q); d.Refusal == nil || d.Refusal.Class != "full" ||
		d.Refusal.Message != "you hold 3 snapshots (8 MiB): the quota is 3 snapshots and 10 MiB of saved data" {
		t.Errorf("count: %+v", d)
	}
	if d := Save([]Snapshot{{Name: "a", Bytes: 10 << 20}}, "b", "App", false, q); d.Refusal == nil || d.Refusal.Class != "full" {
		t.Errorf("bytes: %+v", d)
	}
}

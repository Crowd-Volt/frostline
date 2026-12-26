//go:build linux

//nolint:gosec,gocritic // fixtures of saved homes: the modes written are the ones the saved data keeps
package saveddata

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"

	"golang.org/x/sys/unix"

	"frostline/domain/appdata"
	"frostline/ports"
)

const bundle = "com.example.Demo"

type rig struct {
	data  Data
	t     *testing.T
	state string
}

func newRig(t *testing.T) *rig {
	t.Helper()
	state := t.TempDir()
	r := &rig{t: t, state: state, data: Data{State: state, Getenv: func(string) string { return "" }}}
	r.seed("@bob", bundle)
	return r
}

func (r *rig) store(key, b string) string { return filepath.Join(r.state, "appdata", key, b) }

func (r *rig) write(path, text string) {
	r.t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		r.t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(text), 0o644); err != nil {
		r.t.Fatal(err)
	}
}

// seed is a saved home: a document, a keychain, a plain link inside the home, and the store's record.
func (r *rig) seed(key, b string) {
	r.t.Helper()
	store := r.store(key, b)
	r.write(filepath.Join(store, "home", "Documents", "login.json"), `{"token": "t-123"}`)
	r.write(filepath.Join(store, "home", "Library", "Keychains", "keychain.db"), "kc")
	if err := os.Symlink("Documents/login.json", filepath.Join(store, "home", "latest")); err != nil {
		r.t.Fatal(err)
	}
	r.write(filepath.Join(store, "meta.json"), `{"saved_at":"2026-12-01T00:00:00Z","files":2,"bytes":20}`)
}

func (r *rig) save(name string, force bool) (ports.CloneReport, error) {
	return r.data.Save(context.Background(), &ports.SnapshotSave{Member: "@bob", Name: name, App: "Demo", From: ports.StoreRef{Key: "@bob", Bundle: bundle}, Replace: force})
}

func savedKind(t *testing.T, err error) *ports.SavedError {
	t.Helper()
	var saved *ports.SavedError
	if !errors.As(err, &saved) {
		t.Fatalf("not a saved-data refusal: %v", err)
	}
	return saved
}

func (r *rig) names(member string) []string {
	rows, err := r.data.Snapshots(context.Background(), member)
	if err != nil {
		r.t.Fatal(err)
	}
	var out []string
	for i := range rows {
		out = append(out, rows[i].Name)
	}
	return out
}

func TestStoresListWhatIsSavedWithItsRecord(t *testing.T) {
	t.Parallel()
	r := newRig(t)
	r.seed("default", "com.other")
	if err := os.MkdirAll(filepath.Join(r.state, "appdata", "@bob", ".hidden"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(r.state, "appdata", "@bob", "com.empty"), 0o700); err != nil {
		t.Fatal(err)
	}
	stores, err := r.data.Stores(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	if len(stores) != 3 {
		t.Fatalf("%v", stores)
	}
	var got []string
	for i := range stores {
		got = append(got, stores[i].Key+"/"+stores[i].Bundle)
	}
	if strings.Join(got, ",") != "@bob/com.empty,@bob/"+bundle+",default/com.other" {
		t.Fatalf("%v", got)
	}
	if s := stores[1]; !s.Saved || string(s.SavedAt) != `"2026-12-01T00:00:00Z"` || string(s.Files) != "2" || s.Path != r.store("@bob", bundle) {
		t.Errorf("%+v", s)
	}
	if s := stores[0]; s.Saved || s.SavedAt != nil {
		t.Errorf("an empty store holds nothing saved: %+v", s)
	}
	if none, err := (Data{State: t.TempDir()}).Stores(t.Context()); err != nil || len(none) != 0 {
		t.Errorf("a box with nothing saved: %v %v", none, err)
	}
}

func TestClearErasesAndKeepsWhatItIsToldTo(t *testing.T) {
	t.Parallel()
	r := newRig(t)
	ref := ports.StoreRef{Key: "@bob", Bundle: bundle}
	// another app of the device shares a group container; this one also has a private one and the system's
	for _, g := range []string{"group.shared", "group.mine", appdata.SystemGroupContainer} {
		r.write(filepath.Join(r.store("@bob", bundle), "home", "Library", "Group Containers", g, "f"), "x")
	}
	r.seed("@bob", "com.other")
	r.write(filepath.Join(r.store("@bob", "com.other"), "home", "Library", "Group Containers", "group.shared", "f"), "y")

	got, err := r.data.Clear(t.Context(), ref, true, false)
	if err != nil || !got.Cleared || got.Keychain != "kept" || got.Shared == nil || strings.Join(got.Kept, ",") != appdata.GroupsRel+"/group.shared,"+appdata.KeychainRel {
		t.Fatalf("%+v %v", got, err)
	}
	home := filepath.Join(r.store("@bob", bundle), "home")
	for path, want := range map[string]bool{"Library/Keychains/keychain.db": true, "Library/Group Containers/group.shared/f": true,
		"Documents/login.json": false, "Library/Group Containers/group.mine/f": false, "latest": false} {
		if _, xerr := os.Lstat(filepath.Join(home, path)); (xerr == nil) != want {
			t.Errorf("%s kept=%v", path, xerr == nil)
		}
	}
	entries, _ := os.ReadDir(filepath.Join(r.state, "appdata", "@bob"))
	for _, e := range entries {
		if strings.Contains(e.Name(), "clear-") {
			t.Errorf("a stage was left: %s", e.Name())
		}
	}
	// with --force the shared group goes too, and without --keep-keychain the keychain
	r.seed("@bob", bundle)
	r.write(filepath.Join(r.store("@bob", bundle), "home", "Library", "Group Containers", "group.shared", "f"), "x")
	got, err = r.data.Clear(t.Context(), ref, false, true)
	if err != nil || got.Keychain != "removed" || got.Shared == nil || strings.Join(got.Shared.Deleted, ",") != "group.shared" || len(got.Kept) != 0 {
		t.Fatalf("%+v %v", got, err)
	}
	if _, err := os.Lstat(r.store("@bob", bundle)); !os.IsNotExist(err) {
		t.Errorf("the store is gone: %v", err)
	}
	if again, err := r.data.Clear(t.Context(), ref, false, false); err != nil || again.Cleared || again.Why != "no saved data" {
		t.Errorf("erasing again says so: %+v %v", again, err)
	}
}

// A link in a saved home is the app's to make: an erase that keeps the keychain never follows it out of the home.
func TestClearNeverFollowsALinkOfTheHomeOutOfIt(t *testing.T) {
	t.Parallel()
	r := newRig(t)
	victim := filepath.Join(t.TempDir(), "victim")
	r.write(filepath.Join(victim, "Keychains", "precious"), "do not move")
	store := r.store("@bob", bundle)
	if err := os.RemoveAll(filepath.Join(store, "home", "Library")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(victim, filepath.Join(store, "home", "Library")); err != nil {
		t.Fatal(err)
	}
	if _, err := r.data.Clear(t.Context(), ports.StoreRef{Key: "@bob", Bundle: bundle}, true, false); err != nil {
		t.Fatal(err)
	}
	if b, err := os.ReadFile(filepath.Join(victim, "Keychains", "precious")); err != nil || string(b) != "do not move" {
		t.Fatalf("the folder behind the link was touched: %q %v", b, err)
	}
	if _, err := os.Lstat(filepath.Join(r.store("@bob", bundle), "home", "Library")); !os.IsNotExist(err) {
		t.Errorf("the link is not kept as a keychain: %v", err)
	}
}

func TestASnapshotIsSavedListedRestoredAndRemoved(t *testing.T) {
	t.Parallel()
	r := newRig(t)
	rep, err := r.save("login", false)
	if err != nil || rep.Files == 0 || rep.Replaced == nil || *rep.Replaced || rep.CloneMode == "" || rep.Method == "" {
		t.Fatalf("%+v %v", rep, err)
	}
	if got, rerr := os.ReadFile(filepath.Join(r.state, "appdata-snapshots", "@bob", "login", "home", "Documents", "login.json")); rerr != nil || string(got) != `{"token": "t-123"}` {
		t.Fatalf("%q %v", got, rerr)
	}
	rows, _ := r.data.Snapshots(t.Context(), "@bob")
	if len(rows) != 1 || rows[0].Name != "login" || rows[0].Bundle == nil || *rows[0].Bundle != bundle || rows[0].Bytes == 0 || rows[0].Problem != "" {
		t.Fatalf("%+v", rows)
	}
	var receipt map[string]any
	raw, _ := os.ReadFile(filepath.Join(r.state, "appdata-snapshots", "@bob", "login", "meta.json"))
	if json.Unmarshal(raw, &receipt) != nil || receipt["snapshot_bundle"] != bundle || receipt["forked_from"] != "@bob" || receipt["saved_at"] != "2026-12-01T00:00:00Z" {
		t.Fatalf("the receipt the runtime's up --from reads: %s", raw)
	}
	if b, found, xerr := r.data.SnapshotBundle(t.Context(), "@bob", "login"); xerr != nil || !found || b != bundle {
		t.Fatalf("%q %v %v", b, found, xerr)
	}
	if _, found, xerr := r.data.SnapshotBundle(t.Context(), "@alice", "login"); xerr != nil || found {
		t.Fatalf("another account sees it: %v %v", found, xerr)
	}
	// restore into a device that holds nothing
	into := ports.StoreRef{Key: "@bob@bob-2", Bundle: bundle}
	rep, err = r.data.Restore(t.Context(), &ports.SnapshotRestore{Member: "@bob", Name: "login", Device: "bob-2", Into: into,
		InUse: func(context.Context) (bool, error) { return false, nil }})
	if err != nil || rep.Files == 0 {
		t.Fatalf("%+v %v", rep, err)
	}
	if b, _ := os.ReadFile(filepath.Join(r.store("@bob@bob-2", bundle), "home", "Documents", "login.json")); string(b) != `{"token": "t-123"}` {
		t.Errorf("restored: %q", b)
	}
	// a second restore never overwrites saved data
	_, err = r.data.Restore(t.Context(), &ports.SnapshotRestore{Member: "@bob", Name: "login", Device: "bob-2", Into: into,
		InUse: func(context.Context) (bool, error) { return false, nil }})
	if e := savedKind(t, err); e.Kind != "usage" || !strings.HasPrefix(e.Message, "the target already has saved data") ||
		!strings.Contains(e.Step.Said("").Hint, "`state clear` erases it") || e.Step.Said("").Next != "" {
		t.Errorf("%+v", e) // the refusal says how to make room, not only that there is none
	}
	// a folder the member cannot enter does not keep the name
	if err := os.Chmod(filepath.Join(r.state, "appdata-snapshots", "@bob", "login", "home", "Documents"), 0o555); err != nil {
		t.Fatal(err)
	}
	if err := r.data.Remove(t.Context(), "@bob", "login"); err != nil {
		t.Fatal(err)
	}
	if got := r.names("@bob"); len(got) != 0 {
		t.Errorf("after rm: %v", got)
	}
	entries, _ := os.ReadDir(filepath.Join(r.state, "appdata-snapshots", "@bob"))
	for _, e := range entries {
		if !strings.HasSuffix(e.Name(), ".lock") {
			t.Errorf("left behind: %s", e.Name())
		}
	}
	if err := r.data.Remove(t.Context(), "@bob", "login"); savedKind(t, err).Kind != "not-found" {
		t.Errorf("removing what is gone: %v", err)
	}
	if _, err := r.save("login", false); err != nil { // the name is free again
		t.Fatal(err)
	}
}

func TestASaveNeedsForceToReplaceAndAFailedReplaceKeepsTheOld(t *testing.T) {
	t.Parallel()
	r := newRig(t)
	if _, err := r.save("login", false); err != nil {
		t.Fatal(err)
	}
	r.write(filepath.Join(r.store("@bob", bundle), "home", "Documents", "login.json"), `{"token": "second"}`)
	_, err := r.save("login", false)
	if e := savedKind(t, err); e.Kind != "usage" || !strings.Contains(e.Message+e.Step.Said("").Hint, "--replace") || e.Step.Said("").Next != "frostline state list" {
		t.Fatalf("%+v", e)
	}
	snap := filepath.Join(r.state, "appdata-snapshots", "@bob", "login", "home", "Documents", "login.json")
	if b, _ := os.ReadFile(snap); string(b) != `{"token": "t-123"}` {
		t.Fatalf("refused, and the old one is as it was: %q", b)
	}
	// a replace that fails part way (a special file in the home) leaves the old snapshot, and no stage
	if ferr := syscall.Mkfifo(filepath.Join(r.store("@bob", bundle), "home", "pipe"), 0o600); ferr != nil {
		t.Fatal(ferr)
	}
	if _, xerr := r.save("login", true); xerr == nil {
		t.Fatal("a pipe in a home was cloned")
	}
	if b, _ := os.ReadFile(snap); string(b) != `{"token": "t-123"}` {
		t.Fatalf("a failed replace kept the old: %q", b)
	}
	_ = os.Remove(filepath.Join(r.store("@bob", bundle), "home", "pipe"))
	rep, err := r.save("login", true)
	if err != nil || rep.Replaced == nil || !*rep.Replaced {
		t.Fatalf("%+v %v", rep, err)
	}
	if b, _ := os.ReadFile(snap); string(b) != `{"token": "second"}` {
		t.Fatalf("replaced: %q", b)
	}
	if got := r.names("@bob"); len(got) != 1 {
		t.Fatalf("one snapshot: %v", got)
	}
	entries, _ := os.ReadDir(filepath.Join(r.state, "appdata-snapshots", "@bob"))
	for _, e := range entries {
		if strings.Contains(e.Name(), "fork-") {
			t.Errorf("a stage was left: %s", e.Name())
		}
	}
}

func TestTheQuotaIsTheMembersOwnAndCountsABytesAsSaved(t *testing.T) {
	t.Parallel()
	r := newRig(t)
	r.data.Getenv = func(k string) string {
		return map[string]string{"FROSTLINE_SNAPSHOT_MAX_COUNT": "2", "FROSTLINE_SNAPSHOT_MAX_MIB": "1"}[k]
	}
	big := make([]byte, 700<<10)
	for i := range big {
		big[i] = byte(i * 7)
	}
	if err := os.WriteFile(filepath.Join(r.store("@bob", bundle), "home", "Documents", "big.bin"), big, 0o644); err != nil {
		t.Fatal(err)
	}
	if _, err := r.save("a", false); err != nil {
		t.Fatal(err)
	}
	_, err := r.save("b", false)
	if e := savedKind(t, err); e.Kind != "full" || !strings.Contains(e.Message, "quota") || e.Step.IsZero() {
		t.Fatalf("the bytes: %+v", e)
	}
	if got := r.names("@bob"); strings.Join(got, ",") != "a" {
		t.Fatalf("nothing left behind: %v", got)
	}
	if rep, xerr := r.save("a", true); xerr != nil || rep.Replaced == nil || !*rep.Replaced { // its own bytes do not count against it
		t.Fatalf("%+v %v", rep, err)
	}
	r.seed("@bob", "com.small")
	r.data.Getenv = func(k string) string { return map[string]string{"FROSTLINE_SNAPSHOT_MAX_COUNT": "2"}[k] }
	for _, name := range []string{"b"} {
		if _, xerr := r.data.Save(t.Context(), &ports.SnapshotSave{Member: "@bob", Name: name, App: "S", From: ports.StoreRef{Key: "@bob", Bundle: "com.small"}}); xerr != nil {
			t.Fatal(xerr)
		}
	}
	_, err = r.data.Save(t.Context(), &ports.SnapshotSave{Member: "@bob", Name: "c", App: "S", From: ports.StoreRef{Key: "@bob", Bundle: "com.small"}})
	if e := savedKind(t, err); e.Kind != "full" {
		t.Fatalf("the count: %+v", e)
	}
	if _, err := r.data.Save(t.Context(), &ports.SnapshotSave{Member: "@bob", Name: "b", App: "S", Replace: true, From: ports.StoreRef{Key: "@bob", Bundle: "com.small"}}); err != nil {
		t.Fatalf("a replace is not a new snapshot: %v", err)
	}
	if got := r.names("@alice"); len(got) != 0 { // the quota and the names are the account's own
		t.Errorf("%v", got)
	}
}

func TestACloneOverItsLimitSaysHowMuchItNeeds(t *testing.T) {
	t.Parallel()
	r := newRig(t)
	if err := os.WriteFile(filepath.Join(r.store("@bob", bundle), "home", "Documents", "big.bin"), make([]byte, 3<<20), 0o644); err != nil {
		t.Fatal(err)
	}
	_, err := r.data.Save(t.Context(), &ports.SnapshotSave{Member: "@bob", Name: "x", App: "Demo", LimitMiB: 1, From: ports.StoreRef{Key: "@bob", Bundle: bundle}})
	e := savedKind(t, err)
	if e.Kind != "usage" || e.Bytes < 3<<20 || e.Limit != 1<<20 || !strings.Contains(e.Step.Said("").Hint, "a larger --limit-mib: the data is at least") {
		t.Fatalf("%+v", e)
	}
	if got := r.names("@bob"); len(got) != 0 {
		t.Errorf("%v", got)
	}
}

func TestARestoreWaitsForNoLaunchAndNoRunningApp(t *testing.T) {
	t.Parallel()
	r := newRig(t)
	if _, err := r.save("login", false); err != nil {
		t.Fatal(err)
	}
	into := ports.StoreRef{Key: "@bob@d2", Bundle: bundle}
	req := func(inUse bool) *ports.SnapshotRestore {
		return &ports.SnapshotRestore{Member: "@bob", Name: "login", Device: "d2", Into: into, InUse: func(context.Context) (bool, error) { return inUse, nil }}
	}
	if _, err := r.data.Restore(t.Context(), req(true)); !strings.HasPrefix(savedKind(t, err).Message, "the target app data is in use") {
		t.Errorf("a running app: %v", err)
	}
	lock := filepath.Join(r.state, "frostline-agent", "devices", "d2", "LAUNCH.lock")
	fd, err := unix.Open(lock, unix.O_RDWR|unix.O_CREAT, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = unix.Close(fd) }()
	if xerr := unix.Flock(fd, unix.LOCK_EX); xerr != nil {
		t.Fatal(xerr)
	}
	_, err = r.data.Restore(t.Context(), req(false))
	if e := savedKind(t, err); e.Kind != "busy" || !strings.HasPrefix(e.Message, "the target device is in use") || e.Step.Said("d2").Next != "frostline --device d2 status" {
		t.Errorf("a launch holds the device: %+v", e)
	}
	if err := unix.Flock(fd, unix.LOCK_UN); err != nil {
		t.Fatal(err)
	}
	if _, err := r.data.Restore(t.Context(), req(false)); err != nil {
		t.Errorf("the launch ended: %v", err)
	}
}

func TestASnapshotWithNoReceiptOrABadOneIsNamedNotGuessed(t *testing.T) {
	t.Parallel()
	r := newRig(t)
	dir := filepath.Join(r.state, "appdata-snapshots", "@bob")
	r.write(filepath.Join(dir, "plain", "home", "f"), "x")
	r.write(filepath.Join(dir, "badjson", "meta.json"), "{")
	r.write(filepath.Join(dir, "badbundle", "meta.json"), `{"snapshot_bundle":"../x"}`)
	r.write(filepath.Join(dir, ".hidden", "meta.json"), `{"snapshot_bundle":"com.a"}`)
	if err := os.Symlink(r.state, filepath.Join(dir, "linked")); err != nil {
		t.Fatal(err)
	}
	rows, _ := r.data.Snapshots(t.Context(), "@bob")
	var names []string
	for i := range rows {
		names = append(names, rows[i].Name)
		if want := map[string]string{"plain": "no receipt", "badjson": "no receipt"}[rows[i].Name]; rows[i].Problem != want {
			t.Errorf("%s: %+v", rows[i].Name, rows[i])
		}
	}
	if strings.Join(names, ",") != "badbundle,badjson,plain" {
		t.Errorf("hidden stages and links are no snapshots: %v", names)
	}
	for name, want := range map[string]string{"plain": "snapshot plain has no receipt", "badjson": "snapshot badjson has an invalid receipt",
		"badbundle": "snapshot badbundle has an invalid bundle ID"} {
		_, _, err := r.data.SnapshotBundle(t.Context(), "@bob", name)
		if e := savedKind(t, err); e.Kind != "internal" || e.Message != want {
			t.Errorf("%s: %+v", name, e)
		}
	}
	if _, _, err := r.data.SnapshotBundle(t.Context(), "@bob", "../x"); savedKind(t, err).Kind != "usage" {
		t.Errorf("a name that reaches a path: %v", err)
	}
	if _, err := r.data.Snapshots(t.Context(), "../x"); err == nil {
		t.Error("a member that is no account")
	}
}

// The solo session's launch lock is the state folder's own: a restore with no device waits for it like for any launch.
func TestARestoreOnTheSoloSessionTakesTheStateFoldersLaunchLock(t *testing.T) {
	t.Parallel()
	r := newRig(t)
	if _, err := r.save("login", false); err != nil {
		t.Fatal(err)
	}
	fd, err := unix.Open(filepath.Join(r.state, "LAUNCH.lock"), unix.O_RDWR|unix.O_CREAT, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = unix.Close(fd) }()
	if lerr := unix.Flock(fd, unix.LOCK_EX); lerr != nil {
		t.Fatal(lerr)
	}
	_, err = r.data.Restore(t.Context(), &ports.SnapshotRestore{Member: "@bob", Name: "login", Device: "", Into: ports.StoreRef{Key: "default", Bundle: bundle},
		InUse: func(context.Context) (bool, error) { return false, nil }})
	if e := savedKind(t, err); e.Kind != "busy" {
		t.Fatalf("%+v", e)
	}
}

// A snapshot's receipt names the agent session that saved it, the listing reads it back, and a store restored from it is no
// session's: the Code Mode custody check reads the snapshot's session, never a store's.
func TestASnapshotRecordsTheSessionThatSavedIt(t *testing.T) {
	t.Parallel()
	r := newRig(t)
	if _, err := r.data.Save(t.Context(), &ports.SnapshotSave{Member: "@bob", Name: "agent", App: "Demo", Session: "sessb",
		From: ports.StoreRef{Key: "@bob", Bundle: bundle}}); err != nil {
		t.Fatal(err)
	}
	if _, err := r.save("shell", false); err != nil {
		t.Fatal(err)
	}
	sessions := map[string]string{}
	rows, _ := r.data.Snapshots(t.Context(), "@bob")
	for _, row := range rows {
		sessions[row.Name] = row.Session
	}
	if len(sessions) != 2 || sessions["agent"] != "sessb" || sessions["shell"] != "" {
		t.Fatalf("sessions read back: %v", sessions)
	}
	into := ports.StoreRef{Key: "@bob@bob-3", Bundle: bundle}
	if _, err := r.data.Restore(t.Context(), &ports.SnapshotRestore{Member: "@bob", Name: "agent", Device: "bob-3", Into: into,
		InUse: func(context.Context) (bool, error) { return false, nil }}); err != nil {
		t.Fatal(err)
	}
	var meta map[string]any
	raw, _ := os.ReadFile(filepath.Join(r.store("@bob@bob-3", bundle), "meta.json"))
	if json.Unmarshal(raw, &meta) != nil || meta["session"] != nil {
		t.Fatalf("the restored store carries the snapshot's session: %s", raw)
	}
}

// A snapshot's receipt names the device whose store it was saved from, the listing reads it back, a store record that already
// names a source does not decide it, and a receipt that names none (an older snapshot) reads as no device.
func TestASnapshotRecordsTheDeviceItWasSavedFrom(t *testing.T) {
	t.Parallel()
	r := newRig(t)
	r.seed("@bob@bob-2", bundle)
	r.write(filepath.Join(r.store("@bob@bob-2", bundle), "meta.json"), `{"files":2,"bytes":20,"forked_from":"@bob@bob-9"}`)
	if _, err := r.data.Save(t.Context(), &ports.SnapshotSave{Member: "@bob", Name: "two", App: "Demo",
		From: ports.StoreRef{Key: "@bob@bob-2", Bundle: bundle}}); err != nil {
		t.Fatal(err)
	}
	if _, err := r.save("one", false); err != nil {
		t.Fatal(err)
	}
	r.write(filepath.Join(r.data.snapshots(), "@bob", "old", "meta.json"), `{"snapshot_bundle":"`+bundle+`","files":2,"bytes":20}`)
	devices := map[string]string{}
	rows, err := r.data.Snapshots(t.Context(), "@bob")
	if err != nil {
		t.Fatal(err)
	}
	for _, row := range rows {
		devices[row.Name] = row.Device
	}
	if len(devices) != 3 || devices["two"] != "@bob@bob-2" || devices["one"] != "@bob" || devices["old"] != "" {
		t.Fatalf("devices read back: %v", devices)
	}
}

package main

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/adapters/sqlite"
	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/service"
)

// leftFile writes a state-tree file an older kit left.
func leftFile(t *testing.T, path, body string) string {
	t.Helper()
	must(t, os.MkdirAll(filepath.Dir(path), 0o700))
	must(t, os.WriteFile(path, []byte(body), 0o600))
	return path
}

// REVIEW-1746 S2 (probe E): the import never deletes a session.json it could not take. It moves it aside, bytes intact,
// and never over an earlier one.
func TestImportKeepsWhatItCannotImport(t *testing.T) {
	state := t.TempDir()
	devices := filepath.Join(state, "frostline-agent", "devices")
	big := `{"id":"b1","state":"ended","pad":"` + strings.Repeat("x", 300<<10) + `"}`
	nan := `{"id":"n1","state":"ended","boot_s":NaN}`
	paths := map[string]string{
		"big": leftFile(t, filepath.Join(devices, "big", "session.json"), big),
		"nan": leftFile(t, filepath.Join(devices, "nan", "session.json"), nan),
		"ok":  leftFile(t, filepath.Join(devices, "ok", "session.json"), `{"id":"o1","state":"ended"}`),
	}
	earlier := leftFile(t, paths["nan"]+".not-imported", "earlier")
	store, err := openStateStore(t.Context(), state, "/kit", uint32(os.Getuid())) //nolint:gosec // a uid
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = store.Close() })
	for key, path := range paths {
		_, found, gerr := store.SessionDoc(t.Context(), key)
		if gerr != nil || found != (key == "ok") {
			t.Errorf("%s in the store: %v %v", key, found, gerr)
		}
		if _, lerr := os.Lstat(path); !os.IsNotExist(lerr) {
			t.Errorf("%s still at its old name: %v", key, lerr)
		}
	}
	for path, want := range map[string]string{paths["big"] + ".not-imported": big, paths["nan"] + ".not-imported.1": nan, earlier: "earlier"} {
		if got, rerr := os.ReadFile(path); rerr != nil || string(got) != want { //nolint:gosec // the test's own tree
			t.Errorf("%s: %d bytes, %v", path, len(got), rerr)
		}
	}
	if left, _ := filepath.Glob(paths["ok"] + "*"); len(left) != 0 {
		t.Errorf("an imported record left %v", left)
	}
}

// REVIEW-1746 B1: the one-time import never runs while a session an older kit started is live, whatever its file holds:
// its supervisor would go on writing a file nothing reads. Nothing moves, and the next start imports it.
func TestImportWaitsForEveryOldSession(t *testing.T) {
	boot := service.HostBootID()
	proc := t.TempDir()
	fakeSupervisor(t, proc, os.Getuid(), "python3", "-B", "/kit/stack/tools/frostline.py", "_supervise", "live1")
	now := time.Now()
	stamp := strconv.FormatInt(now.Unix(), 10)
	for name, body := range map[string]string{
		"a live supervisor":                 fmt.Sprintf(`{"id":"live1","state":"booting","boot_id":%q,"supervisor_pid":4242}`, boot),
		"a live record the store refuses":   fmt.Sprintf(`{"id":"live1","state":"ready","boot_id":%q,"supervisor_pid":4242,"boot_s":NaN,"x":-Infinity}`, boot),
		"a live record over the size cap":   fmt.Sprintf(`{"id":"live1","state":"ready","supervisor_pid":4242,"pad":%q}`, strings.Repeat("x", 300<<10)),
		"an up that has not spawned it yet": fmt.Sprintf(`{"id":"up1","state":"launching","boot_id":%q,"t_up":%s}`, boot, stamp),
	} {
		t.Run(name, func(t *testing.T) {
			state := t.TempDir()
			path := leftFile(t, filepath.Join(state, "frostline-agent", "devices", "alice", "session.json"), body)
			dead := leftFile(t, filepath.Join(state, "frostline-agent", "session.json"), `{"id":"old","state":"ended"}`)
			store, err := sqlite.Open(t.Context(), filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
			if err != nil {
				t.Fatal(err)
			}
			t.Cleanup(func() { _ = store.Close() })
			judge := &olderKit{Procfs: proc, BootID: boot, Now: now, Home: "/kit", UID: uint32(os.Getuid())} //nolint:gosec // a uid
			_, err = importLegacySessions(t.Context(), store, state, judge)
			if err == nil || !strings.Contains(err.Error(), "alice") || !strings.Contains(err.Error(), "delete the file") {
				t.Fatalf("the import ran over a live session: %v", err)
			}
			if done, derr := store.LegacySessionsImported(t.Context()); derr != nil || done {
				t.Fatalf("marked done: %v %v", done, derr)
			}
			if got, rerr := os.ReadFile(path); rerr != nil || string(got) != body { //nolint:gosec // the test's own tree
				t.Fatalf("the live record moved or changed: %v", rerr)
			}
			if _, lerr := os.Lstat(dead); lerr != nil {
				t.Fatalf("another record moved: %v", lerr)
			}
			must(t, os.WriteFile(path, []byte(`{"id":"live1","state":"ended"}`), 0o600))
			if n, ierr := importLegacySessions(t.Context(), store, state, judge); ierr != nil || n != 2 {
				t.Fatalf("after it ended: %d %v", n, ierr)
			}
		})
	}
}

// REVIEW-1746b should-fix 2: roll back, let the older kit write session.json files, upgrade again. The import has run, so
// no such file reaches the store; none stays where a reader of an older record could trust it; and the core does not start
// while one shows a live session.
func TestSessionFilesAfterARollbackAreNeverTrusted(t *testing.T) {
	state := t.TempDir()
	path := leftFile(t, filepath.Join(state, "frostline-agent", "devices", "bgcache", "session.json"), `{"id":"first","state":"ended"}`)
	database := filepath.Join(t.TempDir(), "s.sqlite")
	proc := t.TempDir()
	fakeSupervisor(t, proc, os.Getuid(), "python3", "-B", "/kit/stack/tools/frostline.py", "_supervise", "live1")
	judge := &olderKit{Procfs: proc, BootID: service.HostBootID(), Now: time.Now(), Home: "/kit", UID: uint32(os.Getuid())} //nolint:gosec // a uid
	start := func() (*sqlite.Store, int, error) {
		store, err := sqlite.Open(t.Context(), database, sqlite.Options{})
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = store.Close() })
		n, err := importLegacySessions(t.Context(), store, state, judge)
		return store, n, err
	}
	if _, n, err := start(); err != nil || n != 1 {
		t.Fatalf("the first import: %d %v", n, err)
	}
	// rolled back: the older kit runs a warm-up to its end, and starts another
	ended := `{"id":"after-rollback","state":"ended"}`
	leftFile(t, path, ended)
	live := fmt.Sprintf(`{"id":"live1","state":"booting","boot_id":%q,"supervisor_pid":4242}`, judge.BootID)
	other := leftFile(t, filepath.Join(state, "frostline-agent", "devices", "alice", "session.json"), live)
	if _, _, err := start(); err == nil || !strings.Contains(err.Error(), "alice") || !strings.Contains(err.Error(), "delete the file") {
		t.Fatalf("the core started over a live older session: %v", err)
	}
	for file, want := range map[string]string{path: ended, other: live} {
		if got, err := os.ReadFile(file); err != nil || string(got) != want { //nolint:gosec // the test's own tree
			t.Fatalf("%s moved while a session was live: %v", file, err)
		}
	}
	must(t, os.WriteFile(other, []byte(`{"id":"live1","state":"ended"}`), 0o600))
	store, n, err := start()
	if err != nil || n != 0 {
		t.Fatalf("after it ended: %d %v", n, err)
	}
	for _, file := range []string{path, other} {
		if _, lerr := os.Lstat(file); !os.IsNotExist(lerr) {
			t.Errorf("%s still at its old name: %v", file, lerr)
		}
		if _, lerr := os.Lstat(file + quarantineSuffix); lerr != nil {
			t.Errorf("%s was not kept aside: %v", file, lerr)
		}
	}
	doc, found, err := store.SessionDoc(t.Context(), "bgcache")
	if err != nil || !found || !strings.Contains(string(doc), `"first"`) {
		t.Errorf("the store's record changed: %s %v %v", doc, found, err)
	}
	if _, found, err = store.SessionDoc(t.Context(), "alice"); err != nil || found {
		t.Errorf("a record written after the import reached the store: %v %v", found, err)
	}
}

// Root ruling on REVIEW-1746 N1: a frostline-admin's direct shell reads every session record, and writes one only as
// _owner would let it record: never a device another account owns, never a record or a run another account owns.
func TestSessionAdminReadsAllAndWritesOnlyTheirOwn(t *testing.T) {
	state := t.TempDir()
	store := testOwners(t)
	h := sessionHandler(store, fixedAdmins{in: []string{"ada"}}, state)
	ada := principal.Principal{Account: "ada", Role: principal.RoleAdmin}
	for run, owner := range map[string]string{"run-bob": "bob", "run-bob2": "bob", "run-ada": "ada"} {
		must(t, store.SetOwner(t.Context(), sqlite.OwnerRun, run, owner))
	}
	must(t, store.SetOwner(t.Context(), sqlite.OwnerDevice, "alice", "alice"))
	run := func(name string) string { return filepath.Join(state, "runs", name) }
	doc := func(id, st, r string) string { return fmt.Sprintf(`{"id":%q,"state":%q,"run":%q}`, id, st, run(r)) }
	seedSession(t, store, "alice", []byte(doc("a1", "ready", "run-alice-unowned")))
	seedSession(t, store, "shared", []byte(doc("b1", "ready", "run-bob")))
	seedSession(t, store, "over", []byte(doc("b2", "ended", "run-bob2")))
	for _, read := range []map[string]string{
		{"action": "get", "device": "alice"}, {"action": "get", "device": "shared"}, {"action": "list"},
		{"action": "boot-get", "device": "run-bob"},
	} {
		if out, _ := sessionCall(t, h, ada, jsonArg(t, read)); out.Code != 0 {
			t.Errorf("read %v: %+v", read, out)
		}
	}
	end := func(device, id string) map[string]string {
		return map[string]string{"action": "merge", "device": device, "doc": `{"id":"` + id + `","state":"ended"}`, "fields": `["state"]`}
	}
	put := func(device, d string) map[string]string {
		return map[string]string{"action": "put", "device": device, "doc": d}
	}
	denied := map[string]map[string]string{
		"merge on another's device":       end("alice", "a1"),
		"put on another's device":         put("alice", doc("a2", "launching", "run-ada")),
		"merge on another's run":          end("shared", "b1"),
		"put over another's ended record": put("over", doc("x1", "launching", "run-ada")),
		"put naming another's run":        put("fresh", doc("x2", "launching", "run-bob")),
		"boot-put on another's run":       {"action": "boot-put", "device": "run-bob", "doc": `{"boot_s":1}`},
	}
	before, err := store.Sessions(t.Context())
	must(t, err)
	for name, call := range denied {
		out, _ := sessionCall(t, h, ada, jsonArg(t, call))
		if out.Code == 0 || out.Err == nil || out.Err.Code != wire.CodeDenied {
			t.Errorf("%s: %+v", name, out)
		}
	}
	after, err := store.Sessions(t.Context())
	must(t, err)
	if jsonArg(t, before) != jsonArg(t, after) {
		t.Errorf("a refused write changed the store:\n%s\n%s", jsonArg(t, before), jsonArg(t, after))
	}
	if _, found, _ := store.Boot(t.Context(), "run-bob"); found {
		t.Error("a boot record was written on another's run")
	}
	for _, call := range []map[string]string{
		put("mine", doc("m1", "launching", "run-ada")), end("mine", "m1"),
		{"action": "boot-put", "device": "run-ada", "doc": `{"boot_s":1}`},
		put("@solo", doc("m2", "launching", "run-unowned")),
	} {
		if out, _ := sessionCall(t, h, ada, jsonArg(t, call)); out.Code != 0 {
			t.Errorf("their own %v: %+v", call, out.Err)
		}
	}
	// their own record cannot be pointed at another's run
	seedSession(t, store, "mine2", []byte(doc("m3", "ready", "run-ada")))
	moved := map[string]string{"action": "merge", "device": "mine2", "doc": doc("m3", "ready", "run-bob"), "fields": `["run"]`}
	if out, _ := sessionCall(t, h, ada, jsonArg(t, moved)); out.Code == 0 {
		t.Error("a merge moved an admin's record onto another's run")
	}
	// the service account is not narrowed
	if out, _ := sessionCall(t, h, serviceUser, jsonArg(t, end("alice", "a1"))); out.Code != 0 {
		t.Errorf("the service was refused: %+v", out)
	}
}

// canonical is a document with its keys in one order.
func canonical(t *testing.T, doc string) string {
	t.Helper()
	var v any
	must(t, json.Unmarshal([]byte(doc), &v))
	return jsonArg(t, v)
}

// Root ruling on REVIEW-1746 N7 (probe C): the pages of one list are one snapshot. A device that starts, and a record
// that changes, between two pages are neither missed, doubled nor mixed in; a snapshot the core no longer holds says so.
func TestSessionListIsOneSnapshot(t *testing.T) {
	store := testOwners(t)
	h := sessionHandler(store, fixedAdmins{}, t.TempDir())
	want := map[string]string{}
	for i := range 8 {
		key := fmt.Sprint("m", i)
		want[key] = fmt.Sprintf(`{"id":"s%d","state":"booting","pad":%q}`, i, strings.Repeat("x", 200<<10))
		seedSession(t, store, key, []byte(want[key]))
	}
	got, after, pages := map[string]string{}, "", 0
	for {
		args := map[string]string{"action": "list"}
		if after != "" {
			args["device"] = after
		}
		out, res := sessionCall(t, h, serviceUser, jsonArg(t, args))
		if out.Code != 0 || len(out.Result) >= wire.MaxFrame-4096 {
			t.Fatalf("page %d: %+v, %d bytes", pages, out.Err, len(out.Result))
		}
		var page map[string]json.RawMessage
		must(t, json.Unmarshal(res["sessions"], &page))
		for key, doc := range page {
			if _, twice := got[key]; twice {
				t.Fatal("listed twice:", key)
			}
			got[key] = canonical(t, string(doc))
		}
		if pages == 0 {
			seedSession(t, store, "a-new", []byte(`{"id":"new","state":"launching"}`))
			if _, _, err := store.MergeSession(t.Context(), "m7", []byte(`{"id":"s7","state":"ended"}`), []string{"state"}, nil); err != nil {
				t.Fatal(err)
			}
		}
		pages++
		if res["next"] == nil {
			break
		}
		must(t, json.Unmarshal(res["next"], &after))
	}
	for key := range want {
		want[key] = canonical(t, want[key])
	}
	if pages < 3 || jsonArg(t, got) != jsonArg(t, want) {
		t.Fatalf("%d pages, %d records; a-new %v", pages, len(got), got["a-new"] != "")
	}
	// the last page released the snapshot, and an unknown one is an answer the client starts over on
	for _, cursor := range []string{after, "no-such-snapshot"} {
		out, res := sessionCall(t, h, serviceUser, jsonArg(t, map[string]string{"action": "list", "device": cursor}))
		if out.Code != 0 || string(res["expired"]) != "true" || res["sessions"] != nil {
			t.Fatalf("cursor %q: %+v %s", cursor, out.Err, out.Result)
		}
	}
}

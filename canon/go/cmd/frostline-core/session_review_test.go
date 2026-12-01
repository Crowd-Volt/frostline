package main

import (
	"encoding/json"
	"fmt"
	"path/filepath"
	"strings"
	"testing"

	"frostline/adapters/sqlite"
	"frostline/api/wire"
	"frostline/domain/principal"
)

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

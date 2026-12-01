package main

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"frostline/adapters/sqlite"
	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/service"
)

// sessionCall runs one _session call through the handler as who.
func sessionCall(t *testing.T, h service.Handler, who principal.Principal, args string) (service.Reply, map[string]json.RawMessage) {
	t.Helper()
	typed, err := decoders(map[string]service.Handler{"_session": h})["_session"](json.RawMessage(args))
	must(t, err)
	out, _ := h(t.Context(), &service.Request{Caller: service.Caller{Principal: who}, Args: typed})
	var res map[string]json.RawMessage
	if out.Code == 0 {
		must(t, json.Unmarshal(out.Result, &res))
	}
	return out, res
}

var serviceUser = principal.Principal{Account: "frostline", Role: principal.RoleService}

func jsonArg(t *testing.T, v any) string {
	t.Helper()
	b, err := json.Marshal(v)
	must(t, err)
	return string(b)
}

func TestSessionHandlerRolesAndOperations(t *testing.T) {
	state := t.TempDir()
	store := testOwners(t)
	h := sessionHandler(store, fixedAdmins{in: []string{"ada"}}, state)
	args := func(m map[string]string) string { return jsonArg(t, m) }

	if out, _ := sessionCall(t, h, principal.Principal{Account: "mallory", Role: principal.RoleMember}, args(map[string]string{"action": "list"})); out.Code == 0 {
		t.Fatalf("a member listed sessions: %+v", out)
	}
	if out, _ := sessionCall(t, h, principal.Principal{Account: "ada", Role: principal.RoleAdmin}, args(map[string]string{"action": "list"})); out.Code != 0 {
		t.Fatalf("a direct admin was refused: %+v", out)
	}
	doc := `{"id":"s1","state":"launching","run":"` + filepath.Join(state, "runs", "s1") + `","secrets":{"file":"/x","names":["A"]}}`
	must(t, os.MkdirAll(filepath.Join(state, "runs", "s1"), 0o700))
	if out, res := sessionCall(t, h, serviceUser, args(map[string]string{"action": "put", "device": "d1", "doc": doc})); out.Code != 0 || string(res["wrote"]) != "true" {
		t.Fatalf("put: %+v %v", out, res)
	}
	// the run mirror is written by the core, without the secrets file path
	mirror, err := os.ReadFile(filepath.Join(state, "runs", "s1", "session.json")) //nolint:gosec // a file the test just had the handler write
	must(t, err)
	var projected map[string]any
	must(t, json.Unmarshal(mirror, &projected))
	if projected["id"] != "s1" || projected["secrets"].(map[string]any)["file"] != nil { //nolint:forcetypeassert // the test's own document
		t.Fatalf("projection %s", mirror)
	}
	// merge: a stale expect writes nothing; a matching one writes only the named fields
	if _, res := sessionCall(t, h, serviceUser, args(map[string]string{"action": "merge", "device": "d1", "doc": `{"id":"s1","state":"ready"}`,
		"fields": `["state"]`, "expect": `{"state":"standby"}`})); string(res["wrote"]) != "false" {
		t.Fatalf("stale merge wrote: %v", res)
	}
	if _, res := sessionCall(t, h, serviceUser, args(map[string]string{"action": "merge", "device": "d1", "doc": `{"id":"s1","state":"ready","run":"/elsewhere"}`,
		"fields": `["state"]`, "expect": `{"state":"launching"}`})); string(res["wrote"]) != "true" {
		t.Fatalf("matching merge refused: %v", res)
	}
	_, res := sessionCall(t, h, serviceUser, args(map[string]string{"action": "get", "device": "d1"}))
	var got map[string]any
	must(t, json.Unmarshal(res["doc"], &got))
	if got["state"] != "ready" || got["run"] != filepath.Join(state, "runs", "s1") {
		t.Fatalf("after merge %v", got)
	}
	// boot records: the store and the run's boot.json projection
	if out, _ := sessionCall(t, h, serviceUser, args(map[string]string{"action": "boot-put", "device": "s1", "doc": `{"boot_s":12.5}`})); out.Code != 0 {
		t.Fatalf("boot-put: %+v", out)
	}
	b, rerr := os.ReadFile(filepath.Join(state, "runs", "s1", "boot.json")) //nolint:gosec // a file the test just had the handler write
	if rerr != nil || !json.Valid(b) {
		t.Fatalf("boot.json projection: %q %v", b, rerr)
	}
	if _, res = sessionCall(t, h, serviceUser, args(map[string]string{"action": "boot-get", "device": "s1"})); string(res["doc"]) != `{"boot_s":12.5}` {
		t.Fatalf("boot-get %s", res["doc"])
	}
	if _, res = sessionCall(t, h, serviceUser, args(map[string]string{"action": "list"})); len(res["sessions"]) < 10 {
		t.Fatalf("list %s", res["sessions"])
	}
	// a change the lifecycle refuses is a typed refusal, and nothing is written
	for _, call := range []map[string]string{
		{"action": "merge", "device": "d1", "doc": `{"id":"s1","state":"ended"}`, "fields": `["state"]`},
		{"action": "merge", "device": "d1", "doc": `{"id":"s1","state":"ready"}`, "fields": `["state"]`},
		{"action": "put", "device": "d1", "doc": `{"id":"s1","state":"ready"}`},
		{"action": "put", "device": "d1", "doc": `{"id":"s2","state":"ready"}`},
	} {
		out, _ := sessionCall(t, h, serviceUser, args(call))
		if call["doc"] == `{"id":"s1","state":"ended"}` {
			if out.Code != 0 {
				t.Fatalf("ready -> ended refused: %+v", out)
			}
			continue
		}
		if out.Code == 0 || out.Err == nil || out.Err.Code != wire.CodeStaleSession || !strings.Contains(string(out.Err.Data), `"from"`) &&
			!strings.Contains(string(out.Err.Data), `"to"`) {
			t.Fatalf("%v: %+v", call, out)
		}
	}
	if _, res = sessionCall(t, h, serviceUser, args(map[string]string{"action": "get", "device": "d1"})); !strings.Contains(string(res["doc"]), `"state":"ended"`) {
		t.Fatalf("an ended session moved: %s", res["doc"])
	}
	if out, _ := sessionCall(t, h, serviceUser, args(map[string]string{"action": "get", "device": "../x"})); out.Code == 0 {
		t.Fatal("a path as a device name")
	}
}

// Two writers (a supervisor and an up) race one expect field through the handler: exactly one wins.
func TestSessionHandlerTwoWritersOneWinner(t *testing.T) {
	store := testOwners(t)
	h := sessionHandler(store, fixedAdmins{}, t.TempDir())
	for round := range 20 {
		id := fmt.Sprint("s", round)
		seedSession(t, store, "d1", []byte(`{"id":"`+id+`","state":"standby"}`))
		var wins atomic.Int32
		var wg sync.WaitGroup
		for _, state := range []string{"launching", "ended"} {
			wg.Add(1)
			go func() {
				defer wg.Done()
				_, res := sessionCall(t, h, serviceUser, jsonArg(t, map[string]string{"action": "merge", "device": "d1",
					"doc": `{"id":"` + id + `","state":"` + state + `"}`, "fields": `["state"]`, "expect": `{"state":"standby"}`}))
				if string(res["wrote"]) == "true" {
					wins.Add(1)
				}
			}()
		}
		wg.Wait()
		if wins.Load() != 1 {
			t.Fatalf("round %d: %d writers won", round, wins.Load())
		}
	}
}

// An older kit's session.json files move into the store once, solo and device records alike; a corrupt file is dropped with
// the rest; boot.json files are kept (the run's evidence) and imported; a file planted later is never read.
func TestUpgradeImportsSessionJSONOnce(t *testing.T) {
	state := t.TempDir()
	uid := uint32(os.Getuid()) //nolint:gosec // a uid
	agent := filepath.Join(state, "frostline-agent")
	write := func(path, body string) string {
		t.Helper()
		must(t, os.MkdirAll(filepath.Dir(path), 0o700))
		must(t, os.WriteFile(path, []byte(body), 0o600))
		return path
	}
	solo := write(filepath.Join(agent, "session.json"), `{"id":"solo1","state":"ready","supervisor_pid":7,"future":{"k":[1]}}`)
	dev := write(filepath.Join(agent, "devices", "alice", "session.json"), `{"id":"a1","state":"standby"}`)
	corrupt := write(filepath.Join(agent, "devices", "bad", "session.json"), `{"id":`)
	boot := write(filepath.Join(state, "runs", "agent-1", "boot.json"), `{"boot_s":9}`)

	store, err := openStateStore(t.Context(), state, "/kit", uid)
	if err != nil {
		t.Fatal(err)
	}
	for key, want := range map[string]string{sqlite.SoloSession: `{"id":"solo1","state":"ready","supervisor_pid":7,"future":{"k":[1]}}`, "alice": `{"id":"a1","state":"standby"}`} {
		if doc, found, gerr := store.SessionDoc(t.Context(), key); gerr != nil || !found || string(doc) != want {
			t.Errorf("%s: %s %v %v", key, doc, found, gerr)
		}
	}
	if _, found, _ := store.SessionDoc(t.Context(), "bad"); found {
		t.Error("a corrupt record was imported")
	}
	if doc, found, _ := store.Boot(t.Context(), "agent-1"); !found || string(doc) != `{"boot_s":9}` {
		t.Errorf("boot record %s %v", doc, found)
	}
	for _, p := range []string{solo, dev, corrupt} {
		if _, lerr := os.Lstat(p); !os.IsNotExist(lerr) {
			t.Errorf("%s still there: %v", p, lerr)
		}
	}
	if _, lerr := os.Lstat(boot); lerr != nil {
		t.Errorf("boot.json removed: %v", lerr)
	}
	must(t, store.Close())
	write(filepath.Join(agent, "devices", "carol", "session.json"), `{"id":"c1","state":"ready"}`)
	write(solo, `{"id":"planted","state":"ready"}`)
	store, err = openStateStore(t.Context(), state, "/kit", uid)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = store.Close() })
	if _, found, _ := store.SessionDoc(t.Context(), "carol"); found {
		t.Error("a planted session.json was read")
	}
	if doc, _, _ := store.SessionDoc(t.Context(), sqlite.SoloSession); string(doc) == `{"id":"planted","state":"ready"}` {
		t.Error("a planted solo session.json replaced the record")
	}
}

// An up that died between its launching record and starting a supervisor: the core's start-reconcile ends the record once; a
// device whose supervisor is alive is left running.
func TestCoreStartReconcileAfterACrashedUp(t *testing.T) {
	state := t.TempDir()
	store, err := openStateStore(t.Context(), state, "/kit", uint32(os.Getuid())) //nolint:gosec // a uid
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = store.Close() })
	now := time.Now()
	boot := service.HostBootID()
	seedSession(t, store, "crashed", []byte(fmt.Sprintf(`{"id":"up1","state":"launching","boot_id":%q,"t_up":%f}`, boot, float64(now.Add(-20*time.Minute).UnixNano())/1e9)))
	seedSession(t, store, "running", []byte(fmt.Sprintf(`{"id":"live1","state":"ready","boot_id":%q,"supervisor_pid":%d,"t_up":1}`, boot, os.Getpid())))
	proc := filepath.Join(t.TempDir(), fmt.Sprint(os.Getpid()))
	must(t, os.MkdirAll(proc, 0o700))
	must(t, os.WriteFile(filepath.Join(proc, "cmdline"), []byte("python3\x00/kit/frostline.py\x00_supervise\x00live1\x00"), 0o600))
	judge := service.Judge{Procfs: filepath.Dir(proc), BootID: boot, Now: now}
	for pass := range 2 { // the second start finds nothing more to end
		live, ended, rerr := service.Reconcile(context.Background(), store, store, judge, time.Second)
		want := 1
		if pass == 1 {
			want = 0
		}
		if rerr != nil || live != 1 || ended != want {
			t.Fatalf("pass %d: %d live, %d ended, %v", pass, live, ended, rerr)
		}
	}
	doc, _, _ := store.SessionDoc(t.Context(), "crashed")
	var got map[string]any
	must(t, json.Unmarshal(doc, &got))
	if got["state"] != "failed" || got["orphaned"] != true || got["previous_state"] != "launching" || got["why"] != "supervisor exited before cleanup" {
		t.Fatalf("crashed record %s", doc)
	}
	if doc, _, _ = store.SessionDoc(t.Context(), "running"); !json.Valid(doc) || len(doc) == 0 {
		t.Fatal("the live record disappeared")
	}
	var live map[string]any
	must(t, json.Unmarshal(doc, &live))
	if live["state"] != "ready" {
		t.Fatalf("a live supervisor's record changed: %s", doc)
	}
}

// A long-lived box keeps hundreds of records: every list reply fits one wire frame, and the pages together are all of them.
func TestSessionListPagesFitOneFrame(t *testing.T) {
	store := testOwners(t)
	h := sessionHandler(store, fixedAdmins{}, t.TempDir())
	const records = 400
	for i := range records {
		seedSession(t, store, fmt.Sprintf("a-%04d", i),
			[]byte(fmt.Sprintf(`{"id":"s%d","state":"booting","pad":%q}`, i, strings.Repeat("x", 5000))))
	}
	seen, after, pages := map[string]bool{}, "", 0
	for {
		args := map[string]string{"action": "list"}
		if after != "" {
			args["device"] = after
		}
		out, res := sessionCall(t, h, serviceUser, jsonArg(t, args))
		if out.Code != 0 || len(out.Result) >= wire.MaxFrame-4096 {
			t.Fatalf("page %d: code %d, %d bytes", pages, out.Code, len(out.Result))
		}
		var page map[string]json.RawMessage
		must(t, json.Unmarshal(res["sessions"], &page))
		for key := range page {
			if seen[key] {
				t.Fatal("listed twice:", key)
			}
			seen[key] = true
		}
		pages++
		if res["next"] == nil {
			break
		}
		must(t, json.Unmarshal(res["next"], &after))
	}
	if len(seen) != records || pages < 3 {
		t.Fatalf("%d records in %d pages", len(seen), pages)
	}
}

package main

// REVIEW-1787 B3, the reviewer's probes (review1787_store_test.go) and the design 2.4 (a) and (d) cases over the REAL session
// store (adapters/sqlite behind lifecycleverbs.Session), not a map that a test wrote to look like it. They live here because
// service/ may not import adapters/ (archtest): this is the one place both are wired together, as the core does.

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strconv"
	"testing"
	"time"

	"frostline/adapters/sqlite"
	"frostline/api/local"
	"frostline/api/wire"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
	lifecycleverbs "frostline/service/verbs/lifecycle"
)

const (
	storeBootDoc = `{"id":"s1","device":"d1","state":"launching","t_up":1099,"supervisor_pid":4242,"supervisor_t":1099.5}`
	storeReady   = `{"id":"s1","state":"ready","prefix":"/s/dn-aaaaaa/p"}`
)

// stopsOnly is a stopper whose host steps all succeed: the store is under test, not the Python steps.
type stopsOnly struct{ steps []string }

func (f *stopsOnly) note(s string) error { f.steps = append(f.steps, s); return nil }
func (f *stopsOnly) Begin(context.Context, ports.StopTarget, ports.StopWords) (ports.StopBegin, error) {
	return ports.StopBegin{}, f.note("begin")
}
func (f *stopsOnly) Refuse(context.Context, ports.StopTarget, ports.StopWords, string) error {
	return f.note("refuse")
}
func (f *stopsOnly) Ask(context.Context, ports.StopTarget, ports.StopWords, string) (ports.StopAsk, error) {
	return ports.StopAsk{By: json.RawMessage(`{"why":"probe","verb":"down"}`)}, f.note("ask")
}
func (f *stopsOnly) Reap(context.Context, ports.StopTarget, ports.StopWords, string) (ports.StopAnswer, error) {
	return nil, f.note("reap")
}
func (f *stopsOnly) Finish(context.Context, ports.StopTarget, ports.StopWords, string, *ports.StopFinish) (ports.StopAnswer, error) {
	return ports.StopAnswer{"ok": json.RawMessage(`true`), "session": json.RawMessage(`"s1"`), "state": json.RawMessage(`"ended"`)}, f.note("finish")
}
func (f *stopsOnly) End(context.Context, ports.StopTarget) error { return f.note("end") }
func (f *stopsOnly) AllBegin(context.Context, ports.StopTarget) (json.RawMessage, error) {
	return nil, f.note("all-begin")
}
func (f *stopsOnly) AllEnd(context.Context, ports.StopTarget, ports.AllEnd) (ports.AllEnded, error) {
	return ports.AllEnded{Settled: true}, f.note("all-end")
}

// realStore is a core store with one device's record (launching, supervisor 4242 alive in a fake /proc), and a Down over it.
func realStore(t *testing.T, ready bool) (down *lifecycleverbs.Down, sessions *lifecycleverbs.Session, steps *stopsOnly) {
	t.Helper()
	state := t.TempDir()
	store, err := sqlite.Open(t.Context(), filepath.Join(state, "state.sqlite"), sqlite.Options{})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = store.Close() })
	if _, err := store.PutSession(t.Context(), "d1", []byte(storeBootDoc), nil); err != nil { // a record starts as launching
		t.Fatal(err)
	}
	sessions = &lifecycleverbs.Session{Store: store, State: state}
	if ready {
		wrote, err := sessions.Merge(t.Context(), "d1", []byte(storeReady), []string{"state", "prefix"}, map[string]json.RawMessage{"id": json.RawMessage(`"s1"`)})
		if err != nil || !wrote {
			t.Fatalf("the runner's ready: %v %v", wrote, err)
		}
	}
	proc := t.TempDir() // a supervisor is alive while its command line is there
	if err := os.MkdirAll(filepath.Join(proc, "4242"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(proc, "4242", "cmdline"), []byte("python\x00frostline.py\x00_supervise\x00s1\x00"), 0o600); err != nil {
		t.Fatal(err)
	}
	steps = &stopsOnly{}
	down = &lifecycleverbs.Down{Stopper: steps, Sessions: sessions,
		Reads: lifecycleverbs.Reads{
			Judge: func() service.Judge { return service.Judge{Procfs: proc, Now: time.Unix(1100, 0)} },
			Now:   func() time.Time { return time.Unix(1100, 0) },
		},
		Claim: func(context.Context, string, time.Duration) (func(), error) { return func() {}, nil },
		Exit: func(_ context.Context, pid int, _ time.Duration) (bool, error) {
			return true, os.RemoveAll(filepath.Join(proc, strconv.Itoa(pid)))
		}}
	return down, sessions, steps
}

func storeField(t *testing.T, s *lifecycleverbs.Session, field string) json.RawMessage {
	t.Helper()
	raw, _, err := s.Get(t.Context(), "d1")
	if err != nil {
		t.Fatal(err)
	}
	var m map[string]json.RawMessage
	_ = json.Unmarshal(raw, &m)
	return m[field]
}

func downOn(t *testing.T, d *lifecycleverbs.Down) string {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.NativeDecoders(&cat)["down"](json.RawMessage(`{}`))
	if err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	c := &service.Request{Stdout: &out, Output: wire.OutputJSON, Args: args, Team: true, Device: "d1",
		Principal: local.Principal{Role: local.RoleMember, Account: "alice", UID: 1001}}
	if _, err := d.Handle(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	return out.String()
}

// The probe's first half: the merges as down.go first sent them (no id) never landed; the store applies a merge only to the
// record whose id the document carries.
func TestProbe1787MergeWithoutIDNeverWrites(t *testing.T) {
	_, s, _ := realStore(t, false)
	expect := map[string]json.RawMessage{"id": json.RawMessage(`"s1"`)}
	wrote, err := s.Merge(t.Context(), "d1", []byte(`{"stop_by":{"why":"probe"}}`), []string{"stop_by"}, expect)
	if err != nil || !wrote || string(storeField(t, s, "stop_by")) != `{"why":"probe"}` {
		t.Fatalf("B3: the core's own stop_by write does not land on the real store: wrote=%v err=%v stored=%s", wrote, err, storeField(t, s, "stop_by"))
	}
	wrote, err = s.Merge(t.Context(), "d1", []byte(`{"state":"ended","ended":1101}`), []string{"state", "ended"}, expect)
	if err != nil || !wrote || string(storeField(t, s, "state")) != `"ended"` {
		t.Fatalf("B3: the core's own ended write does not land on the real store: wrote=%v err=%v state=%s", wrote, err, storeField(t, s, "state"))
	}
}

// B3 end to end, design 2.4 (d): a down during boot ends the record, and the stop that did it is on it.
func TestProbe1787DownDuringBootEndsTheRecordOnTheRealStore(t *testing.T) {
	d, s, steps := realStore(t, false)
	answer := downOn(t, d)
	if st := string(storeField(t, s, "state")); st != `"ended"` {
		t.Fatalf("B3: after %s (steps %q) the stored record is %s (stop_by=%s)", answer, steps.steps, st, storeField(t, s, "stop_by"))
	}
	if by := string(storeField(t, s, "stop_by")); by != `{"why":"probe","verb":"down"}` {
		t.Fatalf("stop_by %s", by)
	}
}

// Design 2.4 (a): a killed runner's session is ended after its teardown, with the stop that ended it on the record.
func TestAKilledRunnersSessionIsEndedAndNamesItsStopOnTheRealStore(t *testing.T) {
	d, s, steps := realStore(t, true)
	answer := downOn(t, d)
	if st := string(storeField(t, s, "state")); st != `"ended"` {
		t.Fatalf("after %s (steps %q) the stored record is %s", answer, steps.steps, st)
	}
	if by := string(storeField(t, s, "stop_by")); by != `{"why":"probe","verb":"down"}` || len(storeField(t, s, "ended")) == 0 {
		t.Fatalf("stop_by %s, ended %s", by, storeField(t, s, "ended"))
	}
}

// REVIEW-1286 F9: the first stop asked is the one that ended it; a second down does not rename it.
func TestTheFirstStopStaysTheOneOnTheRecordOnTheRealStore(t *testing.T) {
	d, s, _ := realStore(t, true)
	downOn(t, d)
	first := string(storeField(t, s, "stop_by"))
	wrote, err := s.Merge(t.Context(), "d1", []byte(`{"stop_by":{"why":"second"}}`), []string{"stop_by"}, map[string]json.RawMessage{"id": json.RawMessage(`"s1"`)})
	if err != nil || !wrote {
		t.Fatalf("merge: %v %v", wrote, err)
	}
	if got := string(storeField(t, s, "stop_by")); got != first {
		t.Fatalf("stop_by was renamed: %s -> %s", first, got)
	}
}

// A merge for one session never lands on another's record, whichever way the document names it.
func TestAMergeForOneSessionNeverTouchesAnother(t *testing.T) {
	_, s, _ := realStore(t, false)
	expect := map[string]json.RawMessage{"id": json.RawMessage(`"s9"`)}
	if wrote, err := s.Merge(t.Context(), "d1", []byte(`{"state":"ended"}`), []string{"state"}, expect); err != nil || wrote {
		t.Fatalf("merge for s9 on s1's record: wrote=%v err=%v", wrote, err)
	}
	if _, err := s.Merge(t.Context(), "d1", []byte(`{"id":"s1","state":"ended"}`), []string{"state"}, expect); err == nil {
		t.Fatal("a document naming s1 was taken for a merge meant for s9")
	}
	if got := string(storeField(t, s, "state")); got != `"launching"` {
		t.Fatalf("the record is %s", got)
	}
}

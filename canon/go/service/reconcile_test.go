package service

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"testing"
	"time"

	"frostline/domain/lifecycle"
	"frostline/internal/events"
)

// fakeRecords is an in-memory SessionRecords with the store's compare-and-set on the expect fields.
type fakeRecords struct {
	docs   map[string]map[string]json.RawMessage
	before func() // runs between Sessions and the merge: a supervisor that writes meanwhile
	merges int
}

func (f *fakeRecords) SessionRows(context.Context) (map[string]json.RawMessage, map[string]int64, error) {
	out, revs := map[string]json.RawMessage{}, map[string]int64{}
	for k, v := range f.docs {
		b, _ := json.Marshal(v)
		out[k], revs[k] = b, 7
	}
	if f.before != nil {
		f.before()
	}
	return out, revs, nil
}

func (f *fakeRecords) MergeSession(_ context.Context, key string, doc []byte, fields []string, expect map[string]json.RawMessage,
	_ ...lifecycle.BoxState) (bool, int64, error) {
	cur, ok := f.docs[key]
	if !ok {
		return false, 0, nil
	}
	for k, v := range expect {
		have := string(cur[k])
		if have == "" {
			have = "null" // the store compares a missing field as null
		}
		if have != string(v) {
			return false, 0, nil
		}
	}
	var in map[string]json.RawMessage
	if err := json.Unmarshal(doc, &in); err != nil {
		return false, 0, err
	}
	for _, k := range fields {
		cur[k] = in[k]
	}
	f.merges++
	return true, int64(f.merges), nil
}

func record(t *testing.T, s string) map[string]json.RawMessage {
	t.Helper()
	var m map[string]json.RawMessage
	if err := json.Unmarshal([]byte(s), &m); err != nil {
		t.Fatal(err)
	}
	return m
}

// selfSupervisor is a record's supervisor fields for the test process itself: a live supervisor, known by its pidfs inode.
func selfSupervisor(t *testing.T) (int, uint64) {
	t.Helper()
	ino, ok := events.Inode(os.Getpid())
	if !ok {
		t.Fatal("no pidfs inode for the test process")
	}
	return os.Getpid(), ino
}

func TestReconcileLeavesALiveSupervisorAndEndsADeadOne(t *testing.T) {
	now := time.Now()
	pid, ino := selfSupervisor(t)
	f := &fakeRecords{docs: map[string]map[string]json.RawMessage{
		"live":   record(t, fmt.Sprintf(`{"id":"s-live","state":"ready","boot_id":"b1","supervisor_pid":%d,"supervisor_ino":%d}`, pid, ino)),
		"gone":   record(t, `{"id":"s-gone","state":"ready","boot_id":"b1","supervisor_pid":9999}`),
		"reboot": record(t, fmt.Sprintf(`{"id":"s-old","state":"standby","boot_id":"b0","supervisor_pid":%d,"supervisor_ino":%d}`, pid, ino)),
		"done":   record(t, `{"id":"s-done","state":"ended","boot_id":"b1","supervisor_pid":9999}`),
	}}
	judge := Judge{BootID: "b1", Now: now}
	live, ended, err := Reconcile(t.Context(), f, nil, judge, time.Second)
	if err != nil || live != 1 || ended != 2 {
		t.Fatalf("Reconcile = %d live, %d ended, %v; want 1, 2, nil", live, ended, err)
	}
	if got := string(f.docs["live"]["state"]); got != `"ready"` {
		t.Fatalf("a live supervisor's record changed: %s", got)
	}
	for key, why := range map[string]string{"gone": `"supervisor exited before cleanup"`, "reboot": `"previous boot"`} {
		d := f.docs[key]
		if string(d["state"]) != `"failed"` || string(d["orphaned"]) != "true" || string(d["why"]) != why {
			t.Errorf("%s: %s", key, d)
		}
	}
	if string(f.docs["gone"]["fence"]) != `{"generation":1,"app_epoch":0}` || f.docs["gone"]["generation"] != nil {
		t.Errorf("the orphan record carries no fence: %s", f.docs["gone"])
	}
	if string(f.docs["reboot"]["previous_state"]) != `"standby"` {
		t.Errorf("previous_state: %s", f.docs["reboot"]["previous_state"])
	}
	// the verdict is written once: a second pass finds nothing to end
	if live, ended, err := Reconcile(t.Context(), f, nil, judge, time.Second); err != nil || live != 1 || ended != 0 {
		t.Fatalf("second pass = %d, %d, %v", live, ended, err)
	}
}

// An up that died between its launching record and starting a supervisor leaves a record with no supervisor: it stays
// launching for 600 s, then reconcile fails it.
func TestReconcileAbandonedLaunchingRecord(t *testing.T) {
	now := time.Now()
	fresh := fmt.Sprintf(`{"id":"a","state":"launching","boot_id":"b1","t_up":%f}`, float64(now.Add(-30*time.Second).UnixNano())/1e9)
	old := fmt.Sprintf(`{"id":"b","state":"launching","boot_id":"b1","t_up":%f}`, float64(now.Add(-11*time.Minute).UnixNano())/1e9)
	f := &fakeRecords{docs: map[string]map[string]json.RawMessage{"fresh": record(t, fresh), "old": record(t, old)}}
	live, ended, err := Reconcile(t.Context(), f, nil, Judge{BootID: "b1", Now: now}, time.Second)
	if err != nil || live != 1 || ended != 1 {
		t.Fatalf("Reconcile = %d, %d, %v", live, ended, err)
	}
	if string(f.docs["old"]["state"]) != `"failed"` || string(f.docs["fresh"]["state"]) != `"launching"` {
		t.Fatalf("fresh %s old %s", f.docs["fresh"]["state"], f.docs["old"]["state"])
	}
}

// A supervisor that moves its record on while reconcile decides is never overwritten (compare-and-set on the state).
func TestReconcileNeverOverwritesAConcurrentWrite(t *testing.T) {
	f := &fakeRecords{docs: map[string]map[string]json.RawMessage{
		"d": record(t, `{"id":"s","state":"launching","boot_id":"b1","supervisor_pid":9999}`)}}
	f.before = func() { f.docs["d"]["state"] = json.RawMessage(`"ready"`) }
	_, ended, err := Reconcile(t.Context(), f, nil, Judge{BootID: "b1", Now: time.Now()}, time.Second)
	if err != nil || ended != 0 || string(f.docs["d"]["state"]) != `"ready"` {
		t.Fatalf("ended %d err %v state %s", ended, err, f.docs["d"]["state"])
	}
}

// #2134: the supervisor is known by its pidfs inode, never by /proc: the right pid with another inode (a reused pid), a record
// written before the inode was (none), and a supervisor that exited are gone; the right pair runs whatever /proc shows.
func TestJudgeKnowsTheSupervisorByItsPidfsInode(t *testing.T) {
	now := time.Now()
	pid, ino := selfSupervisor(t)
	for name, c := range map[string]struct {
		rec  SessionRecord
		want Verdict
	}{
		"its inode":      {SessionRecord{ID: "s", State: "ready", SupervisorPID: pid, SupervisorIno: ino}, Alive},
		"another inode":  {SessionRecord{ID: "s", State: "ready", SupervisorPID: pid, SupervisorIno: ino + 1}, SupervisorGone},
		"no inode (old)": {SessionRecord{ID: "s", State: "ready", SupervisorPID: pid}, SupervisorGone},
		"no such pid":    {SessionRecord{ID: "s", State: "ready", SupervisorPID: 1 << 30, SupervisorIno: ino}, SupervisorGone},
	} {
		if v := (Judge{Now: now}).Judge(&c.rec); v != c.want {
			t.Errorf("%s: Judge = %v, want %v", name, v, c.want)
		}
	}
}

// A record whose state the lifecycle table has no phase for is left as it is, and a fence the document carries must still hold.
func TestReconcileLeavesUnknownStatesAndHonoursTheFence(t *testing.T) {
	f := &fakeRecords{docs: map[string]map[string]json.RawMessage{
		"odd":   record(t, `{"id":"o","state":"building","boot_id":"b1","supervisor_pid":9999}`),
		"fence": record(t, `{"id":"f","state":"ready","boot_id":"b1","supervisor_pid":9999,"fence":{"generation":4,"app_epoch":2}}`)}}
	f.before = func() { f.docs["fence"]["fence"] = json.RawMessage(`{"generation":5,"app_epoch":0}`) } // a newer one took the device
	_, ended, err := Reconcile(t.Context(), f, nil, Judge{BootID: "b1", Now: time.Now()}, time.Second)
	if err != nil || ended != 0 || string(f.docs["odd"]["state"]) != `"building"` || string(f.docs["fence"]["state"]) != `"ready"` {
		t.Fatalf("ended %d err %v odd %s fence %s", ended, err, f.docs["odd"]["state"], f.docs["fence"]["state"])
	}
}

// REVIEW-1746 N2 (probe D): a record that gets a supervisor between the judgement and the write, in the same state, is
// not the record that was judged: nothing is written.
func TestReconcileNeverOverwritesANewSupervisor(t *testing.T) {
	for name, doc := range map[string]string{
		"first supervisor": `{"id":"up1","state":"launching","t_up":1}`,
		"another one":      `{"id":"up1","state":"ready","supervisor_pid":999999,"t_up":1}`,
	} {
		book := &fakeRecords{docs: map[string]map[string]json.RawMessage{"d1": record(t, doc)}}
		book.before = func() { book.docs["d1"]["supervisor_pid"] = json.RawMessage("4242") }
		_, orphaned, err := Reconcile(t.Context(), book, nil, Judge{Now: time.Now()}, time.Second)
		if err != nil || orphaned != 0 || book.merges != 0 {
			t.Errorf("%s: %d orphaned, %d merges, %v: %s", name, orphaned, book.merges, err, book.docs["d1"]["state"])
		}
	}
}

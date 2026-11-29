package service

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"testing"
	"time"

	"frostline/domain/lifecycle"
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

// procWith makes a /proc with one process whose command line is args.
func procWith(t *testing.T, pid int, args ...string) string {
	t.Helper()
	dir := filepath.Join(t.TempDir(), fmt.Sprint(pid))
	if err := os.MkdirAll(dir, 0o750); err != nil {
		t.Fatal(err)
	}
	var cmd []byte
	for _, a := range args {
		cmd = append(cmd, a...)
		cmd = append(cmd, 0)
	}
	if err := os.WriteFile(filepath.Join(dir, "cmdline"), cmd, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "stat"), []byte(fmt.Sprintf("%d (python3) S 1 1 1 0", pid)), 0o600); err != nil {
		t.Fatal(err)
	}
	return filepath.Dir(dir)
}

func TestReconcileLeavesALiveSupervisorAndEndsADeadOne(t *testing.T) {
	now := time.Now()
	proc := procWith(t, 4242, "python3", "/kit/frostline.py", "_supervise", "s-live")
	f := &fakeRecords{docs: map[string]map[string]json.RawMessage{
		"live":   record(t, `{"id":"s-live","state":"ready","boot_id":"b1","supervisor_pid":4242,"supervisor_t":1}`),
		"gone":   record(t, `{"id":"s-gone","state":"ready","boot_id":"b1","supervisor_pid":9999}`),
		"reboot": record(t, `{"id":"s-old","state":"standby","boot_id":"b0","supervisor_pid":4242}`),
		"done":   record(t, `{"id":"s-done","state":"ended","boot_id":"b1","supervisor_pid":9999}`),
	}}
	judge := Judge{Procfs: proc, BootID: "b1", Now: now}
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
	live, ended, err := Reconcile(t.Context(), f, nil, Judge{Procfs: t.TempDir(), BootID: "b1", Now: now}, time.Second)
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
	_, ended, err := Reconcile(t.Context(), f, nil, Judge{Procfs: t.TempDir(), BootID: "b1", Now: time.Now()}, time.Second)
	if err != nil || ended != 0 || string(f.docs["d"]["state"]) != `"ready"` {
		t.Fatalf("ended %d err %v state %s", ended, err, f.docs["d"]["state"])
	}
}

func TestJudgeGraceForAJustStartedSupervisor(t *testing.T) {
	now := time.Now()
	proc := procWith(t, 77, "bash") // not a supervisor command line
	fresh := &SessionRecord{ID: "s", State: "launching", SupervisorPID: 77, SupervisorT: json.RawMessage(fmt.Sprint(float64(now.Add(-time.Second).UnixNano()) / 1e9))}
	if v := (Judge{Procfs: proc, Now: now}).Judge(fresh); v != Alive {
		t.Fatalf("a supervisor started 1 s ago is %v", v)
	}
	stale := &SessionRecord{ID: "s", State: "launching", SupervisorPID: 77, SupervisorT: json.RawMessage(fmt.Sprint(float64(now.Add(-time.Minute).UnixNano()) / 1e9))}
	if v := (Judge{Procfs: proc, Now: now}).Judge(stale); v != SupervisorGone {
		t.Fatalf("a supervisor with another command line is %v", v)
	}
}

// A record whose state the lifecycle table has no phase for is left as it is, and a fence the document carries must still hold.
func TestReconcileLeavesUnknownStatesAndHonoursTheFence(t *testing.T) {
	f := &fakeRecords{docs: map[string]map[string]json.RawMessage{
		"odd":   record(t, `{"id":"o","state":"building","boot_id":"b1","supervisor_pid":9999}`),
		"fence": record(t, `{"id":"f","state":"ready","boot_id":"b1","supervisor_pid":9999,"fence":{"generation":4,"app_epoch":2}}`)}}
	f.before = func() { f.docs["fence"]["fence"] = json.RawMessage(`{"generation":5,"app_epoch":0}`) } // a newer one took the device
	_, ended, err := Reconcile(t.Context(), f, nil, Judge{Procfs: t.TempDir(), BootID: "b1", Now: time.Now()}, time.Second)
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
		_, orphaned, err := Reconcile(t.Context(), book, nil, Judge{Procfs: t.TempDir(), Now: time.Now()}, time.Second)
		if err != nil || orphaned != 0 || book.merges != 0 {
			t.Errorf("%s: %d orphaned, %d merges, %v: %s", name, orphaned, book.merges, err, book.docs["d1"]["state"])
		}
	}
}

// A supervisor parking as the Go worker (or coming back) is in execve: its command line reads empty for the whole window. A
// judge that called it gone would fail a ready session whose device is up.
func TestJudgeCountsAnExecInFlightAsAlive(t *testing.T) {
	now := time.Now()
	record := &SessionRecord{ID: "s-1", State: "ready", SupervisorPID: 4242, SupervisorT: json.RawMessage("1")}
	for name, c := range map[string]struct {
		state string
		want  Verdict
	}{
		"in exec":       {"4242 (python3) S 1 1 1 0 -1 4194560 0", Alive},
		"zombie":        {"4242 (python3) Z 1 1 1 0 -1 4194560 0", SupervisorGone},
		"kernel thread": {"4242 (kworker/0:1) I 2 0 0 0 -1 69238880 0", SupervisorGone},
	} {
		proc := procWith(t, 4242)
		if err := os.WriteFile(filepath.Join(proc, "4242", "stat"), []byte(c.state), 0o600); err != nil {
			t.Fatal(err)
		}
		if v := (Judge{Procfs: proc, Now: now}).Judge(record); v != c.want {
			t.Errorf("%s: Judge = %v, want %v", name, v, c.want)
		}
	}
	other := procWith(t, 4242, "sleep", "30") // another program at the pid: reuse
	if v := (Judge{Procfs: other, Now: now}).Judge(record); v != SupervisorGone {
		t.Errorf("a reused pid: Judge = %v, want SupervisorGone", v)
	}
}

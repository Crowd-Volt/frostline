package lifecycleverbs

import (
	"context"
	"encoding/json"
	"strings"
	"testing"
	"time"

	"frostline/ports"
)

// L4-a (INTENDED, the wait is events, never a timer): a liveness change that is neither an exit the check waits on nor a record
// write it watches is not seen until the wait ends (Python polled every 0.25 s and saw it at once). Here the meant record ends with no
// notice while its supervisor's exit wait stays open: the check still answers settled, by its timeout at the latest. When the
// change is seen is not pinned: a fallback poll would be fine.
func TestTheCheckSettlesOnAChangeWithNoExitAndNoRecordWrite(t *testing.T) {
	h := newDown(t, map[string]string{"d1": liveDoc})
	h.changed = func(string) <-chan struct{} { return make(chan struct{}) } // the store says nothing
	h.exitHook = func(ctx context.Context, _ int, _ time.Duration) (bool, error) {
		h.mu.Lock()
		h.docs["d1"] = endedDoc // ended right away, unannounced
		h.mu.Unlock()
		<-ctx.Done()
		return false, nil
	}
	h.clock = time.Now
	got := h.check(nil, checkIn(true, 0.4, [2]string{"d1", "s1"}))
	if !got.settled || len(got.live) != 0 {
		t.Fatalf("check %+v", got)
	}
}

// L4-f (NO-DIFF): Python's ps row gave a record with no session id the session None, which no meant (device, id) pair equals. Since
// #2603 a supervisor runs while its pid has the pidfs inode the record names, the id plays no part, so such a record can look
// alive: Go's match ignores an empty id, as Python's did, and the check settles on it.
func TestTheCheckDoesNotCountALiveLookingRecordWithNoSessionId(t *testing.T) {
	h := newDown(t, map[string]string{"d1": strings.Replace(liveDoc, `"id":"s1",`, "", 1)})
	got := h.check(nil, checkIn(false, 0, [2]string{"d1", ""}))
	if len(got.live) != 0 || !got.settled {
		t.Fatalf("check %+v", got)
	}
}

// L4-b (root ruling 12-08): a device whose pool lock the withdrawal could not take is named in the answer (which device and why, in
// plain words) and the call fails (cleanup-failed, exit code 1), while every device is still stopped: the withdrawal's trouble never
// keeps a session up.
func TestDownAllNamesADeviceWhoseRefillCouldNotBeWithdrawnAndStillStopsEveryDevice(t *testing.T) {
	doc := func(device, id, pid string) string {
		return `{"id":"` + id + `","device":"` + device + `","state":"ready","prefix":"/s/dn-` + id + `/p","t_up":1000,"supervisor_pid":` + pid + `,"supervisor_t":1099.5}`
	}
	h := newDown(t, map[string]string{"alice": doc("alice", "s1", "4242"), "bob": doc("bob", "s2", "4343")})
	h.stopper.finish = ans(map[string]any{"ok": true, "session": "s1", "state": "ended", "down_s": 1.5, "leftover": []any{}, "reaped": []any{}})
	h.stopper.withdraw = json.RawMessage(`["bob"]`)
	h.stopper.unwithdrawn = []ports.Unwithdrawn{{Device: "alice", Why: "its pool lock could not be opened"}}
	h.withProcs(proc(70, "/s/dn-s1/p"), proc(71, "/s/dn-s2/p"))
	reply, obj := h.call(member, "", `{"all":true,"wait":true}`)
	if reply.Code != 1 || obj["error"] != "cleanup-failed" || obj["ok"] == true {
		t.Fatalf("down --all: %+v %v", reply, obj)
	}
	rows, _ := obj["refills_not_withdrawn"].([]any)
	if len(rows) != 1 {
		t.Fatalf("refills_not_withdrawn %v", obj["refills_not_withdrawn"])
	}
	if row, _ := rows[0].(map[string]any); row["device"] != "alice" || row["why"] != "its pool lock could not be opened" {
		t.Fatalf("refills_not_withdrawn %v", rows)
	}
	if msg := text(obj, "message"); !strings.Contains(msg, "alice") {
		t.Fatalf("the message does not name the device: %q", msg)
	}
	if obj["count"] != float64(2) {
		t.Fatalf("stopped %v", obj["stopped"])
	}
	if len(h.stopper.finished) != 2 {
		t.Fatalf("%d devices were stopped, want both", len(h.stopper.finished))
	}
}

package lifecycleverbs

import (
	"errors"
	"fmt"
	"math"
	"strconv"
	"strings"
	"testing"

	"frostline/domain/nextstep"
	"frostline/domain/principal"
	"frostline/ports"
)

// The tree's retry text never asks for more time than the lab stop takes (a day).
func TestTheTreesRetryTextNeverAsksForMoreThanADay(t *testing.T) {
	for _, c := range []struct {
		timeout float64
		want    int
	}{{0, 120}, {10, 120}, {100, 200}, {50000, 86400}, {86400, 86400}, {1e18, 86400}, {math.NaN(), 120}, {math.Inf(1), 86400}} {
		got := downOpts{tree: true, timeout: c.timeout}.next(nextstep.Frostline("down")).Said("d1").Next
		if want := fmt.Sprintf("stack/tools/lab_down.sh --timeout %d", c.want); got != want {
			t.Errorf("timeout %v: %q, want %q", c.timeout, got, want)
		}
	}
}

// `down --timeout` takes the lab stop's bounds: a number of seconds above a day, zero, negative, NaN and infinite are a usage refusal.
func TestDownRefusesATimeoutOutsideItsBounds(t *testing.T) {
	for _, in := range []string{"0", "-1", "86400.5", "100000", "1e300", "-1e300"} {
		for _, args := range []string{`{"timeout":%s}`, `{"all":true,"timeout":%s}`, `{"wait":true,"timeout":%s}`} {
			h := newDown(t, map[string]string{"d1": liveDoc})
			reply, obj := h.call(member, "d1", fmt.Sprintf(args, in))
			if reply.Code != 2 || obj["error"] != "usage" || !strings.Contains(text(obj, "message"), "--timeout") || len(h.log) != 0 {
				t.Errorf("%s: %+v %v log %v", fmt.Sprintf(args, in), reply, obj, h.log)
			}
		}
	}
}

func TestDownRefusesANonFiniteTimeout(t *testing.T) {
	for _, v := range []float64{math.NaN(), math.Inf(1), math.Inf(-1)} {
		if ValidStopTimeout(v) {
			t.Errorf("%v passed", v)
		}
	}
}

func TestDownTakesATimeoutWithinItsBounds(t *testing.T) {
	for _, in := range []string{"86400", "240", "0.5"} {
		h := newDown(t, map[string]string{"d1": liveDoc})
		h.stopper.finish = ans(map[string]any{"ok": true, "session": "s1", "state": "ended", "down_s": 1.0, "leftover": []any{}})
		reply, obj := h.call(member, "d1", `{"timeout":`+in+`}`)
		if obj["error"] == "usage" || reply.Code == 2 {
			t.Errorf("timeout %s refused: %+v %v", in, reply, obj)
		}
		if want, _ := strconv.ParseFloat(in, 64); len(h.words) == 0 || h.words[0].Timeout != want {
			t.Errorf("timeout %s reached the stop as %v", in, h.words)
		}
	}
}

const aliceDoc = `{"id":"s1","device":"alice","state":"ready","prefix":"/s/dn-s1/p","t_up":1000,"supervisor_pid":4242,"supervisor_t":1099.5}`

// A failed stop is never hidden behind the refill message: both are said.
func TestDownAllSaysAFailedStopAndAnUnwithdrawnRefillBoth(t *testing.T) {
	h := newDown(t, map[string]string{"alice": aliceDoc})
	h.stopper.err = map[string]error{"finish": errors.New("the teardown broke")}
	h.stopper.unwithdrawn = []ports.Unwithdrawn{{Device: "alice", Why: "its pool lock could not be opened"}}
	h.withProcs(proc(70, "/s/dn-s1/p"))
	reply, obj := h.call(member, "", `{"all":true,"wait":true}`)
	msg := text(obj, "message")
	if reply.Code != 1 || obj["error"] != "cleanup-failed" || !strings.Contains(msg, "could not withdraw the pending refill of alice") ||
		!strings.Contains(msg, "stop of alice failed") {
		t.Fatalf("message %q: %+v", msg, reply)
	}
	if rows, _ := obj["refills_not_withdrawn"].([]any); len(rows) != 1 {
		t.Fatalf("refills_not_withdrawn %v", obj["refills_not_withdrawn"])
	}
	if failed, _ := obj["failed_stops"].([]any); len(failed) != 1 || failed[0] != "alice" {
		t.Fatalf("failed_stops %v", obj["failed_stops"])
	}
	if next, hint := text(obj, "next"), text(obj, "hint"); next != "frostline device list" || !strings.Contains(hint, "pool lock of") {
		t.Fatalf("next %q, hint %q", next, hint)
	}
}

// A failed stop alone: unchanged (its own words, no refill field, no failed_stops beyond the rows).
func TestDownAllSaysAFailedStopAlone(t *testing.T) {
	h := newDown(t, map[string]string{"alice": aliceDoc})
	h.stopper.err = map[string]error{"finish": errors.New("the teardown broke")}
	h.withProcs(proc(70, "/s/dn-s1/p"))
	reply, obj := h.call(member, "", `{"all":true,"wait":true}`)
	if reply.Code != 1 || obj["error"] != "cleanup-failed" || !strings.HasPrefix(text(obj, "message"), "down --all stopped 1 device(s) but a down failed") ||
		strings.Contains(text(obj, "message"), "refill") || obj["refills_not_withdrawn"] != nil {
		t.Fatalf("%+v %v", reply, obj)
	}
	if obj["teardown"] == "complete" || obj["cleanup_verified"] == true {
		t.Fatalf("teardown %v cleanup_verified %v of a stop that failed", obj["teardown"], obj["cleanup_verified"])
	}
}

// A refill that could not be withdrawn is the only trouble: every stop and the leftover check were done, so the teardown fields say
// so; the call still fails for the refill.
func TestDownAllWithOnlyAnUnwithdrawnRefillVerifiedTheTeardown(t *testing.T) {
	h := newDown(t, map[string]string{"alice": aliceDoc})
	h.stopper.finish = ans(map[string]any{"ok": true, "session": "s1", "state": "ended", "down_s": 1.5, "leftover": []any{}, "reaped": []any{}})
	h.stopper.unwithdrawn = []ports.Unwithdrawn{{Device: "alice", Why: "its pool lock could not be opened"}}
	h.withProcs(proc(70, "/s/dn-s1/p"))
	reply, obj := h.call(member, "", `{"all":true,"wait":true}`)
	if reply.Code != 1 || obj["error"] != "cleanup-failed" || !strings.Contains(text(obj, "message"), "could not withdraw the pending refill of alice") ||
		strings.Contains(text(obj, "message"), "stop of") {
		t.Fatalf("%+v %v", reply, obj)
	}
	if obj["teardown"] != "complete" || obj["cleanup_verified"] != true {
		t.Fatalf("teardown %v cleanup_verified %v: the teardown was verified", obj["teardown"], obj["cleanup_verified"])
	}
	if obj["failed_stops"] != nil {
		t.Fatalf("failed_stops %v", obj["failed_stops"])
	}
}

// The lab route's stop refuses a timeout outside the bounds before it reads anything or builds a deadline from it.
func TestTreeStopRefusesATimeoutOutsideItsBounds(t *testing.T) {
	for _, v := range []float64{math.NaN(), math.Inf(1), 0, -3, 86401, 1e300} {
		h := newDown(t, map[string]string{"": liveDoc})
		out := h.down().treeStop(t.Context(), principal.Principal{UID: 1000, PID: 77}, "/tree/stack/runs", "", v)
		if out["ok"] != false || out["error"] != "usage" || len(h.log) != 0 {
			t.Errorf("timeout %v: %v log %v", v, out, h.log)
		}
	}
}

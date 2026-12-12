package lifecycleverbs

import (
	"encoding/json"
	"slices"
	"testing"

	"frostline/domain/principal"
	"frostline/ports"
)

// a standby of the tree's: lab_down.py's ask never claimed it; the Go stop takes the standby claim the way a plain `down` does
const gdtL3cStandbyDoc = `{"id":"s1","state":"standby","standby":{"claimed_at":0},"run":"/tree/stack/runs/s1","t_up":1000,"supervisor_pid":4242,"supervisor_t":1099.5}`

func gdtL3cCaller() principal.Principal { return principal.Principal{UID: 1000, PID: 77} }

// The tree's stop of a standby takes the device's standby claim before the ask and lets it go once the ask is recorded (the
// Python lab stop asked with no claim, so a warm claim in progress could race it).
func TestTheTreesStopOfAStandbyTakesTheStandbyClaimBeforeTheAsk(t *testing.T) {
	h := newDown(t, map[string]string{soloKey: gdtL3cStandbyDoc})
	out := h.down().treeStop(t.Context(), gdtL3cCaller(), "/tree/stack/runs", "s1", 240)
	if out["ok"] != true || out["state"] != "ended" {
		t.Fatalf("stop: %v", out)
	}
	h.wantLog("begin", "claim", "ask", "merge:stop_by", "unclaim", "exit:4242", "finish", "merge:state,ended", "end")
	if !slices.Equal(h.claimed, []string{""}) {
		t.Fatalf("the claim was taken for %q", h.claimed)
	}
}

// A warm claim in progress on the standby is a refusal of the tree's stop, said as busy: nothing is asked or stopped.
func TestTheTreesStopOfAStandbyWhoseClaimIsBusyStopsNothing(t *testing.T) {
	h := newDown(t, map[string]string{soloKey: gdtL3cStandbyDoc})
	h.claimErr = ports.ErrClaimBusy
	out := h.down().treeStop(t.Context(), gdtL3cCaller(), "/tree/stack/runs", "s1", 240)
	if out["ok"] != false || out["error"] != "busy" {
		t.Fatalf("stop: %v", out)
	}
	for _, l := range h.log {
		if l == "ask" || l == "finish" || l == "exit:4242" {
			t.Fatalf("a step ran under a busy claim: %v", h.log)
		}
	}
}

// The tree's timeout answer: ok false, class timeout, the session, stopping, a partial teardown, and the supervisor still
// running as a remaining resource (lab_down.py said supervisor_pid and no teardown field).
func TestTheTreesTimeoutAnswerNamesTheSupervisorAsARemainingResource(t *testing.T) {
	h := newDown(t, map[string]string{soloKey: treeLiveDoc})
	h.exitGone = false
	out := h.down().treeStop(t.Context(), gdtL3cCaller(), "/tree/stack/runs", "", 1)
	if out["ok"] != false || out["error"] != "timeout" || out["session"] != "s1" || out["stopping"] != true || out["teardown"] != "partial" {
		t.Fatalf("stop: %v", out)
	}
	raw, _ := json.Marshal(out["remaining_resources"])
	if string(raw) != `[{"kind":"supervisor","pid":4242}]` {
		t.Fatalf("remaining resources %s", raw)
	}
	if _, old := out["supervisor_pid"]; old {
		t.Fatalf("the Python field is back: %v", out)
	}
}

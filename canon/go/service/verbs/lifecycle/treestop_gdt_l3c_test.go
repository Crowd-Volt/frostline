package lifecycleverbs

import (
	"encoding/json"
	"errors"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/domain/lifecycle"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/service"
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

// The tree's answers that tell the caller to try again name the tree's own lab_down.sh: `frostline down` and `frostline wait` are
// served by the account's core, which never sees a tree's launch (lab_down.py's timeout answer named nothing).
func TestTheTreesTimeoutAnswerNamesTheLabCommandAndNotFrostlineDown(t *testing.T) {
	h := newDown(t, map[string]string{soloKey: treeLiveDoc})
	h.exitGone = false
	out := h.down().treeStop(t.Context(), gdtL3cCaller(), "/tree/stack/runs", "", 1)
	next, _ := out["next"].(string)
	if !strings.HasPrefix(next, "stack/tools/lab_down.sh --timeout 120 ") || strings.Contains(next, "frostline ") {
		t.Fatalf("the lab route's timeout answer says %q", next)
	}
	long := h.down().treeStop(t.Context(), gdtL3cCaller(), "/tree/stack/runs", "", 100)
	if next, _ := long["next"].(string); !strings.HasPrefix(next, "stack/tools/lab_down.sh --timeout 200 ") {
		t.Fatalf("twice a long call's time: %q", next)
	}
}

// A warm claim in progress is the tree's busy answer, and it too names the lab command to run again.
func TestTheTreesBusyAnswerNamesTheLabCommandAndNotFrostlineDown(t *testing.T) {
	h := newDown(t, map[string]string{soloKey: gdtL3cStandbyDoc})
	h.claimErr = ports.ErrClaimBusy
	out := h.down().treeStop(t.Context(), gdtL3cCaller(), "/tree/stack/runs", "s1", 10)
	next, _ := out["next"].(string)
	if out["error"] != "busy" || !strings.HasPrefix(next, "stack/tools/lab_down.sh --timeout 120 ") {
		t.Fatalf("the lab route's busy answer: %v", out)
	}
}

// A device's own `down` (not the tree's) keeps naming the CLI's commands.
func TestADevicesTimeoutAnswerStillNamesFrostlineCommands(t *testing.T) {
	h := newDown(t, map[string]string{"d1": treeLiveDoc})
	h.exitGone = false
	_, err := h.down().one(t.Context(), &service.Request{Caller: service.Caller{Principal: gdtL3cCaller()}}, "d1",
		lifecycle.DownAsk{Session: "s1"}, downOpts{timeout: 1, wait: true}, time.Now())
	var f *service.Failure
	if !errors.As(err, &f) || !strings.Contains(f.Next, "frostline --device d1 wait --for device-gone") {
		t.Fatalf("next of %v", err)
	}
}

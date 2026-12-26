package status

import (
	"encoding/json"
	"fmt"
	"testing"
)

func f(v float64) *float64 { return &v }

// BUG-up-failed-no-reason: about 6-8 s after up the supervisor parks as the Go worker, an execve in its own pid. Its pidfs inode is
// the same through it, so a poll inside it reads Runs and the session is not failed; a supervisor that does not run (or a record
// with no inode, which events.Runs answers false) is failed with a reason.
func TestAStatusPollDuringTheParkExecIsNotFailed(t *testing.T) {
	const now = 1000.0
	for _, state := range []string{"first-ui", "ready", "relaunching"} {
		s := &Session{ID: "s1", State: state, BootID: "b", PID: 7, Ino: 99, SupervisorT: f(now - 6.5), TUp: f(now - 7), Run: "/r"}
		got := Build(&Inputs{Session: s, Liveness: Liveness{BootID: "b", Runs: true}, Now: now})
		if got.State != state || string(got.Reason) != "null" || got.Alive == nil || !*got.Alive {
			t.Errorf("%s while it runs: state %s reason %s", state, got.State, got.Reason)
		}
		got = Build(&Inputs{Session: s, Liveness: Liveness{BootID: "b"}, Now: now})
		if got.State != "failed" || !Meaningful(got.Reason) {
			t.Errorf("%s when it does not run: state %s reason %s", state, got.State, got.Reason)
		}
	}
}

// The state a person reads is ready once the server that answers look and tap serves; a record of an older kit, or a core that holds no
// channel, says nothing of it.
func TestAPhoneIsReadyOnceItAnswers(t *testing.T) {
	const now = 1000.0
	yes, no := true, false
	refused := &Session{ControlDue: &no}
	if !refused.Unanswered(Liveness{}) || refused.AnswersSoon(Liveness{}, now) {
		t.Error("a server that will not come is awaited, or not missed, by a core that holds no channel")
	}
	silent, serves := make(chan struct{}), make(chan struct{})
	close(serves)
	for name, tc := range map[string]struct {
		due     *bool
		serving chan struct{}
		want    string
		since   float64
	}{
		"older kit":                    {nil, silent, "ready", 1},
		"serves":                       {&yes, serves, "ready", 1},
		"on its way":                   {&yes, silent, "first-ui", 1},
		"unknown to this core":         {&yes, nil, "ready", 1},
		"long ago: the app does stand": {&yes, silent, "ready", ControlGraceS},
		"will not come":                {&no, silent, "ready", 1},
	} {
		s := &Session{ID: "s1", State: "ready", BootID: "b", PID: 7, Ino: 99, TUp: f(now - 20), ReadyAt: f(now - tc.since), ControlDue: tc.due, Run: "/r"}
		if got := Build(&Inputs{Session: s, Liveness: Liveness{BootID: "b", Runs: true, Serving: tc.serving}, Now: now}); got.State != tc.want {
			t.Errorf("%s: %s, not %s", name, got.State, tc.want)
		}
	}
}

// A failed answer always says why, whatever the record and the host's view of its supervisor: every state the kit writes, with
// and without a reason or a why, every supervisor pid, start time and up time, and every view of its liveness.
func TestAFailedAnswerAlwaysSaysWhy(t *testing.T) {
	const now = 1000.0
	states := []string{"booting", "launching", "launch-pending", "first-ui", "relaunching", "ready", "standby", "stopping",
		"failing", "failed", "ended", "orphaned"}
	texts := []json.RawMessage{nil, json.RawMessage("null"), json.RawMessage(`""`), json.RawMessage(`" "`), json.RawMessage(`"x"`),
		json.RawMessage(`{"code":"x"}`)}
	times := []*float64{nil, f(now - 1), f(now - 10), f(now - 700)}
	views := []Liveness{{BootID: "b"}, {BootID: "b", Runs: true}, {BootID: "other", Runs: true}, {Runs: true}, {}}
	n := 0
	for _, state := range states {
		for _, reason := range texts {
			for _, why := range texts {
				for _, pid := range []int{0, 7} {
					for _, st := range times {
						for _, up := range times {
							for _, l := range views {
								s := &Session{ID: "s1", State: state, BootID: "b", PID: pid, SupervisorT: st, TUp: up, Reason: reason, Why: why}
								got := Build(&Inputs{Session: s, Liveness: l, Now: now})
								eff := EffectiveState(s, l, SupervisorAlive(s, l), now)
								if (eff.Recorded == "failed") != (eff.Failure != nil) || eff.Failure != nil && !Meaningful(eff.Failure.Reason()) {
									t.Fatalf("%+v %+v: effective %+v", s, l, eff)
								}
								if got.State != "failed" {
									continue
								}
								n++
								if !Meaningful(got.Reason) {
									t.Fatalf("%+v %+v: failed with reason %s", s, l, got.Reason)
								}
							}
						}
					}
				}
			}
		}
	}
	if n == 0 {
		t.Fatal("no case was failed")
	}
}

func TestAFailedReasonIsTheRecordsThenItsWhyThenTheVerdict(t *testing.T) {
	const now = 1000.0
	gone := Liveness{BootID: "b", Runs: false}
	for _, tc := range []struct {
		state, reason, why, want string
		l                        Liveness
	}{
		{"failed", `"run-sh.log: the app did not start"`, `"previous boot"`, "run-sh.log: the app did not start", gone},
		{"failed", "null", `"supervisor exited before cleanup"`, "supervisor exited before cleanup", gone}, // reconcile's write
		{"failed", "null", "null", unrecordedFailure, gone},
		{"ready", "null", "null", "supervisor exited before cleanup", gone},
		{"ready", "null", "null", "previous boot", Liveness{BootID: "c", Runs: true}},
		{"failing", `"home not stable within 300 s of first UI"`, "null", "home not stable within 300 s of first UI", gone},
		{"failed", `""`, `" "`, unrecordedFailure, gone},
	} {
		s := &Session{ID: "s1", State: tc.state, BootID: "b", PID: 7, Reason: json.RawMessage(tc.reason), Why: json.RawMessage(tc.why)}
		got := Build(&Inputs{Session: s, Liveness: tc.l, Now: now})
		if want := fmt.Sprintf("%q", tc.want); got.State != "failed" || string(got.Reason) != want {
			t.Errorf("%+v: state %s reason %s, want failed %s", tc, got.State, got.Reason, want)
		}
	}
	s := &Session{ID: "s1", State: "failed", BootID: "b", PID: 7, Reason: json.RawMessage(`{"code":"x"}`)} // the record's own value
	if got := Build(&Inputs{Session: s, Liveness: gone, Now: now}); string(got.Reason) != `{"code":"x"}` {
		t.Errorf("an object reason: %s", got.Reason)
	}
}

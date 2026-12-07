package status

import (
	"encoding/json"
	"fmt"
	"testing"
)

func TestSupervisorCmdlineNeedsTheScriptTheVerbAndTheExactSession(t *testing.T) {
	for _, tc := range []struct {
		cmdline string
		want    bool
	}{
		{"python3\x00/kit/stack/tools/frostline.py\x00_supervise\x00s1\x00", true},
		{"python3\x00/kit/stack/tools/frostline.py\x00--device\x00d1\x00_supervise\x00s1", true},
		{"/kit/supervise-worker\x00supervise\x00--\x00python3\x00-B\x00/kit/frostline.py\x00_supervise\x00s1\x00", true}, // parked
		{"python3\x00/kit/stack/tools/frostline.py\x00_supervise\x00s10\x00", false},
		{"python3\x00/kit/stack/tools/frostline.py\x00tap\x00s1\x00", false},
		{"python3\x00/kit/frostline.pyc\x00_supervise\x00s1\x00", false},
		{"sleep\x00_supervise s1 frostline.py\x00", false},
		{"", false},
	} {
		if got := SupervisorCmdline([]byte(tc.cmdline), "s1"); got != tc.want {
			t.Errorf("%q: %v", tc.cmdline, got)
		}
	}
}

const supervise = "python3\x00/kit/frostline.py\x00_supervise\x00s1\x00"

func TestProcLivenessReadsTheCommandLineAndStat(t *testing.T) {
	for name, tc := range map[string]struct {
		cmdline []byte
		stat    string
		want    Liveness
	}{
		"supervisor":      {[]byte(supervise), "7 (python3) S 1 7 7 0 -1 4194560 0", Liveness{Matches: true, Running: true}},
		"in exec":         {[]byte{}, "7 (python3) R 1 7 7 0 -1 4194560 0", Liveness{Running: true, InExec: true}},
		"zombie":          {[]byte{}, "7 (python3) Z 1 7 7 0 -1 4194560 0", Liveness{}},
		"kernel thread":   {[]byte{}, "7 (kworker/0:1) I 2 0 0 0 -1 69238880 0", Liveness{Running: true}},
		"unreadable":      {nil, "7 (python3) S 1 7 7 0 -1 4194560 0", Liveness{Running: true}},
		"short stat":      {[]byte{}, "7 (python3) S 1", Liveness{Running: true}},
		"paren in comm":   {[]byte{}, "7 (a) b) R 1 7 7 0 -1 0 0", Liveness{Running: true, InExec: true}},
		"truncated stat":  {[]byte(supervise), "7 (python3)", Liveness{Matches: true}},
		"garbage stat":    {[]byte{}, "garbage", Liveness{}},
		"another program": {[]byte("sleep\x0030\x00"), "7 (sleep) S 1 7 7 0 -1 4194560 0", Liveness{Running: true}},
	} {
		got := ProcLiveness("b", tc.cmdline, []byte(tc.stat), "s1")
		tc.want.BootID = "b"
		if got != tc.want {
			t.Errorf("%s: %+v, want %+v", name, got, tc.want)
		}
	}
}

func f(v float64) *float64 { return &v }

// BUG-up-failed-no-reason: about 6-8 s after up the supervisor parks as the Go worker, an execve in its own pid. A status poll
// that read /proc/<pid>/cmdline inside that execve (it reads empty) called the session failed, with no reason, while the app ran.
func TestAStatusPollDuringTheParkExecIsNotFailed(t *testing.T) {
	const now = 1000.0
	for _, state := range []string{"first-ui", "ready", "relaunching"} {
		s := &Session{ID: "s1", State: state, BootID: "b", PID: 7, SupervisorT: f(now - 6.5), TUp: f(now - 7), Run: "/r"}
		l := ProcLiveness("b", []byte{}, []byte("7 (python3) R 1 7 7 0 -1 4194560 0"), "s1")
		got := Build(&Inputs{Session: s, Liveness: l, Now: now})
		if got.State != state || string(got.Reason) != "null" || got.Alive == nil || !*got.Alive {
			t.Errorf("%s during the park execve: state %s reason %s alive %v", state, got.State, got.Reason, got.Alive != nil && *got.Alive)
		}
	}
}

// A failed answer always says why, whatever the record and the host's view of its supervisor: every state the kit writes, with
// and without a reason or a why, every supervisor pid, start time and up time, and every reading of /proc.
func TestAFailedAnswerAlwaysSaysWhy(t *testing.T) {
	const now = 1000.0
	states := []string{"booting", "launching", "launch-pending", "first-ui", "relaunching", "ready", "standby", "stopping",
		"failing", "failed", "ended", "orphaned"}
	texts := []json.RawMessage{nil, json.RawMessage("null"), json.RawMessage(`""`), json.RawMessage(`" "`), json.RawMessage(`"x"`),
		json.RawMessage(`{"code":"x"}`)}
	times := []*float64{nil, f(now - 1), f(now - 10), f(now - 700)}
	views := []Liveness{{BootID: "b"}, {BootID: "b", Matches: true, Running: true}, {BootID: "b", Running: true},
		{BootID: "b", Running: true, InExec: true}, {BootID: "other", Matches: true, Running: true}, {}}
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
								eff := EffectiveState(s, l, SupervisorAlive(s, l, now), now)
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
	gone := Liveness{BootID: "b", Running: false}
	for _, tc := range []struct {
		state, reason, why, want string
		l                        Liveness
	}{
		{"failed", `"run-sh.log: the app did not start"`, `"previous boot"`, "run-sh.log: the app did not start", gone},
		{"failed", "null", `"supervisor exited before cleanup"`, "supervisor exited before cleanup", gone}, // reconcile's write
		{"failed", "null", "null", unrecordedFailure, gone},
		{"ready", "null", "null", "supervisor exited before cleanup", gone},
		{"ready", "null", "null", "previous boot", Liveness{BootID: "c", Matches: true}},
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

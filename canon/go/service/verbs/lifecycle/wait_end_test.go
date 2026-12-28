package lifecycleverbs

import (
	"context"
	"encoding/json"
	"maps"
	"os"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/ports"
	"frostline/service"
)

// A session stays up after its app and its record goes on saying ready: `wait --for ready` does not. It gives a relaunch as long as it
// gives an `up` that was started beside it, and no more.
func TestWaitForReadyKnowsAnAppThatHasEnded(t *testing.T) {
	ready := map[string]any{"id": "s1", "run": "/state/runs/s1", "state": "ready", "first_ui": true, "supervisor_pid": 7, "t_up": 990.0, "boot_id": "b"}
	exit := json.RawMessage(`{"pid":41,"exit_signal":"SIGTRAP","verified":true}`)
	for name, tc := range map[string]struct {
		args    string
		back    float64 // the app runs again after so many seconds; 0: nobody starts it
		least   float64
		took    float64 // at most
		refused bool
	}{
		"nobody starts it again":                {args: `{"cond":["ready"],"timeout":60}`, refused: true, least: waitGraceS, took: waitGraceS + 0.3},
		"a relaunch beside the wait":            {args: `{"cond":["ready"],"timeout":60}`, back: 7.4, took: 7.8},
		"no time for one":                       {args: `{"cond":["ready"],"timeout":0}`, refused: true, took: 0},
		"its first screen was there, and stays": {args: `{"cond":["first-ui"],"timeout":60}`, took: 0},
	} {
		t.Run(name, func(t *testing.T) {
			rig := newWaitRig(t, ready, nil, nil)
			began := rig.clock
			rig.h.AppEnded = func(context.Context, string) (json.RawMessage, bool) {
				return exit, tc.back == 0 || rig.clock.Sub(began).Seconds() < tc.back
			}
			reply, body, _ := rig.run(t, tc.args)
			if took := rig.clock.Sub(began).Seconds(); took > tc.took || took < tc.least {
				t.Errorf("it took %.2f s, want %.2f to %.2f", took, tc.least, tc.took)
			}
			if !tc.refused {
				if reply.Code != 0 || body["ok"] != true {
					t.Fatalf("%+v %v", reply, body)
				}
				return
			}
			message, _ := body["message"].(string)
			next, _ := body["next"].(string)
			if reply.Code != 6 || body["error"] != "gone" || body["why"] != "app-exited" || body["app_exit"] == nil ||
				!strings.HasPrefix(message, "the app ended (SIGTRAP)") || next != "frostline autopsy" || body["hint"] == nil {
				t.Fatalf("exit %d %v", reply.Code, body)
			}
		})
	}
}

// A device whose display stands is not ready. It may come back by itself, so the wait goes on; at its end it says what it saw.
func TestWaitForReadyWaitsForADisplayThatStands(t *testing.T) {
	ready := map[string]any{"id": "s1", "run": "/state/runs/s1", "state": "ready", "first_ui": true, "supervisor_pid": 7, "t_up": 990.0, "boot_id": "b"}
	noTime := maps.Clone(ready) // ready, and its record does not say when the first picture came
	delete(noTime, "first_ui")
	for name, tc := range map[string]struct {
		of   map[string]any // the session's record; nil: ready
		args string
		back float64 // it draws again after so many seconds
		took float64 // at most
		ok   bool
	}{
		"it comes back":                         {args: `{"cond":["ready"],"timeout":60}`, back: 3, took: 5, ok: true},
		"it does not":                           {args: `{"cond":["ready"],"timeout":20}`, back: 1000, took: 22},
		"its first screen was there, and stays": {args: `{"cond":["first-ui"],"timeout":60}`, back: 1000, took: 0, ok: true},
		"a first screen is not asked to go on":  {of: noTime, args: `{"cond":["first-ui"],"timeout":60}`, back: 1000, took: 0, ok: true},
	} {
		t.Run(name, func(t *testing.T) {
			doc := tc.of
			if doc == nil {
				doc = ready
			}
			rig := newWaitRig(t, doc, nil, nil)
			began := rig.clock
			rig.h.DisplayHeld = func(context.Context, string) bool { return rig.clock.Sub(began).Seconds() < tc.back }
			reply, body, _ := rig.run(t, tc.args)
			took := rig.clock.Sub(began).Seconds()
			if took > tc.took || tc.ok && tc.took > 0 && took < tc.back || (reply.Code == 0) != tc.ok || body["ok"] != tc.ok {
				t.Fatalf("after %.2f s: %+v %v", took, reply, body)
			}
			if raw, _ := json.Marshal(body); !tc.ok && !strings.Contains(string(raw), `"display":"stalled"`) {
				t.Fatalf("it does not say what it saw: %s", raw)
			}
		})
	}
}

// The table is that of look, tap and status (observeverbs.TestEveryReadSaysWhoEndedTheApp).
func TestWaitForReadySaysWhoEndedTheApp(t *testing.T) {
	raw, err := os.ReadFile("../../../domain/observe/testdata/app-ends.json")
	if err != nil {
		t.Fatal(err)
	}
	var ends []struct {
		Name     string          `json:"name"`
		KilledBy string          `json:"killed_by"`
		Says     string          `json:"says"`
		Next     string          `json:"next"`
		Record   json.RawMessage `json:"record"`
	}
	if err := json.Unmarshal(raw, &ends); err != nil || len(ends) < 4 {
		t.Fatal(err, len(ends))
	}
	for _, end := range ends {
		rig := newWaitRig(t, map[string]any{"id": "s1", "run": "/state/runs/s1", "state": "ready", "first_ui": true, "supervisor_pid": 7, "t_up": 990.0, "boot_id": "b"}, nil, nil)
		rig.h.AppEnded = func(context.Context, string) (json.RawMessage, bool) { return end.Record, true }
		reply, body, _ := rig.run(t, `{"cond":["ready"],"timeout":60}`)
		message, _ := body["message"].(string)
		next, _ := body["next"].(string)
		exit, _ := body["app_exit"].(map[string]any)
		by, _ := exit["killed_by"].(string)
		if reply.Code != 6 || body["why"] != "app-exited" || by != end.KilledBy || !strings.Contains(message, end.Says) ||
			end.KilledBy == "" && strings.Contains(message, "Frostline") || next != end.Next {
			t.Errorf("an app ended %s: exit %d %v", end.Name, reply.Code, body)
		}
	}
}

// Nothing answers look and tap for an app that has ended, so both could be said of it. That it ended is the one that helps.
func TestWaitForReadySaysTheEndAndNotTheMissingAnswer(t *testing.T) {
	for _, due := range []bool{true, false} {
		record := readyRecord(map[string]any{"control_due": due, "control_why": "no pin"})
		a := &answering{record: record, known: true}
		rig := newWaitRig(t, record, nil, nil)
		rig.h.StatusHost = fakeHost{session: func(context.Context, string) (ports.StatusSession, error) { return statusSession(t, record), nil }, liveness: a.liveness}
		rig.h.AppEnded = func(context.Context, string) (json.RawMessage, bool) {
			return json.RawMessage(`{"pid":41,"exit_status":0}`), true
		}
		reply, body, _ := rig.run(t, `{"cond":["ready"],"timeout":60}`)
		if waited, _ := body["waited_s"].(float64); reply.Code != 6 || body["why"] != "app-exited" || waited < waitGraceS || waited > waitGraceS+0.3 {
			t.Errorf("due %v: exit %d %v", due, reply.Code, body)
		}
	}
}

// While a relaunch is under way nothing is to be read again before the record changes: the time that an ended app was given can be over
// then, and a wait that counted on with it would look every millisecond until the app is back.
func TestWaitForReadyRestsWhileTheAppIsStartedAgain(t *testing.T) {
	record := map[string]any{"id": "s1", "run": "/state/runs/s1", "state": "relaunching", "first_ui": true, "supervisor_pid": 7, "t_up": 990.0, "boot_id": "b"}
	rig := newWaitRig(t, record, nil, nil)
	rig.h.AppEnded = func(context.Context, string) (json.RawMessage, bool) { return nil, true }
	c := through(&rig.h.Reads, false, &service.Request{Args: decoded(t, "wait", `{"cond":["ready"]}`), Output: wire.OutputJSON})
	seen := rig.clock.Add(-time.Minute)
	run := &waitRun{h: rig.h, c: c, cond: "ready", restartS: waitGraceS, endSeen: &seen}
	if rep := run.probe(t.Context()); rep.done || rep.stop != nil || run.untilRestart() != waitSafety {
		t.Errorf("it looks again in %v: %+v", run.untilRestart(), rep)
	}
}

// Nothing changes in the record when nobody starts the app again: the wait looks again by itself once the time for it is over.
func TestWaitForReadyWakesWhenTheTimeForARestartIsOver(t *testing.T) {
	now := time.Unix(1000, 0)
	run := &waitRun{h: &Wait{Clock: func() time.Time { return now }}, restartS: waitGraceS}
	if d := run.untilRestart(); d != waitSafety {
		t.Errorf("the app runs: %v", d)
	}
	seen := now
	run.endSeen = &seen
	for _, tc := range []struct{ after, want time.Duration }{
		{0, 8 * time.Second}, {7900 * time.Millisecond, 100 * time.Millisecond}, {9 * time.Second, time.Millisecond},
	} {
		if now = seen.Add(tc.after); run.untilRestart() != tc.want {
			t.Errorf("%v after the end: %v, want %v", tc.after, run.untilRestart(), tc.want)
		}
	}
}

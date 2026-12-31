package lifecycleverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"maps"
	"os"
	"reflect"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/nextstep"
	"frostline/domain/principal"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/service"
)

// waitRig is a wait on a fake clock: each sleep moves it, so a wait of minutes takes no time.
type waitRig struct {
	h *Wait
	// under answers whether an `up` is under way (service.Request.UpUnderWay); nil: a call the server did not make.
	under func(device wire.DeviceID) bool
	clock time.Time
	asked []string
}

func newWaitRig(t *testing.T, session map[string]any, sessErr error, steps map[string]map[string]json.RawMessage) *waitRig {
	t.Helper()
	r := &waitRig{clock: time.Unix(1000, 0)}
	host := fakeHost{
		session: func(context.Context, string) (ports.StatusSession, error) {
			if sessErr != nil {
				return ports.StatusSession{}, sessErr
			}
			return statusSession(t, session), nil
		},
		liveness: func(int, uint64) status.Liveness { return status.Liveness{BootID: "b", Runs: true} },
	}
	r.h = &Wait{
		Files: &fakeFileWatch{},
		Reads: Reads{
			StatusHost: host,
			Now:        func() time.Time { return r.clock },
			State: stepReader(func(phase string, flags []string) (map[string]json.RawMessage, error) {
				r.asked = append(r.asked, phase+" "+strings.Join(flags, " "))
				return steps[phase], nil
			}),
		},
		Sleep: func(_ context.Context, d time.Duration) bool { r.clock = r.clock.Add(d); return true },
		Clock: func() time.Time { return r.clock },
	}
	return r
}

// run is one wait call of the box's own account.
func (r *waitRig) run(t *testing.T, args string) (service.Reply, map[string]any, string) {
	t.Helper()
	c := &service.Request{
		Caller: service.Caller{Principal: principal.Principal{}},
		Args:   decoded(t, "wait", args),
		Output: wire.OutputJSON,
	}
	if r.under != nil {
		c.Device, c.UpUnderWay = "d2", r.under
	}
	var out, errOut statusOut
	c.Stdout, c.Stderr = &out, &errOut
	o, _ := r.h.Handle(t.Context(), through(&r.h.Reads, false, c))
	var obj map[string]any
	_ = json.Unmarshal([]byte(out.String()), &obj)
	return o, obj, out.String()
}

func TestWaitRefusesWhatItCannotMean(t *testing.T) {
	t.Parallel()
	r := newWaitRig(t, nil, os.ErrNotExist, nil)
	for args, want := range map[string]string{
		`{"cond":["redy"]}`:               "no condition 'redy'",
		`{"cond":["ready"],"timeout":-1}`: "--timeout must be a finite number of seconds, 0 or greater",
		`{"cond":["ready"],"hold":5}`:     "--hold S (seconds, 0 or more) goes with --for quiet",
		`{"cond":["quiet"],"hold":-1}`:    "--hold S (seconds, 0 or more) goes with --for quiet",
	} {
		o, obj, text := r.run(t, args)
		if o.Code != 2 || o.Err == nil || obj["error"] != "usage" || !strings.Contains(text, want) || obj["cmd"] != "wait" || obj["next"] == nil {
			t.Errorf("%s: %+v %q", args, o, text)
		}
	}
}

func TestWaitForReadyAnswersWhatItSaw(t *testing.T) {
	t.Parallel()
	r := newWaitRig(t, map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "solo", "state": "ready", "supervisor_pid": 7,
		"t_up": 900.0, "first_ui": true, "boot_id": "b"}, nil, nil)
	o, obj, text := r.run(t, `{"cond":["ready"]}`)
	seen, _ := obj["seen"].(map[string]any)
	if o.Err != nil || obj["ok"] != true || obj["for"] != "ready" || obj["cmd"] != "wait" || seen["state"] != "ready" || seen["first_ui"] != true || seen["up_for_s"] != 100.0 {
		t.Fatalf("%+v %q", o, text)
	}
}

// says is whether an answer of a call without a device holds the step, in its three fields.
func says(obj map[string]any, step nextstep.Step) bool {
	return reflect.DeepEqual(saidNext(obj), step.Said(""))
}

func TestWaitForAFileNamesItAsOneWord(t *testing.T) {
	t.Parallel()
	r := newWaitRig(t, nil, os.ErrNotExist, nil)
	if o, obj, text := r.run(t, `{"cond":["file","/a folder/x"],"timeout":1}`); o.Code != 5 || obj["next"] != "ls -la '/a folder/x'" || obj["hint"] != "is it there, and who writes it?" {
		t.Fatalf("%+v %q", o, text)
	}
}

func TestWaitForReadyTimesOutWithTheLastThingSeenAndWhatToRunNext(t *testing.T) {
	t.Parallel()
	r := newWaitRig(t, map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "solo", "state": "launching", "supervisor_pid": 7,
		"t_up": 900.0, "boot_id": "b"}, nil, nil)
	o, obj, text := r.run(t, `{"cond":["ready"],"timeout":2}`)
	if o.Code != 5 || obj["error"] != "timeout" || obj["timeout_s"] != 2.0 || obj["for"] != "ready" || !says(obj, waitLate("ready", "")) ||
		obj["message"] != "ready did not happen within 2 s (wall time); last seen: state=launching, first_ui=False, up_for_s=102.0" {
		t.Fatalf("%+v %q", o, text)
	}
}

// The kit's own check can refuse an iOS before anything is drawn: said as `up` says it (frostline_errors.loader_says), with the way out of the
// record. A loader's refusal ends the app, and is told as an app that ended.
func TestWaitSaysThatTheKitRefusedTheStart(t *testing.T) {
	t.Parallel()
	for why, more := range map[string]map[string]any{"kit": {}, "app-exited": {"app_exited_before_ui": 950.5}} {
		record := map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "solo", "state": "ready", "supervisor_pid": 7, "t_up": 900.0, "boot_id": "b",
			"ui": false, "reason_ui": "no first UI: a wrong entry", "loader_line": "a wrong entry", "loader_next": "give the same command without --runtime"}
		maps.Copy(record, more)
		o, obj, text := newWaitRig(t, record, nil, nil).run(t, `{"cond":["ready"]}`)
		if o.Code != 8 || obj["error"] != "launch-failed" || obj["why"] != why || obj["message"] != "no first UI: a wrong entry" ||
			(obj["next"] == nil && obj["hint"] == "give the same command without --runtime") != (why == "kit") {
			t.Errorf("%s: %+v %q", why, o, text)
		}
	}
}

// Frostline's own check of its files ended the start, and `up` says so (frostline_errors.own_check_ended). After `up --no-wait` this wait is
// who says it, and does not call it an end of the app. It may not have started the phone, so its step does not end it.
func TestWaitSaysThatFrostlinesOwnCheckEndedTheStart(t *testing.T) {
	t.Parallel()
	said := "app exited before first UI: Frostline ended it: its own check of the files a phone starts from failed: a file differs"
	for _, cond := range []string{"ready", "first-ui"} {
		for _, exit := range []any{nil, map[string]any{"pid": 41, "verified": true}} { // the supervisor may have seen the process go
			record := map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "solo", "state": "ready", "supervisor_pid": 7, "t_up": 900.0, "boot_id": "b",
				"ui": false, "app_exited_before_ui": 950.5, "own_check": "a file differs", "reason_ui": said, "app_exit": exit,
				"last_picture": "/state/runs/s1/last-picture.png"}
			o, obj, text := newWaitRig(t, record, nil, nil).run(t, `{"cond":["`+cond+`"],"timeout":60}`)
			if o.Code != 8 || obj["error"] != "launch-failed" || obj["why"] != "own-check" || obj["own_check"] != "a file differs" ||
				obj["message"] != said || obj["next"] != "frostline doctor" || obj["app_exit"] != nil ||
				obj["last_picture"] != "/state/runs/s1/last-picture.png" {
				t.Errorf("%s: %+v %q", cond, o, text)
			}
		}
	}
}

// After `up --no-wait` this wait is who says that the app ended at its start: the kept session is no app that is ready.
func TestWaitForReadySaysThatTheAppEndedAtItsStart(t *testing.T) {
	t.Parallel()
	record := func() map[string]any {
		return map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "solo", "state": "ready", "supervisor_pid": 7, "t_up": 900.0,
			"boot_id": "b", "ui": false, "app_exited_before_ui": 950.5, "reason_ui": "the app (pid 41) exited right after its first picture (SIGTRAP)",
			"app_exit": map[string]any{"pid": 41, "exit_signal": "SIGTRAP"}, "last_picture": "/state/runs/s1/last-picture.png"}
	}
	for _, cond := range []string{"ready", "first-ui"} {
		o, obj, text := newWaitRig(t, record(), nil, nil).run(t, `{"cond":["`+cond+`"],"timeout":60}`)
		exit, _ := obj["app_exit"].(map[string]any)
		if o.Code != 8 || obj["error"] != "launch-failed" || obj["why"] != "app-exited" || exit["exit_signal"] != "SIGTRAP" || obj["for"] != cond ||
			obj["message"] != "the app (pid 41) exited right after its first picture (SIGTRAP)" || obj["next"] != "frostline autopsy" ||
			obj["last_picture"] != "/state/runs/s1/last-picture.png" {
			t.Errorf("%s: %+v %q", cond, o, text)
		}
	}
	nothing := record()
	delete(nothing, "app_exited_before_ui")
	delete(nothing, "app_exit")
	nothing["reason_ui"] = "no first UI within 300 s"
	if o, obj, text := newWaitRig(t, nothing, nil, nil).run(t, `{"cond":["ready"]}`); o.Code != 8 || obj["why"] != "no-ui" ||
		obj["message"] != "no first UI within 300 s; the app still runs" || !strings.HasPrefix(obj["next"].(string), "frostline look") { //nolint:forcetypeassert // a test reads the JSON it asked for
		t.Errorf("%+v %q", o, text)
	}
	for how, said := range map[string]map[string]any{"SIGSEGV": {"pid": 41, "exit_signal": "SIGSEGV"}, "exit status 0": {"pid": 41, "exit_status": 0}} {
		nothing["app_exit"] = said // it ended after the time it had for its first picture
		if o, obj, text := newWaitRig(t, nothing, nil, nil).run(t, `{"cond":["ready"]}`); o.Code != 8 || obj["why"] != "app-exited" ||
			obj["message"] != "no first UI within 300 s; the app has ended since ("+how+")" || obj["next"] != "frostline autopsy" {
			t.Errorf("%s: %+v %q", how, o, text)
		}
	}
	during := record() // a relaunch is under way after the failed start: it is waited for
	during["state"] = "relaunching"
	if o, obj, text := newWaitRig(t, during, nil, nil).run(t, `{"cond":["ready"],"timeout":2}`); o.Code != 5 || obj["error"] != "timeout" {
		t.Errorf("during a relaunch: %+v %q", o, text)
	}
	during["relaunch_abandoned"] = map[string]any{"t0": 951.0, "at": 960.0} // its command is gone: nothing will make the device ready
	if o, obj, text := newWaitRig(t, during, nil, nil).run(t, `{"cond":["ready"],"timeout":2}`); o.Code != 3 || obj["error"] != "no-session" ||
		obj["why"] != "relaunch-abandoned" || obj["next"] != "frostline relaunch" {
		t.Errorf("after a relaunch that nobody finishes: %+v %q", o, text)
	}
	again := record()
	again["relaunches"] = []any{map[string]any{"from_pid": 41, "pid": 42}}
	if o, obj, text := newWaitRig(t, again, nil, nil).run(t, `{"cond":["ready"]}`); o.Err != nil || obj["ok"] != true {
		t.Errorf("after a relaunch: %+v %q", o, text)
	}
}

// An app that shows its picture and was refused its touches is no app that is up, also for a wait for the first picture.
func TestWaitSaysThatTheAppHearsNoTouch(t *testing.T) {
	t.Parallel()
	for _, cond := range []string{"ready", "first-ui"} {
		record := map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "solo", "state": "ready", "supervisor_pid": 7, "t_up": 900.0, "boot_id": "b",
			"ui": false, "first_ui": 950.5, "touch_refused": true, "reason_ui": "the app (pid 41) shows its picture and hears no touch"}
		o, obj, text := newWaitRig(t, record, nil, nil).run(t, `{"cond":["`+cond+`"],"timeout":60}`)
		if o.Code != 8 || obj["error"] != "launch-failed" || obj["why"] != "no-touch" || obj["next"] != "frostline relaunch" ||
			obj["message"] != "the app (pid 41) shows its picture and hears no touch" {
			t.Errorf("%s: %+v %q", cond, o, text)
		}
		record["app_exit"] = map[string]any{"pid": 41, "exit_signal": "SIGSEGV"} // it ended after that: that is the news
		if o, obj, text := newWaitRig(t, record, nil, nil).run(t, `{"cond":["`+cond+`"],"timeout":60}`); o.Code != 8 || obj["why"] != "app-exited" {
			t.Errorf("%s, ended: %+v %q", cond, o, text)
		}
	}
}

// The record holds the time of the first picture, not a yes: the wait for it ends there, and a wait for more says that it was seen.
func TestTheFirstPictureIsATimeInTheRecord(t *testing.T) {
	t.Parallel()
	record := map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "solo", "state": "first-ui", "first_ui": 950.5, "supervisor_pid": 7,
		"t_up": 900.0, "boot_id": "b"}
	if o, obj, text := newWaitRig(t, record, nil, nil).run(t, `{"cond":["first-ui"],"timeout":2}`); o.Err != nil || obj["ok"] != true {
		t.Errorf("%+v %q", o, text)
	}
	if o, _, text := newWaitRig(t, record, nil, nil).run(t, `{"cond":["ready"],"timeout":2}`); o.Code != 5 || !strings.Contains(text, "first_ui=True") {
		t.Errorf("%+v %q", o, text)
	}
}

// A device that was put away after its app had ended: the wait said "ended because its --minutes (240) ran out", which they had not.
func TestWaitForReadySaysThatTheAppHadEnded(t *testing.T) {
	t.Parallel()
	r := newWaitRig(t, map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "d2", "state": "ended", "reason": "app exited", "supervisor_pid": 7,
		"t_up": 900.0, "ended": 1798182415.4, "app_seconds": 14400, "boot_id": "b", "app": map[string]any{"display": "Hello"},
		"app_exit": map[string]any{"pid": 9, "observed_at": "2026-12-25T07:05:48Z", "exit_signal": "SIGTRAP"}}, nil, nil)
	o, obj, text := r.run(t, `{"cond":["ready"],"timeout":60}`)
	want := "no app is running: Hello ended at 07:05:48 UTC (SIGTRAP); nobody started it again, and its device was put away 67 s later"
	if o.Code != 3 || obj["error"] != "no-session" || obj["why"] != "app-ended" || obj["message"] != want {
		t.Fatalf("%+v %q", o, text)
	}
}

// The pool's next phone under the name of a device that was taken down is nobody's start: the wait gave it its whole time.
func TestWaitForReadyDoesNotWaitForASpareNobodyTook(t *testing.T) {
	t.Parallel()
	for _, cond := range []string{"ready", "first-ui"} {
		for _, state := range []string{"launching", "standby"} {
			r := newWaitRig(t, map[string]any{"id": "s2", "run": "/state/runs/s2", "device": "d2", "state": state, "supervisor_pid": 7, "t_up": 900.0, "boot_id": "b",
				"first_ui": 901.0, "standby": map[string]any{"pool": true}}, nil, nil)
			o, obj, text := r.run(t, `{"cond":["`+cond+`"],"timeout":60}`)
			waited, _ := obj["waited_s"].(float64)
			if o.Code != 3 || obj["error"] != "no-session" || obj["why"] != "standby" || waited < waitGraceS || waited > waitGraceS+1 {
				t.Errorf("%s, %s: %+v %q", cond, state, o, text)
			}
		}
	}
}

// `up BIGAPP &` and then the wait: the app is staged for longer than the grace, and until then the device has its last session, a spare or
// nothing. The wait goes on for as long as that `up` is under way, and the grace begins when it is not.
func TestWaitGoesOnWhileAnUpIsUnderWay(t *testing.T) {
	t.Parallel()
	const staged = 40.0
	ready := map[string]any{"id": "s2", "run": "/state/runs/s2", "device": "d2", "state": "ready", "supervisor_pid": 7, "t_up": 1030.0, "boot_id": "b", "first_ui": 1035.0}
	for name, before := range map[string]map[string]any{
		"nothing yet":      nil,
		"the last session": {"id": "s1", "run": "/state/runs/s1", "device": "d2", "state": "ended", "reason": "down", "supervisor_pid": 7, "boot_id": "b"},
		"a spare":          {"id": "s1", "run": "/state/runs/s1", "device": "d2", "state": "standby", "supervisor_pid": 7, "boot_id": "b", "standby": map[string]any{"pool": true}},
	} {
		for _, comes := range []bool{true, false} { // the app comes up, or the `up` ends without one
			r := newWaitRig(t, nil, nil, nil)
			began := r.clock
			after := func() float64 { return r.clock.Sub(began).Seconds() }
			host, _ := r.h.StatusHost.(fakeHost) //nolint:errcheck // the rig's own
			host.session = func(context.Context, string) (ports.StatusSession, error) {
				switch {
				case comes && after() >= staged:
					return statusSession(t, ready), nil
				case before == nil:
					return ports.StatusSession{}, os.ErrNotExist
				}
				return statusSession(t, before), nil
			}
			r.h.StatusHost = host
			r.under = func(device wire.DeviceID) bool { return device == "d2" && after() < staged }
			o, obj, text := r.run(t, `{"cond":["ready"],"timeout":60}`)
			waited, _ := obj["waited_s"].(float64)
			if comes && (o.Err != nil || obj["ok"] != true || waited < staged || waited > staged+1) {
				t.Errorf("%s, then its app: %+v %q", name, o, text)
			}
			if !comes && (o.Code != 3 || obj["error"] != "no-session" || waited < staged+waitGraceS-1 || waited > staged+waitGraceS+1) {
				t.Errorf("%s, and no app: %+v %q", name, o, text)
			}
		}
	}
}

// A wait beside an `up` gives it the grace to publish its session; past it, nothing running is a refusal that says why.
func TestWaitForReadySaysWhyNothingIsRunningAfterTheGrace(t *testing.T) {
	t.Parallel()
	r := newWaitRig(t, nil, os.ErrNotExist, nil)
	o, obj, text := r.run(t, `{"cond":["first-ui"],"timeout":60}`)
	if o.Code != 3 || obj["error"] != "no-session" || obj["why"] != "never-started" || obj["for"] != "first-ui" ||
		obj["message"] != "no app is running: nothing has been started on this box" || obj["waited_s"].(float64) < waitGraceS { //nolint:forcetypeassert // a test reads the JSON it asked for
		t.Fatalf("%+v %q", o, text)
	}
	failed := newWaitRig(t, map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "solo", "state": "failed", "reason": "boom", "supervisor_pid": 7,
		"t_up": 900.0, "boot_id": "b", "app": map[string]any{"app_name": "Demo.app"}}, nil, nil)
	o, obj, text = failed.run(t, `{"cond":["ready"],"timeout":60}`)
	if o.Code != 3 || obj["why"] != "launch-failed" || !strings.Contains(obj["message"].(string), "the launch of Demo failed: boom") || //nolint:forcetypeassert // a test reads the JSON it asked for
		!strings.HasPrefix(obj["next"].(string), "frostline autopsy") { //nolint:forcetypeassert // a test reads the JSON it asked for
		t.Fatalf("%+v %q", o, text)
	}
}

func TestWaitForDeviceGoneChecksTheAppProcessOfALiveSession(t *testing.T) {
	t.Parallel()
	ended := newWaitRig(t, map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "solo", "state": "ended", "supervisor_pid": 7,
		"t_up": 900.0, "boot_id": "b"}, nil, nil)
	if o, obj, text := ended.run(t, `{"cond":["device-gone"]}`); o.Err != nil || obj["ok"] != true || len(ended.asked) != 0 {
		t.Fatalf("%+v %q %v", o, text, ended.asked)
	}
	live := newWaitRig(t, map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "solo", "state": "ready", "supervisor_pid": 7,
		"t_up": 900.0, "boot_id": "b", "frames": "/state/p/frames"}, nil,
		map[string]map[string]json.RawMessage{"app-pid": {"app_pid": json.RawMessage(`4242`)}})
	o, obj, text := live.run(t, `{"cond":["device-gone"],"timeout":1}`)
	seen, _ := obj["seen"].(map[string]any)
	if o.Code != 5 || seen["app_pid"] != 4242.0 || seen["supervisor_alive"] != true || len(live.asked) == 0 {
		t.Fatalf("%+v %q", o, text)
	}
}

func TestWaitForCacheReadyKnowsWhenItWillNeverBe(t *testing.T) {
	t.Parallel()
	steps := map[string]map[string]json.RawMessage{"background": {
		"background":   json.RawMessage(`{"job":null,"running":false,"queued":false}`),
		"shared_cache": json.RawMessage(`{"background":"failed","note":"cache: failed (no disk)","next":"frostline setup --x"}`),
		"ready":        json.RawMessage(`false`), "devices_up": json.RawMessage(`0`)}}
	r := newWaitRig(t, nil, os.ErrNotExist, steps)
	o, obj, text := r.run(t, `{"cond":["cache"],"timeout":60}`)
	if o.Code != 1 || obj["error"] != "internal" || obj["original_error"] != "error" || obj["why"] != "cache-failed" ||
		obj["message"] != "cache: failed (no disk)" || obj["next"] != "frostline setup --x" || obj["for"] != "cache-ready" {
		t.Fatalf("%+v %q", o, text)
	}
	setBackground(steps, "ready", json.RawMessage(`true`))
	setBackground(steps, "shared_cache", json.RawMessage(`{"background":"done","admitted_key":"k1"}`))
	r = newWaitRig(t, nil, os.ErrNotExist, steps)
	o, obj, text = r.run(t, `{"cond":["cache-ready"]}`)
	seen, _ := obj["seen"].(map[string]any)
	if o.Err != nil || obj["ok"] != true || seen["admitted_key"] != "k1" || seen["background_running"] != false {
		t.Fatalf("%+v %q", o, text)
	}
	setBackground(steps, "ready", json.RawMessage(`null`))
	r = newWaitRig(t, nil, os.ErrNotExist, steps)
	if _, obj, _ = r.run(t, `{"cond":["cache-ready"]}`); obj["why"] != "lab-route" {
		t.Fatalf("%v", obj)
	}
}

func TestWaitQuietHoldsUntilTheBoxStaysQuiet(t *testing.T) {
	t.Parallel()
	steps := map[string]map[string]json.RawMessage{"background": {
		"background": json.RawMessage(`{"job":null,"running":false,"queued":false}`), "shared_cache": json.RawMessage(`{}`),
		"ready": json.RawMessage(`true`), "devices_up": json.RawMessage(`0`), "standbys": json.RawMessage(`1`)}}
	r := newWaitRig(t, nil, os.ErrNotExist, steps)
	o, obj, text := r.run(t, `{"cond":["quiet"],"hold":3,"timeout":60}`)
	seen, _ := obj["seen"].(map[string]any)
	// an unclaimed standby is not a device up (#3015): the box is quiet, and the wait names the standby it left out
	if o.Err != nil || obj["ok"] != true || seen["quiet"] != true || seen["held_s"].(float64) < 3 || seen["hold_s"] != 3.0 || seen["standbys"] != 1.0 { //nolint:forcetypeassert // a test reads the JSON it asked for
		t.Fatalf("%+v %q", o, text)
	}
	setBackground(steps, "devices_up", json.RawMessage(`2`))
	r = newWaitRig(t, nil, os.ErrNotExist, steps)
	o, obj, text = r.run(t, `{"cond":["quiet"],"timeout":2}`)
	seen, _ = obj["seen"].(map[string]any)
	if o.Code != 5 || seen["busy"] != "2 device(s) up" || seen["quiet"] != false {
		t.Fatalf("%+v %q", o, text)
	}
}

func TestWaitStopsAtOnceOnAJobThatWillNotFinish(t *testing.T) {
	t.Parallel()
	steps := map[string]map[string]json.RawMessage{"background": {
		"background":   json.RawMessage(`{"job":"shared-cache build","running":true,"queued":false,"holder_pid":77,"holder_alive":false}`),
		"shared_cache": json.RawMessage(`{}`), "ready": json.RawMessage(`false`), "devices_up": json.RawMessage(`0`)}}
	r := newWaitRig(t, nil, os.ErrNotExist, steps)
	o, obj, text := r.run(t, `{"cond":["background-idle"],"timeout":600}`)
	if o.Code != 1 || obj["error"] != "internal" || obj["original_error"] != "stalled" || obj["why"] != "stalled" ||
		!strings.HasPrefix(obj["message"].(string), "the shared-cache build lock is held, but the process that took it (pid 77) is gone: waiting longer") { //nolint:forcetypeassert // a test reads the JSON it asked for
		t.Fatalf("%+v %q", o, text)
	}
}

// A build that waits for its turn on the box (a team box runs one at a time) uses no CPU: that is not a stall, and a holder that is gone still is.
func TestWaitDoesNotCallABuildInTheQueueStalled(t *testing.T) {
	t.Parallel()
	bg := func(waiting string, alive bool) map[string]any {
		out := map[string]any{"job": "shared-cache build", "running": true, "holder_pid": json.Number("77"), "holder_alive": alive,
			"holder_cpu_s": json.Number("1"), "overdue_s": json.Number("99999"), "typical_s": json.Number("10")}
		if waiting != "" {
			out["waiting"] = waiting
		}
		return out
	}
	now := time.Unix(1000, 0)
	for _, c := range []struct {
		waiting string
		alive   bool
		stalled bool
	}{{"alice's build runs first", true, false}, {"", true, true}, {"alice's build runs first", false, true}} {
		var p progress
		p.stalled(bg(c.waiting, c.alive), now)
		if got := p.stalled(bg(c.waiting, c.alive), now.Add(24*time.Hour)) != ""; got != c.stalled {
			t.Fatalf("waiting %q alive %v: stalled %v, want %v", c.waiting, c.alive, got, c.stalled)
		}
	}
}

// A run is the device runtime's to look at, as the caller; what it refuses is the wait's refusal.
func TestWaitForARunAsksTheRuntime(t *testing.T) {
	t.Parallel()
	ok := map[string]map[string]json.RawMessage{"run-done": {"done": json.RawMessage(`true`), "seen": json.RawMessage(`{"run":"agent-1","state":"ended","cause":"down"}`)}}
	r := newWaitRig(t, nil, os.ErrNotExist, ok)
	o, obj, text := r.run(t, `{"cond":["run-done","agent-1"]}`)
	seen, _ := obj["seen"].(map[string]any)
	if o.Err != nil || obj["arg"] != "agent-1" || seen["state"] != "ended" {
		t.Fatalf("%+v %q", o, text)
	}
	if len(r.asked) != 1 || r.asked[0] != "run-done --arg=agent-1" {
		t.Fatalf("asked %v", r.asked)
	}
	gone := map[string]map[string]json.RawMessage{"run-done": {"stop": json.RawMessage(`{"message":"run agent-1 has no session record, so its end cannot be seen","why":"no-session-record"}`), "run": json.RawMessage(`"agent-1"`)}}
	r = newWaitRig(t, nil, os.ErrNotExist, gone)
	if _, obj, _ = r.run(t, `{"cond":["run-done","agent-1"]}`); obj["next"] != "frostline run show agent-1" {
		t.Fatalf("%v", obj)
	}
}

func TestWaitLinesAreTheGenericOnesAndTheCacheOnesWords(t *testing.T) {
	t.Parallel()
	m := status.UnicodeMarks
	if got := waitLines(m, map[string]any{"for": "ready", "waited_s": 3.2, "seen": map[string]any{"state": "ready"}}); len(got) != 1 || got[0] != "✓ wait · for ready, waited_s 3.2" {
		t.Errorf("%q", got)
	}
	if got := waitLines(m, map[string]any{"for": "file", "waited_s": 0.0, "arg": "/x"}); got[0] != "✓ wait · for file, waited_s 0.0, arg /x" {
		t.Errorf("%q", got)
	}
	got := waitLines(m, map[string]any{"for": "cache-ready", "waited_s": 61.5, "seen": map[string]any{"background_running": true, "background": "shared-cache build"}})
	if len(got) != 2 || got[0] != "✓ Shared cache is admitted after 61.5 s" || got[1] != "  Background  shared-cache build" {
		t.Errorf("%q", got)
	}
}

// setBackground sets one key of the background step's answer.
func setBackground(steps map[string]map[string]json.RawMessage, key string, value json.RawMessage) {
	if steps["background"] == nil {
		steps["background"] = map[string]json.RawMessage{}
	}
	steps["background"][key] = value
}

func TestWaitForCacheReadyNamesAnUncachedXCUITestView(t *testing.T) {
	t.Parallel()
	steps := map[string]map[string]json.RawMessage{"background": {
		"background": json.RawMessage(`{"job":null,"running":false,"queued":false}`),
		"shared_cache": json.RawMessage(`{"background":"done","admitted_key":"a","uncached_views":{"xct":{"reason":"x"}},` +
			`"note":"XCUITest and hosted-test launches run without the shared cache (x)","next":"frostline test xctest PRODUCTS"}`),
		"ready": json.RawMessage(`false`), "devices_up": json.RawMessage(`0`)}}
	r := newWaitRig(t, nil, os.ErrNotExist, steps)
	o, obj, text := r.run(t, `{"cond":["cache-ready"],"timeout":60}`)
	if o.Code != 1 || obj["why"] != "view-uncached" || obj["message"] != "XCUITest and hosted-test launches run without the shared cache (x)" ||
		obj["next"] != "frostline test xctest PRODUCTS" { //nolint:forcetypeassert // a test reads the JSON it asked for
		t.Fatalf("%+v %q", o, text)
	}
}

func TestWaitForCacheReadyRefusesAFailedBuildOverAnAdmittedKey(t *testing.T) {
	t.Parallel()
	// 12-07 golden 4.38.33 and lab 8: the build published its generation (the key is admitted) and then failed; the wait answered ok.
	steps := map[string]map[string]json.RawMessage{"background": {
		"background": json.RawMessage(`{"job":null,"running":false,"queued":false}`),
		"shared_cache": json.RawMessage(`{"background":"failed","admitted_key":"k1","reason":"the warm-up did not reach ready",` +
			`"next":"frostline setup   (retry)"}`),
		"ready": json.RawMessage(`true`), "devices_up": json.RawMessage(`0`)}}
	r := newWaitRig(t, nil, os.ErrNotExist, steps)
	o, obj, text := r.run(t, `{"cond":["cache-ready"],"timeout":60}`)
	msg, _ := obj["message"].(string)
	if o.Code != 1 || obj["why"] != "cache-failed" || obj["next"] != "frostline setup" || obj["hint"] != "retry" ||
		!strings.Contains(msg, "the warm-up did not reach ready") || !strings.Contains(msg, "failed") {
		t.Fatalf("%+v %q", o, text)
	}
	// 12-25, two machines: a failed build that says nothing about the cache of now (it never had its turn at it, or launches took the cache
	// since) is "superseded", and the cache that is there is ready
	setBackground(steps, "shared_cache", json.RawMessage(`{"background":"superseded","admitted_key":"k1"}`))
	r = newWaitRig(t, nil, os.ErrNotExist, steps)
	if o, obj, text = r.run(t, `{"cond":["cache-ready"],"timeout":60}`); o.Err != nil || obj["ok"] != true {
		t.Fatalf("%+v %q", o, text)
	}
	// no next from the runtime: the retry is named
	setBackground(steps, "shared_cache", json.RawMessage(`{"background":"failed","admitted_key":"k1"}`))
	r = newWaitRig(t, nil, os.ErrNotExist, steps)
	if o, obj, text = r.run(t, `{"cond":["cache-ready"],"timeout":60}`); o.Code != 1 || obj["why"] != "cache-failed" || !says(obj, cacheRetry()) {
		t.Fatalf("%+v %q", o, text)
	}
	// a retry is running: the wait waits for it
	setBackground(steps, "background", json.RawMessage(`{"job":"shared-cache build","running":true,"build_running":true,"queued":false}`))
	r = newWaitRig(t, nil, os.ErrNotExist, steps)
	if o, obj, text = r.run(t, `{"cond":["cache-ready"],"timeout":3}`); o.Code != 5 || obj["why"] == "cache-failed" {
		t.Fatalf("%+v %q", o, text)
	}
}

// The cache is there as soon as the build's own phone has published it; until that phone is down it takes the CPU of the start that the wait
// is for. Ready is said when the build has ended, whatever its worker does after that, and never later than buildPhoneS.
func TestWaitForCacheReadyWaitsForTheBuildsOwnPhone(t *testing.T) {
	t.Parallel()
	building := json.RawMessage(`{"job":"shared-cache build","running":true,"build_running":true,"queued":false}`)
	steps := map[string]map[string]json.RawMessage{"background": {
		"background": building, "shared_cache": json.RawMessage(`{"background":"building","admitted_key":"k1"}`),
		"ready": json.RawMessage(`true`), "devices_up": json.RawMessage(`0`)}}
	r := newWaitRig(t, nil, os.ErrNotExist, steps)
	start, sleep := r.clock, r.h.Sleep
	r.h.Sleep = func(ctx context.Context, d time.Duration) bool {
		if r.clock.Sub(start) >= 7*time.Second { // the phone is down and the build's record done: its load-order pass goes on under the lock
			setBackground(steps, "background", json.RawMessage(`{"job":"order pass","running":true,"build_running":false,"queued":false}`))
			setBackground(steps, "shared_cache", json.RawMessage(`{"background":"done","admitted_key":"k1"}`))
		}
		return sleep(ctx, d)
	}
	o, obj, text := r.run(t, `{"cond":["cache-ready"],"timeout":600}`)
	if waited, _ := obj["waited_s"].(float64); o.Err != nil || obj["ok"] != true || waited < 7 || waited > 12 {
		t.Fatalf("ready beside the build's own phone, or long after it: %+v %q", o, text)
	}
	setBackground(steps, "background", building) // a build that stands still there: launches can take the cache
	r = newWaitRig(t, nil, os.ErrNotExist, steps)
	o, obj, text = r.run(t, `{"cond":["cache-ready"],"timeout":600}`)
	if waited, _ := obj["waited_s"].(float64); o.Err != nil || obj["ok"] != true || waited < buildPhoneS || waited > buildPhoneS+5 {
		t.Fatalf("a build that does not end: %+v %q", o, text)
	}
}

func TestWaitForCacheReadyWithNoBuildSaysSo(t *testing.T) {
	t.Parallel()
	steps := map[string]map[string]json.RawMessage{"background": {
		"background":   json.RawMessage(`{"job":null,"running":false,"queued":false}`),
		"shared_cache": json.RawMessage(`{"background":"none"}`),
		"ready":        json.RawMessage(`false`), "devices_up": json.RawMessage(`0`)}}
	r := newWaitRig(t, nil, os.ErrNotExist, steps)
	o, obj, text := r.run(t, `{"cond":["cache-ready"],"timeout":60}`)
	if o.Code != 1 || obj["why"] != "no-build" || obj["message"] != "no shared-cache build is running or queued" || !says(obj, cacheRetry()) { //nolint:forcetypeassert // a test reads the JSON it asked for
		t.Fatalf("%+v %q", o, text)
	}
}

// MEASURED 12-23: a cache was published that no launch could take, and the wait answered ready. It starts the build the launches
// asked for, once, and when that changes nothing it says why instead of "no build".
func TestWaitForCacheReadyDoesNotTakeARefusedCacheForOne(t *testing.T) {
	t.Parallel()
	steps := map[string]map[string]json.RawMessage{"background": {
		"background": json.RawMessage(`{"job":null,"running":false,"queued":false}`),
		"shared_cache": json.RawMessage(`{"background":"done","admitted_key":"k1","refused":{"device":"one","reason":"left the view"},` +
			`"note":"the last launch could not take it: left the view","next":"frostline wait --for cache-ready"}`),
		"ready": json.RawMessage(`false`), "devices_up": json.RawMessage(`1`)}}
	jobs := &buildJobs{exited: ended()}
	r := newWaitRig(t, nil, os.ErrNotExist, steps)
	r.h.Jobs = jobs
	o, obj, text := r.run(t, `{"cond":["cache-ready"],"timeout":60}`)
	if o.Code != 1 || obj["why"] != "cache-refused" || obj["message"] != "the last launch could not take it: left the view" ||
		!says(obj, cacheReport()) || len(jobs.jobs) != 1 {
		t.Fatalf("%+v %q jobs %v", o, text, jobs.jobs)
	}
	// two builds helped no launch: no third one, and the runtime's own next
	setBackground(steps, "shared_cache", json.RawMessage(`{"background":"done","admitted_key":"k1","refused":{"device":"one","given_up":true},`+
		`"note":"two builds did not help","next":"put both on one file system"}`))
	jobs = &buildJobs{exited: ended()}
	r = newWaitRig(t, nil, os.ErrNotExist, steps)
	r.h.Jobs = jobs
	o, obj, text = r.run(t, `{"cond":["cache-ready"],"timeout":60}`)
	if o.Code != 1 || obj["why"] != "cache-refused" || obj["message"] != "two builds did not help" ||
		obj["next"] != nil || obj["hint"] != "put both on one file system" || len(jobs.jobs) != 0 {
		t.Fatalf("%+v %q jobs %v", o, text, jobs.jobs)
	}
}

// buildJobs is a job launcher whose cache build does what the test says when it starts.
type buildJobs struct {
	onStart func()
	exited  chan struct{}
	jobs    []ports.Job
}

func (b *buildJobs) Start(_ context.Context, _ ports.RunAs, job ports.Job) (ports.Started, error) {
	b.jobs = append(b.jobs, job)
	if b.onStart != nil {
		b.onStart()
	}
	return ports.Started{PID: 7, Exited: b.exited}, nil
}

func ended() chan struct{} {
	c := make(chan struct{})
	close(c)
	return c
}

func noBuildSteps() map[string]map[string]json.RawMessage {
	return map[string]map[string]json.RawMessage{"background": {
		"background":   json.RawMessage(`{"job":null,"running":false,"queued":false}`),
		"shared_cache": json.RawMessage(`{"background":"none"}`),
		"ready":        json.RawMessage(`false`), "devices_up": json.RawMessage(`0`)}}
}

func TestWaitForCacheReadyStartsTheBuildNobodyStarted(t *testing.T) {
	t.Parallel()
	// aws-graviton3, .39: right after an install whose first launch did not run, `wait --for cache-ready` answered no-build; the
	// documented order (wait for the cache, then launch) only worked after an `up`. The wait starts the build once and waits for it.
	steps := noBuildSteps()
	jobs := &buildJobs{exited: ended()}
	jobs.onStart = func() { // the worker runs from its start, and in this test it is done at once
		setBackground(steps, "shared_cache", json.RawMessage(`{"background":"done","admitted_key":"k1"}`))
		setBackground(steps, "ready", json.RawMessage(`true`))
	}
	r := newWaitRig(t, nil, os.ErrNotExist, steps)
	r.h.Jobs = jobs
	if o, obj, text := r.run(t, `{"cond":["cache-ready"],"timeout":60}`); o.Code != 0 || obj["ok"] != true {
		t.Fatalf("%+v %q", o, text)
	}
	if len(jobs.jobs) != 1 || jobs.jobs[0] != ports.JobCacheBuild {
		t.Fatalf("jobs %v, want one %s", jobs.jobs, ports.JobCacheBuild)
	}
}

func TestWaitForCacheReadyStartsTheBuildOnceThenSaysNoBuild(t *testing.T) {
	t.Parallel()
	// the started job ended and nothing runs (the cache is off, the runtime is missing): the answer is no-build, not a second start
	jobs := &buildJobs{exited: ended()}
	r := newWaitRig(t, nil, os.ErrNotExist, noBuildSteps())
	r.h.Jobs = jobs
	o, obj, text := r.run(t, `{"cond":["cache-ready"],"timeout":60}`)
	if o.Code != 1 || obj["why"] != "no-build" || len(jobs.jobs) != 1 { //nolint:forcetypeassert // a test reads the JSON it asked for
		t.Fatalf("%+v %q jobs %v", o, text, jobs.jobs)
	}
	// a job still starting is waited for, and started only once
	jobs = &buildJobs{exited: make(chan struct{})}
	r = newWaitRig(t, nil, os.ErrNotExist, noBuildSteps())
	r.h.Jobs = jobs
	if o, obj, text = r.run(t, `{"cond":["cache-ready"],"timeout":3}`); o.Code != 5 || obj["why"] == "no-build" || len(jobs.jobs) != 1 {
		t.Fatalf("%+v %q jobs %v", o, text, jobs.jobs)
	}
}

func TestWaitForCacheReadyStartsNoBuildOverAFailedOneOrAnUncachedView(t *testing.T) {
	t.Parallel()
	// SEC-3140 fold 1: a failed build, or a launch view no build makes, is answered as it is; the wait starts nothing
	for _, tc := range []struct {
		cache, why string
	}{
		{`{"background":"failed","reason":"the warm-up did not reach ready"}`, "cache-failed"},
		{`{"background":"none","uncached_views":["x"],"note":"XCUITest and hosted-test launches run without the shared cache (x)"}`, "view-uncached"},
	} {
		steps := noBuildSteps()
		setBackground(steps, "shared_cache", json.RawMessage(tc.cache))
		jobs := &buildJobs{exited: ended()}
		r := newWaitRig(t, nil, os.ErrNotExist, steps)
		r.h.Jobs = jobs
		o, obj, text := r.run(t, `{"cond":["cache-ready"],"timeout":60}`)
		if o.Code != 1 || obj["why"] != tc.why || len(jobs.jobs) != 0 {
			t.Fatalf("%s: %+v %q jobs %v", tc.why, o, text, jobs.jobs)
		}
	}
}

// 12-16 .43 canary, lab 3: the session store answered nothing for ~14 s while the shared-cache build ended; the cache-ready wait's
// one failed read answered ok=False error=internal, and the build was done 20 s later. A failed read is looked at again.
func TestWaitForCacheReadyLooksAgainAfterAFailedRead(t *testing.T) {
	t.Parallel()
	ready := map[string]map[string]json.RawMessage{"background": {
		"background":   json.RawMessage(`{"job":null,"running":false,"queued":false}`),
		"shared_cache": json.RawMessage(`{"background":"done","admitted_key":"k1"}`),
		"ready":        json.RawMessage(`true`), "devices_up": json.RawMessage(`0`)}}
	storeDown := &ports.StopFailure{Class: "internal", Message: "SessionStoreError: the session store (frostline-core) did not answer: timed out"}
	rig := func(failFor int, err error) *waitRig {
		r := newWaitRig(t, nil, os.ErrNotExist, ready)
		reads := 0
		r.h.State = stepReader(func(phase string, flags []string) (map[string]json.RawMessage, error) {
			r.asked = append(r.asked, phase)
			if reads++; reads <= failFor {
				return nil, err
			}
			return ready[phase], nil
		})
		return r
	}
	r := rig(5, storeDown)
	o, obj, text := r.run(t, `{"cond":["cache-ready"],"timeout":600}`)
	if seen, _ := obj["seen"].(map[string]any); o.Err != nil || obj["ok"] != true || seen["admitted_key"] != "k1" || len(r.asked) != 6 {
		t.Fatalf("five failed reads, then admitted: %+v %q %v", o, text, r.asked)
	}
	// reads that never come back end the wait after the grace, with the step's own failure
	r = rig(1<<20, storeDown)
	o, obj, text = r.run(t, `{"cond":["cache-ready"],"timeout":600}`)
	if waited := r.clock.Sub(time.Unix(1000, 0)).Seconds(); o.Code != 22 || obj["error"] != "internal" || waited < readGraceS || waited > readGraceS+10 {
		t.Fatalf("a store that never answers: %+v %q after %v s", o, text, waited)
	}
	// the wait's own timeout comes first: the failed read is the last thing seen
	r = rig(1<<20, storeDown)
	o, obj, text = r.run(t, `{"cond":["background-idle"],"timeout":5}`)
	if seen, _ := obj["seen"].(map[string]any); o.Code != 5 || !strings.Contains(fmt.Sprint(seen["runtime_read"]), "did not answer") {
		t.Fatalf("a timeout inside the grace: %+v %q", o, text)
	}
	// a refusal of what was asked is final at once
	r = rig(1<<20, &ports.StopFailure{Class: "usage", Message: "no state request"})
	if o, obj, text = r.run(t, `{"cond":["cache-ready"],"timeout":600}`); obj["error"] != "usage" || len(r.asked) != 1 {
		t.Fatalf("a usage refusal: %+v %q %v", o, text, r.asked)
	}
	// 12-17 .45 canary: run-done on a run nobody has answers not-found at once, not after the grace
	r = rig(1<<20, &ports.StopFailure{Class: "not-found", Message: "no run agent-20261117T224057-961439950"})
	if o, obj, text = r.run(t, `{"cond":["run-done","agent-20261117T224057-961439950"],"timeout":600}`); obj["error"] != "not-found" || len(r.asked) != 1 {
		t.Fatalf("an unknown run: %+v %q %v", o, text, r.asked)
	}
}

// bg-idle (12-18, MEASURED lab 8 on 0.1.0): after an install the load-order pass records every recently launched app, about 43 s
// each; a 600 s background-idle wait timed out saying only "eta_s=None". The timeout names where the pass is and its eta.
func TestWaitOnALongPassNamesItsProgress(t *testing.T) {
	t.Parallel()
	steps := map[string]map[string]json.RawMessage{"background": {
		"background": json.RawMessage(`{"job":"load-order pass","running":true,"queued":false,"holder_pid":77,"holder_alive":true,` +
			`"holder_cpu_s":2.6,"eta_s":null,"progress":{"done":12,"total":40,"skipped":2,"app":"Wikipedia.app","began":500}}`),
		"shared_cache": json.RawMessage(`{"background":"done"}`), "ready": json.RawMessage(`true`), "devices_up": json.RawMessage(`0`)}}
	r := newWaitRig(t, nil, os.ErrNotExist, steps)
	o, obj, text := r.run(t, `{"cond":["background-idle"],"timeout":5}`)
	msg, _ := obj["message"].(string)
	// the rig's clock starts at 1000: 10 apps recorded (2 already current) in 500 s since the pass began, 28 to go
	seen, _ := obj["seen"].(map[string]any)
	if o.Code != 5 || !strings.Contains(msg, "progress=12 of 40 apps done (2 already current); now Wikipedia.app") ||
		seen["eta_note"] != "about 50 s an app so far; at most 28 to go" {
		t.Fatalf("%+v %q", o, text)
	}
	if eta, _ := seen["eta_s"].(float64); eta < 1400 || eta > 1400+3*5 { // the wait's own 5 s add a little to each app
		t.Fatalf("eta %v: %q", seen["eta_s"], text)
	}
	setBackground(steps, "background", json.RawMessage(`{"job":"load-order pass","running":true,"queued":false,"holder_pid":77,`+
		`"holder_alive":true,"eta_s":null,"progress":{"done":0,"total":40,"app":"Bluesky.app","began":990}}`))
	r = newWaitRig(t, nil, os.ErrNotExist, steps)
	_, obj, text = r.run(t, `{"cond":["background-idle"],"timeout":5}`)
	if seen, _ = obj["seen"].(map[string]any); seen["eta_s"] != nil || !strings.Contains(fmt.Sprint(seen["eta_note"]), "about a minute") {
		t.Fatalf("no app recorded yet: %q", text)
	}
}

// A recording that is due holds nothing and runs nothing: the wait answers at once, and says what may start, and when.
func TestWaitAnswersBesideARecordingThatIsDueAndNamesIt(t *testing.T) {
	t.Parallel()
	steps := map[string]map[string]json.RawMessage{"background": {
		"background": json.RawMessage(`{"job":null,"running":false,"queued":false,"due":{"at":1212.4,"in_s":212,"why":"stale order records (5)",` +
			`"apps":["HelloWorld.app","Notes.app","Maps.app","Mail.app","News.app"]}}`),
		"shared_cache": json.RawMessage(`{"background":"done"}`), "ready": json.RawMessage(`true`), "devices_up": json.RawMessage(`0`)}}
	r := newWaitRig(t, nil, os.ErrNotExist, steps)
	o, obj, text := r.run(t, `{"cond":["background-idle"],"timeout":600}`)
	seen, _ := obj["seen"].(map[string]any)
	want := "1970-01-01T00:20:12Z (in 212 s) unless a device is used before: HelloWorld.app, Notes.app, Maps.app, 2 more"
	if o.Err != nil || obj["ok"] != true || seen["recording_due"] != want || len(r.asked) != 1 {
		t.Fatalf("%+v %q %v", o, text, seen["recording_due"])
	}
	lines := strings.Join(waitLines(status.Marks{OK: "ok"}, obj), "\n")
	if !strings.Contains(lines, "A load-order recording is due "+want) {
		t.Fatalf("a person is told too: %q", lines)
	}
	for _, none := range []string{`{"running":false}`, `{"running":false,"due":{"at":"soon"}}`, `{"running":false,"due":7}`} {
		setBackground(steps, "background", json.RawMessage(none))
		r = newWaitRig(t, nil, os.ErrNotExist, steps)
		o, obj, text = r.run(t, `{"cond":["background-idle"],"timeout":600}`)
		if seen, _ = obj["seen"].(map[string]any); o.Err != nil || seen["recording_due"] != nil {
			t.Fatalf("%s names none: %+v %q", none, o, text)
		}
	}
}

// SEC-3453 F3/F4: a damaged progress record is no progress (the job stays busy, the reply still marshals), never idle.
func TestWaitReadsADamagedPlaceAsBusy(t *testing.T) {
	t.Parallel()
	for _, prog := range []string{`"twelve"`, `{"done":"x","total":40,"began":500}`, `{"done":5,"total":1e308,"began":500}`,
		`{"done":50,"total":40,"began":500}`, `{"done":5,"total":40,"began":1e12}`, `{"done":5,"total":40,"skipped":9,"began":500}`,
		`{"done":-1,"total":40,"began":500}`, `{"total":40,"began":500}`, `{"done":5,"total":40,"began":1e999}`, `{"done":5,"total":40}`,
		`{"done":0,"began":500}`} {
		steps := map[string]map[string]json.RawMessage{"background": {
			"background": json.RawMessage(`{"job":"load-order pass","running":true,"queued":false,"holder_pid":77,"holder_alive":true,` +
				`"progress":` + prog + `}`),
			"shared_cache": json.RawMessage(`{}`), "ready": json.RawMessage(`true`), "devices_up": json.RawMessage(`0`)}}
		r := newWaitRig(t, nil, os.ErrNotExist, steps)
		o, obj, text := r.run(t, `{"cond":["background-idle"],"timeout":5}`)
		if seen, _ := obj["seen"].(map[string]any); o.Code != 5 || seen == nil || seen["progress"] != nil {
			t.Fatalf("progress %s: %+v %q", prog, o, text)
		}
	}
}

// SEC-3453 F5: a pass that reports its place and stays on one app past stallPlaceS, not waiting for a quiet host, is stalled.
func TestWaitCallsAPassStuckOnOneAppStalled(t *testing.T) {
	t.Parallel()
	bg := func(extra string) json.RawMessage {
		return json.RawMessage(`{"job":"load-order pass","running":true,"queued":false,"holder_pid":77,"holder_alive":true,` +
			`"holder_cpu_s":3.0,"progress":{"done":4,"total":40,"app":"Loop.app","began":900}` + extra + `}`)
	}
	steps := map[string]map[string]json.RawMessage{"background": {"background": bg(""), "shared_cache": json.RawMessage(`{}`),
		"ready": json.RawMessage(`true`), "devices_up": json.RawMessage(`0`)}}
	r := newWaitRig(t, nil, os.ErrNotExist, steps)
	o, obj, text := r.run(t, `{"cond":["background-idle"],"timeout":2400}`)
	if o.Code != 1 || obj["why"] != "stalled" || !strings.Contains(fmt.Sprint(obj["message"]), "has been on Loop.app (4 of 40 apps) for 900 s") {
		t.Fatalf("%+v %q", o, text)
	}
	setBackground(steps, "background", bg(`,"waiting":"a quiet host: load 1.2 per CPU, over 0.75"`))
	r = newWaitRig(t, nil, os.ErrNotExist, steps)
	if o, obj, text = r.run(t, `{"cond":["background-idle"],"timeout":2400}`); o.Code != 5 || obj["why"] == "stalled" {
		t.Fatalf("a pass waiting for a quiet host is no stall: %+v %q", o, text)
	}
}

package lifecycleverbs

import (
	"context"
	"encoding/json"
	"os"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/service"
)

// waitRig is a wait on a fake clock: each sleep moves it, so a wait of minutes takes no time.
type waitRig struct {
	h     *Wait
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
		liveness: func(int, string) status.Liveness { return status.Liveness{BootID: "b", Matches: true} },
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
	var out, errOut statusOut
	c.Stdout, c.Stderr = &out, &errOut
	o, _ := r.h.Handle(t.Context(), through(&r.h.Reads, false, c))
	var obj map[string]any
	_ = json.Unmarshal([]byte(out.String()), &obj)
	return o, obj, out.String()
}

func TestParseWaitKeepsThePythonWords(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct {
		cond  string
		arg   string
		err   string
		words []string
	}{
		{words: []string{"ready"}, cond: "ready"},
		{words: []string{"up"}, cond: "ready"},
		{words: []string{"first-frame"}, cond: "first-ui"},
		{words: []string{"run-done", "agent-1"}, cond: "run-done", arg: "agent-1"},
		{words: []string{"job:agent-1"}, cond: "run-done", arg: "agent-1"},
		{words: []string{"file", "/tmp/x"}, cond: "file", arg: "/tmp/x"},
		{err: "wait --for needs a condition: first-ui, ready, device-gone, cache-ready, background-idle, quiet, run-done, file"},
		{words: []string{"redy"}, err: "no condition 'redy' (did you mean ready?); conditions: first-ui, ready, device-gone, cache-ready, background-idle, quiet, run-done, file"},
		{words: []string{"zzzzzz"}, err: "no condition 'zzzzzz'; conditions: first-ui, ready, device-gone, cache-ready, background-idle, quiet, run-done, file"},
		{words: []string{"run-done"}, err: "wait --for run-done needs NAME: frostline wait --for run-done NAME"},
		{words: []string{"file"}, err: "wait --for file needs PATH: frostline wait --for file PATH"},
		{words: []string{"ready", "x"}, err: "wait --for ready takes no argument (got 'x')"},
		{words: []string{"file", "a", "b"}, err: "wait --for takes one condition (got file a b)"},
	} {
		cond, arg, _, err := parseWait(tc.words)
		if cond != tc.cond || arg != tc.arg || err != tc.err {
			t.Errorf("%v: %q %q %q, want %q %q %q", tc.words, cond, arg, err, tc.cond, tc.arg, tc.err)
		}
	}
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

func TestWaitForReadyTimesOutWithTheLastThingSeenAndWhatToRunNext(t *testing.T) {
	t.Parallel()
	r := newWaitRig(t, map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "solo", "state": "launching", "supervisor_pid": 7,
		"t_up": 900.0, "boot_id": "b"}, nil, nil)
	o, obj, text := r.run(t, `{"cond":["ready"],"timeout":2}`)
	if o.Code != 5 || obj["error"] != "timeout" || obj["timeout_s"] != 2.0 || obj["for"] != "ready" || obj["next"] != waitNext["ready"] ||
		obj["message"] != "ready did not happen within 2 s (wall time); last seen: state=launching, first_ui=False, up_for_s=102.0" {
		t.Fatalf("%+v %q", o, text)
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
		"ready": json.RawMessage(`true`), "devices_up": json.RawMessage(`0`)}}
	r := newWaitRig(t, nil, os.ErrNotExist, steps)
	o, obj, text := r.run(t, `{"cond":["quiet"],"hold":3,"timeout":60}`)
	seen, _ := obj["seen"].(map[string]any)
	if o.Err != nil || obj["ok"] != true || seen["quiet"] != true || seen["held_s"].(float64) < 3 || seen["hold_s"] != 3.0 { //nolint:forcetypeassert // a test reads the JSON it asked for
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
	if o.Code != 1 || obj["why"] != "cache-failed" || obj["next"] != "frostline setup   (retry)" ||
		!strings.Contains(msg, "the warm-up did not reach ready") || !strings.Contains(msg, "failed") {
		t.Fatalf("%+v %q", o, text)
	}
	// no next from the runtime: the retry is named
	setBackground(steps, "shared_cache", json.RawMessage(`{"background":"failed","admitted_key":"k1"}`))
	r = newWaitRig(t, nil, os.ErrNotExist, steps)
	if o, obj, text = r.run(t, `{"cond":["cache-ready"],"timeout":60}`); o.Code != 1 || obj["why"] != "cache-failed" || obj["next"] != cacheRetry {
		t.Fatalf("%+v %q", o, text)
	}
	// a retry is running: the wait waits for it
	setBackground(steps, "background", json.RawMessage(`{"job":"shared-cache build","running":true,"build_running":true,"queued":false}`))
	r = newWaitRig(t, nil, os.ErrNotExist, steps)
	if o, obj, text = r.run(t, `{"cond":["cache-ready"],"timeout":3}`); o.Code != 5 || obj["why"] == "cache-failed" {
		t.Fatalf("%+v %q", o, text)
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
	if o.Code != 1 || obj["why"] != "no-build" || obj["message"] != "no shared-cache build is running or queued" || obj["next"] != cacheRetry { //nolint:forcetypeassert // a test reads the JSON it asked for
		t.Fatalf("%+v %q", o, text)
	}
}

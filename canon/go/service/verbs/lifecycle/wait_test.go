package lifecycleverbs

import (
	"context"
	"encoding/json"
	"fmt"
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

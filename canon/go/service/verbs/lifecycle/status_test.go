package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/limits"
	"frostline/domain/model"
	"frostline/domain/principal"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// fakeHost is ports.StatusHost over functions the case sets.
type fakeHost struct {
	session  func(ctx context.Context, device string) (ports.StatusSession, error)
	liveness func(pid int, ino uint64) status.Liveness
	limits   func(ctx context.Context, run string, appRun, frames model.GuestPath) (ports.RunLimitsResult, error)
}

func (f fakeHost) Session(ctx context.Context, device string) (ports.StatusSession, error) {
	return f.session(ctx, device)
}
func (f fakeHost) Liveness(pid int, ino uint64) status.Liveness {
	if f.liveness == nil {
		return status.Liveness{}
	}
	return f.liveness(pid, ino)
}
func (f fakeHost) Limits(ctx context.Context, run, _ string, appRun, frames model.GuestPath) (ports.RunLimitsResult, error) {
	if f.limits == nil {
		return ports.RunLimitsResult{}, errors.New("no limits")
	}
	return f.limits(ctx, run, appRun, frames)
}
func (f fakeHost) Kit() *string { return nil }

// fakeSteps answers the device runtime's state from a table.
type fakeSteps map[string]map[string]json.RawMessage

func (f fakeSteps) step(phase string, _ []string) (map[string]json.RawMessage, error) {
	if r, ok := f[phase]; ok {
		return r, nil
	}
	return map[string]json.RawMessage{}, nil
}

func (f fakeSteps) Status(ctx context.Context, as ports.RunAs) (ports.Report, error) {
	return stepReader(f.step).Status(ctx, as)
}

func (f fakeSteps) Stats(ctx context.Context, as ports.RunAs, seconds float64) (ports.Report, error) {
	return stepReader(f.step).Stats(ctx, as, seconds)
}

func (f fakeSteps) Background(ctx context.Context, as ports.RunAs) (ports.Background, error) {
	return stepReader(f.step).Background(ctx, as)
}

func (f fakeSteps) AppPID(ctx context.Context, as ports.RunAs) (int, error) {
	return stepReader(f.step).AppPID(ctx, as)
}

func (f fakeSteps) WayOut(ctx context.Context, as ports.RunAs, free, want uint64) (ports.WayOut, error) {
	return stepReader(f.step).WayOut(ctx, as, free, want)
}

func (f fakeSteps) Doctor(ctx context.Context, as ports.RunAs, q *ports.DoctorQuery) (ports.Report, error) {
	return stepReader(f.step).Doctor(ctx, as, q)
}

func (f fakeSteps) Threads(ctx context.Context, as ports.RunAs, seconds float64) (ports.Report, error) {
	return stepReader(f.step).Threads(ctx, as, seconds)
}

func (f fakeSteps) RunDone(ctx context.Context, as ports.RunAs, run string) (ports.RunEnd, error) {
	return stepReader(f.step).RunDone(ctx, as, run)
}

type statusOut struct{ strings.Builder }

func statusHandlerOf(host ports.StatusHost, steps ports.Reader, now func() time.Time, installed func(string) bool) *Status {
	return &Status{Reads: Reads{
		StatusHost: host, State: steps, Now: now,
		Profiles: func() ([]status.Profile, error) { return nil, nil },
		Marks: func(c *service.Request) status.Marks {
			locale := ""
			for _, k := range []string{"LC_ALL", "LC_CTYPE", "LANG"} {
				if v := c.Env[k]; v != "" {
					locale = v
					break
				}
			}
			return status.MarksFor(locale, installed)
		},
	}}
}

func statusCall(t *testing.T, account, device string) *service.Request {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.SchemaDecoder(&cat, "status")(json.RawMessage(`{}`))
	if err != nil {
		t.Fatal(err)
	}
	return &service.Request{
		Caller: service.Caller{Principal: principal.Principal{Account: account}},
		Args:   args,
		Device: wire.DeviceID(device),
		Output: wire.OutputJSON,
		Reply:  wire.ReplyText,
	}
}

func statusSession(t *testing.T, fields map[string]any) ports.StatusSession {
	t.Helper()
	raw, err := json.Marshal(fields)
	if err != nil {
		t.Fatal(err)
	}
	return ports.StatusSession{ID: "s1", Raw: raw}
}

func TestTheStatusHandlerAnswersFromHostFacts(t *testing.T) {
	t.Parallel()
	ready := map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "alice", "state": "ready", "supervisor_pid": 7,
		"t_up": 100.0, "ready_at": 110.0, "boot_id": "b"}
	for _, tc := range []struct {
		sessErr     error
		name        string
		device      string
		wantState   string
		wantFailure wire.Code
		live        bool
	}{
		{name: "a live session", device: "alice", live: true, wantState: "ready"},
		{name: "no device names the solo session", live: true, wantState: "ready"},
		{name: "a dead supervisor", device: "alice", wantState: "failed"},
		{name: "a device without a session", device: "alice", sessErr: os.ErrNotExist, wantState: "none"},
		{name: "an unreadable record fails closed", device: "alice", sessErr: errors.New("EACCES"), wantFailure: wire.CodeDeviceFailure},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var askedDevice string
			host := fakeHost{
				session: func(_ context.Context, device string) (ports.StatusSession, error) {
					askedDevice = device
					if tc.sessErr != nil {
						return ports.StatusSession{}, tc.sessErr
					}
					return statusSession(t, ready), nil
				},
				liveness: func(int, uint64) status.Liveness { return status.Liveness{BootID: "b", Runs: tc.live} },
			}
			h := statusHandlerOf(host, fakeSteps{},
				func() time.Time { return time.Unix(200, 0) }, nil)
			c := statusCall(t, "alice", tc.device)
			var out, errOut statusOut
			c.Stdout, c.Stderr = &out, &errOut
			o, _ := h.Handle(t.Context(), through(&h.Reads, true, c))
			wantDevice := tc.device
			if wantDevice == "" {
				wantDevice = "solo"
			}
			if askedDevice != wantDevice {
				t.Fatalf("read device %q", askedDevice)
			}
			switch {
			case tc.wantFailure != "":
				if o.Err == nil || o.Err.Code != tc.wantFailure || out.Len() != 0 {
					t.Fatalf("%+v out %q", o, out.String())
				}
			default:
				var res map[string]any
				if o.Err != nil || json.Unmarshal([]byte(out.String()), &res) != nil || res["state"] != tc.wantState || res["cmd"] != "status" {
					t.Fatalf("%+v %q", o, out.String())
				}
			}
		})
	}
}

// What the device runtime reports is merged over the answer, and a runtime that cannot be asked leaves the answer and says so.
func TestTheStatusHandlerMergesWhatTheDeviceRuntimeReports(t *testing.T) {
	t.Parallel()
	ready := map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "solo", "state": "ready", "supervisor_pid": 7,
		"t_up": 100.0, "ready_at": 110.0, "boot_id": "b"}
	host := fakeHost{
		session: func(context.Context, string) (ports.StatusSession, error) {
			return statusSession(t, ready), nil
		},
		liveness: func(int, uint64) status.Liveness { return status.Liveness{BootID: "b", Runs: true} },
	}
	steps := fakeSteps{"status": {"config": json.RawMessage(`{"cpus":4}`), "state": json.RawMessage(`"app-exited"`),
		"app_pid": json.RawMessage(`null`), "ok": json.RawMessage(`true`), "cmd": json.RawMessage(`"_runtime"`), "ms": json.RawMessage(`999`)}}
	run := func(steps ports.Reader) map[string]any {
		h := statusHandlerOf(host, steps, func() time.Time { return time.Unix(200, 0) }, nil)
		c := statusCall(t, "", "")
		var out statusOut
		c.Stdout = &out
		o, _ := h.Handle(t.Context(), through(&h.Reads, true, c))
		if o.Err != nil {
			t.Fatalf("%+v", o)
		}
		var res map[string]any
		if err := json.Unmarshal([]byte(out.String()), &res); err != nil {
			t.Fatal(err)
		}
		return res
	}
	res := run(steps)
	if res["state"] != "app-exited" || res["cmd"] != "status" || res["ms"] == 999.0 || !reflect.DeepEqual(res["config"], map[string]any{"cpus": 4.0}) {
		t.Fatalf("merged answer: %v", res)
	}
	if _, ok := res["app_pid"]; !ok || res["host_records_error"] != nil {
		t.Fatalf("the runtime's null is its answer: %v", res)
	}
	if _, has := res["capture"]; has {
		t.Fatalf("no capture source, no capture: %v", res)
	}
	res = run(nil)
	if res["state"] != "ready" || res["host_records_error"] == nil {
		t.Fatalf("a runtime that cannot be asked: %v", res)
	}
}

// The run's limit hits reach status: limits_hit always, limits_note with the lines (root, 11-25: the Go status reads them itself).
func TestTheStatusHandlerReportsTheRunsLimitHits(t *testing.T) {
	t.Parallel()
	ready := map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "solo", "state": "ready", "supervisor_pid": 7,
		"t_up": 100.0, "boot_id": "b", "app_run": "/state/r/1", "frames": "/state/p/frames"}
	var asked [3]string
	host := fakeHost{
		session: func(context.Context, string) (ports.StatusSession, error) {
			return statusSession(t, ready), nil
		},
		liveness: func(int, uint64) status.Liveness { return status.Liveness{BootID: "b", Runs: true} },
		limits: func(_ context.Context, run string, app, frames model.GuestPath) (ports.RunLimitsResult, error) {
			asked = [3]string{run, app.UnsafeGuestPath(), frames.UnsafeGuestPath()}
			row, _ := limits.ParseLine([]byte("frostline-limit-hit name=live-scenes value=7 limit=6 action=refused n=2 proc=App"))
			return ports.RunLimitsResult{Rows: []limits.Row{row}}, nil
		},
	}
	h := statusHandlerOf(host, fakeSteps{}, func() time.Time { return time.Unix(200, 0) }, nil)
	c := statusCall(t, "", "")
	var out statusOut
	c.Stdout = &out
	o, _ := h.Handle(t.Context(), through(&h.Reads, true, c))
	if o.Err != nil {
		t.Fatalf("%+v", o)
	}
	var res struct {
		Note *string `json:"limits_note"`
		Hits *int    `json:"limits_hit"`
	}
	if err := json.Unmarshal([]byte(out.String()), &res); err != nil || res.Hits == nil || *res.Hits != 1 || res.Note == nil ||
		!strings.HasPrefix(*res.Note, "LIMIT HIT live-scenes") {
		t.Fatalf("%v %q", err, out.String())
	}
	if asked != [3]string{"/state/runs/s1", "/state/r/1", "/state/p/frames"} {
		t.Fatalf("read %v", asked)
	}
}

// #2513 r2: the supervisor ended a device whose unit the kernel killed whole at a memory ceiling. status gives the reason and the
// unit's memory hit from its stop record (unit-cgroup.json), and says the session is no longer ready.
func TestStatusSaysADeviceEndedOutOfMemory(t *testing.T) {
	t.Parallel()
	const why = "out of memory: the kernel ended the whole device at a memory ceiling (frostline limits shows yours)"
	ended := map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "solo", "state": "ended", "reason": why, "ended": 190.0,
		"supervisor_pid": 7, "t_up": 100.0, "boot_id": "b", "app_run": "/state/r/1", "frames": "/state/p/frames"}
	host := fakeHost{
		session:  func(context.Context, string) (ports.StatusSession, error) { return statusSession(t, ended), nil },
		liveness: func(int, uint64) status.Liveness { return status.Liveness{BootID: "b"} },
		limits: func(context.Context, string, model.GuestPath, model.GuestPath) (ports.RunLimitsResult, error) {
			rec := `{"files":{"memory.events":"oom_kill 1\noom_group_kill 1\n","memory.peak":"9000","memory.max":"10000"}}`
			rows := limits.CgroupRows(json.RawMessage(rec), "unit-cgroup.json")
			return ports.RunLimitsResult{Rows: rows}, nil
		},
	}
	h := statusHandlerOf(host, fakeSteps{}, func() time.Time { return time.Unix(200, 0) }, nil)
	c := statusCall(t, "", "")
	var out statusOut
	c.Stdout = &out
	if o, err := h.Handle(t.Context(), through(&h.Reads, true, c)); err != nil || o.Err != nil {
		t.Fatalf("%v %+v", err, o)
	}
	var res struct {
		Note   *string `json:"limits_note"`
		Hits   *int    `json:"limits_hit"`
		State  string  `json:"state"`
		Reason string  `json:"reason"`
	}
	if err := json.Unmarshal([]byte(out.String()), &res); err != nil || res.State != "ended" || res.Reason != why || res.Hits == nil ||
		*res.Hits != 1 || res.Note == nil || !strings.HasPrefix(*res.Note, "LIMIT HIT unit-memory") {
		t.Fatalf("%v %q", err, out.String())
	}
}

// An unclaimed warm-pool standby answers status marked standby, by the device list's rule: a claimed one, a dead one and an ended
// one are not marked.
func TestStatusMarksAnUnclaimedStandby(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct {
		standby map[string]any
		name    string
		state   string
		live    bool
		want    bool
	}{
		{name: "booting, unclaimed", state: "booting", live: true, standby: map[string]any{"pool": "refill", "claimed_at": 0.0}, want: true},
		{name: "ready, no claimed_at yet", state: "ready", live: true, standby: map[string]any{"pool": "refill"}, want: true},
		{name: "claimed", state: "ready", live: true, standby: map[string]any{"pool": "refill", "claimed_at": 150.0}},
		{name: "dead supervisor", state: "booting", standby: map[string]any{"pool": "refill"}},
		{name: "ended", state: "ended", live: true, standby: map[string]any{"pool": "refill"}},
		{name: "not a standby", state: "ready", live: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			doc := map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "alice", "state": tc.state, "supervisor_pid": 7,
				"t_up": 100.0, "boot_id": "b", "app": map[string]any{"app_name": "Hello.app", "bundle_id": "com.example.hello"}}
			if tc.standby != nil {
				doc["standby"] = tc.standby
			}
			host := fakeHost{
				session:  func(context.Context, string) (ports.StatusSession, error) { return statusSession(t, doc), nil },
				liveness: func(int, uint64) status.Liveness { return status.Liveness{BootID: "b", Runs: tc.live} },
			}
			h := statusHandlerOf(host, fakeSteps{}, func() time.Time { return time.Unix(200, 0) }, nil)
			c := statusCall(t, "alice", "alice")
			var out statusOut
			c.Stdout = &out
			if o, err := h.Handle(t.Context(), through(&h.Reads, true, c)); err != nil || o.Err != nil {
				t.Fatalf("%v %+v", err, o)
			}
			var res map[string]any
			if err := json.Unmarshal([]byte(out.String()), &res); err != nil {
				t.Fatal(err)
			}
			if v, ok := res["standby"]; tc.want && v != true || !tc.want && ok {
				t.Fatalf("standby %v (present %v), want %v: %s", v, ok, tc.want, out.String())
			}
		})
	}
}

// Human output is frostline_human.render's lines on stdout; a human refusal is frostline_human.failure's on stderr; a typed reply
// carries the answer and writes nothing.
func TestTheStatusHandlerHumanAndTypedReplies(t *testing.T) {
	t.Parallel()
	host := fakeHost{session: func(context.Context, string) (ports.StatusSession, error) {
		return ports.StatusSession{}, os.ErrNotExist
	}}
	h := statusHandlerOf(host, fakeSteps{}, time.Now, nil)
	c := statusCall(t, "", "")
	c.Output = wire.OutputHuman
	var out statusOut
	c.Stdout = &out
	if o, _ := h.Handle(t.Context(), through(&h.Reads, true, c)); o.Err != nil ||
		out.String() != "No app is running.\n  Next  frostline app list\n  Hint  up starts one of these names\n" {
		t.Fatalf("%+v %q", o, out.String())
	}
	out.Reset()
	c.Reply = wire.ReplyTyped
	if o, _ := h.Handle(t.Context(), through(&h.Reads, true, c)); o.Err != nil || len(o.Result) == 0 || out.Len() != 0 {
		t.Fatalf("typed: %+v %q", o, out.String())
	}
}

// Status's canonical argv is nothing or its --deadline; anything else is refused (REVIEW-1573 N4).
func TestStatusArgvAcceptsOnlyItsDeadline(t *testing.T) {
	t.Parallel()
	for argv, want := range map[string]bool{"": true, "--deadline=2.5": true, "--solo": false, "--deadline=1 --x": false, "x": false} {
		if got := statusArgv(strings.Fields(argv)); got != want {
			t.Errorf("%q: %v", argv, got)
		}
	}
}

// The status lines carry the marks of the caller's locale, as the CLI printed them.
func TestTheStatusHandlerPrintsTheCallersMarks(t *testing.T) {
	t.Parallel()
	ready := map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "solo", "state": "ready", "supervisor_pid": 7,
		"t_up": 100.0, "ready_at": 110.0, "boot_id": "b"}
	host := fakeHost{
		session: func(context.Context, string) (ports.StatusSession, error) {
			return statusSession(t, ready), nil
		},
		liveness: func(int, uint64) status.Liveness { return status.Liveness{BootID: "b", Runs: true} },
	}
	h := statusHandlerOf(host, fakeSteps{}, func() time.Time { return time.Unix(200, 0) },
		func(name string) bool { return name == "en_US.ISO-8859-1" })
	for env, want := range map[string]string{"": "✓ Running", "en_US.ISO-8859-1": "+ Running", "en_US.UTF-8": "✓ Running"} {
		c := statusCall(t, "", "")
		c.Output, c.Env = wire.OutputHuman, map[string]string{"LANG": env}
		var out statusOut
		c.Stdout = &out
		if o, _ := h.Handle(t.Context(), through(&h.Reads, true, c)); o.Err != nil || !strings.HasPrefix(out.String(), want) {
			t.Errorf("LANG=%q: %+v %q", env, o, out.String())
		}
	}
}

// The human lines of the bodies the handler built (ready, failed, ended, orphaned, unclaimed) are the ones the Python renderer
// printed for the same bodies (REVIEW-1596 S3): testdata/status_human_golden.json holds them.
func TestHumanLinesOfBuiltBodiesMatchThePythonGolden(t *testing.T) {
	t.Parallel()
	raw, err := os.ReadFile(filepath.Join("testdata", "status_human_golden.json"))
	if err != nil {
		t.Fatal(err)
	}
	var g struct {
		Built []struct {
			Lines []string `json:"lines"`
		} `json:"built"`
	}
	if err := json.Unmarshal(raw, &g); err != nil {
		t.Fatal(err)
	}
	base := map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "solo", "supervisor_pid": 7, "t_up": 100.0,
		"ready_at": 110.0, "boot_id": "b", "label": "rt1", "device_type": map[string]any{"name": "iPhone 17", "points": []int{402, 874}}}
	with := func(extra map[string]any) map[string]any {
		out := map[string]any{}
		for k, v := range base {
			out[k] = v
		}
		for k, v := range extra {
			out[k] = v
		}
		return out
	}
	type built struct {
		session map[string]any
		alive   bool
	}
	cases := []built{
		{with(map[string]any{"state": "ready"}), true},
		{with(map[string]any{"state": "ready", "variant": "lean", "bound_end": 4000.0}), true},
		{with(map[string]any{"state": "failed", "reason": "run-sh.log: the app did not start"}), false},
		{with(map[string]any{"state": "ended"}), false},
		{with(map[string]any{"state": "ready"}), false}, // its supervisor is gone: orphaned
		{with(map[string]any{"state": "relaunching"}), true},
		{nil, false}, // no session
	}
	if len(g.Built) != len(cases) {
		t.Fatalf("%d goldens, %d cases", len(g.Built), len(cases))
	}
	for i, b := range cases {
		host := fakeHost{
			session: func(context.Context, string) (ports.StatusSession, error) {
				if b.session == nil {
					return ports.StatusSession{}, os.ErrNotExist
				}
				return statusSession(t, b.session), nil
			},
			liveness: func(int, uint64) status.Liveness { return status.Liveness{BootID: "b", Runs: b.alive} },
		}
		h := statusHandlerOf(host, fakeSteps{}, func() time.Time { return time.Unix(200, 0) }, nil)
		c := statusCall(t, "", "")
		c.Output = wire.OutputHuman
		var out statusOut
		c.Stdout = &out
		o, _ := h.Handle(t.Context(), through(&h.Reads, true, c))
		if o.Err != nil {
			t.Fatalf("case %d: %+v", i, o.Err)
		}
		lines := []string{}
		if text := strings.TrimSuffix(out.String(), "\n"); text != "" {
			lines = strings.Split(text, "\n")
		}
		want := g.Built[i].Lines
		if b.session != nil && b.session["state"] != "failed" && !b.alive && len(want) == 1 && strings.HasSuffix(want[0], " failed.") {
			// the one deliberate change from Python: a failed answer says why (BUG-up-failed-no-reason)
			want = []string{strings.TrimSuffix(want[0], ".") + ": supervisor exited before cleanup."}
		}
		if !reflect.DeepEqual(lines, want) {
			t.Errorf("case %d:\n go %q\n py %q", i, lines, want)
		}
	}
}

func TestAStepsOwnNameIsNeverTheNextStepAUserIsTold(t *testing.T) {
	t.Parallel()
	r := &Reads{Now: time.Now}
	var out statusOut
	c := &service.Request{Args: decoded(t, "state list", `{}`), Stdout: &out, Stderr: &statusOut{}, Output: wire.OutputJSON}
	failure := &ports.StopFailure{Class: "usage", Message: "the target already has saved data",
		Fields: map[string]json.RawMessage{"next": json.RawMessage(`"frostline _runtime --help"`)}}
	reply, err := r.stepFailure(c, "state restore", time.Now(), failure)
	if err != nil || reply.Code != 2 || strings.Contains(out.String(), "_runtime") || !strings.Contains(out.String(), "frostline state restore --help") {
		t.Fatalf("%+v %v %q", reply, err, out.String())
	}
}

func TestACodeModeCallCarriesItsMarkIntoTheStep(t *testing.T) {
	t.Parallel()
	r := &Reads{Now: time.Now}
	c := &service.Request{Caller: service.Caller{RunOwnerOnly: true}, Device: "d1"}
	if got := r.asker(c); !got.RunOwnerOnly || got.Device != "d1" {
		t.Fatalf("%+v", got)
	}
}

// status carries `capture`, the motion capture state `motion status` told (SURFACE-V2 2a), and nothing when there is none.
func TestTheStatusHandlerCarriesTheCaptureState(t *testing.T) {
	t.Parallel()
	ready := map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "solo", "state": "ready", "supervisor_pid": 7,
		"t_up": 100.0, "ready_at": 110.0, "boot_id": "b"}
	host := fakeHost{
		session: func(context.Context, string) (ports.StatusSession, error) {
			return statusSession(t, ready), nil
		},
		liveness: func(int, uint64) status.Liveness { return status.Liveness{BootID: "b", Runs: true} },
	}
	for _, state := range []json.RawMessage{json.RawMessage(`{"on":true,"frames":12}`), nil} {
		h := statusHandlerOf(host, nil, func() time.Time { return time.Unix(200, 0) }, nil)
		h.Capture = func(context.Context, *service.Request) json.RawMessage { return state }
		var out statusOut
		c := statusCall(t, "", "")
		c.Stdout = &out
		o, err := h.Handle(t.Context(), through(&h.Reads, true, c))
		if err != nil || o.Err != nil {
			t.Fatalf("%+v %v", o, err)
		}
		var res map[string]any
		if err := json.Unmarshal([]byte(out.String()), &res); err != nil {
			t.Fatal(err)
		}
		capture, has := res["capture"]
		if (state == nil) == has || has && !reflect.DeepEqual(capture, map[string]any{"on": true, "frames": 12.0}) {
			t.Fatalf("capture %v (has %v) for %s", capture, has, state)
		}
	}
}

// The app of a device that sleeps or is paused answers nothing, and a question to it lasts until its limit: status asks it nothing then.
func TestStatusAsksNothingOfAnAppThatStandsStill(t *testing.T) {
	t.Parallel()
	ready := map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "alice", "state": "ready", "supervisor_pid": 7,
		"t_up": 100.0, "ready_at": 110.0, "boot_id": "b"}
	host := fakeHost{
		session: func(context.Context, string) (ports.StatusSession, error) {
			return statusSession(t, ready), nil
		},
		liveness: func(int, uint64) status.Liveness { return status.Liveness{BootID: "b", Runs: true} },
	}
	for name, row := range map[string]struct {
		unread                error
		asleep, paused, asked bool
	}{"awake": {asked: true}, "asleep": {asleep: true}, "paused": {paused: true}, "unread": {asleep: true, unread: errors.New("no record"), asked: true}} {
		h := statusHandlerOf(host, nil, func() time.Time { return time.Unix(200, 0) }, nil)
		asked := false
		h.Capture = func(context.Context, *service.Request) json.RawMessage { asked = true; return nil }
		h.Paused = func(context.Context, string) bool { return row.paused }
		h.Sleeping = func(context.Context, string) (ports.SleepState, bool, error) {
			return ports.SleepState{Idle: 30 * time.Second, Asleep: row.asleep, Since: time.Unix(150, 0)}, true, row.unread
		}
		c := statusCall(t, "alice", "alice")
		c.Stdout = &statusOut{}
		if o, err := h.Handle(t.Context(), through(&h.Reads, true, c)); err != nil || o.Err != nil {
			t.Fatalf("%s: %v %+v", name, err, o)
		}
		if asked != row.asked {
			t.Fatalf("%s: asked the app %v, want %v", name, asked, row.asked)
		}
	}
}

// The app of a device can run and answer while its display draws nothing: such a device is stalled, not ready, and the answer has the way
// out. A device that is paused, or whose app has ended, is said to be that.
func TestStatusDoesNotSayReadyOfADisplayThatStands(t *testing.T) {
	t.Parallel()
	ready := map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "alice", "state": "ready", "supervisor_pid": 7,
		"t_up": 100.0, "ready_at": 110.0, "boot_id": "b"}
	host := fakeHost{
		session: func(context.Context, string) (ports.StatusSession, error) {
			return statusSession(t, ready), nil
		},
		liveness: func(int, uint64) status.Liveness { return status.Liveness{BootID: "b", Runs: true} },
	}
	gone := fakeSteps{"status": {"state": json.RawMessage(`"app-exited"`)}}
	for name, tc := range map[string]struct {
		steps        fakeSteps
		want         string
		held, paused bool
	}{
		"it draws":              {want: "ready"},
		"it stands":             {held: true, want: "stalled"},
		"the device is paused":  {held: true, paused: true, want: "ready"},
		"its app has ended too": {held: true, steps: gone, want: "app-exited"},
	} {
		t.Run(name, func(t *testing.T) {
			steps := tc.steps
			if steps == nil {
				steps = fakeSteps{}
			}
			h := statusHandlerOf(host, steps, func() time.Time { return time.Unix(200, 0) }, nil)
			h.Paused = func(context.Context, string) bool { return tc.paused }
			h.DisplayHeld = func(_ context.Context, device string) bool { return tc.held && device == "alice" }
			c := statusCall(t, "alice", "alice")
			var out statusOut
			c.Stdout = &out
			if o, err := h.Handle(t.Context(), through(&h.Reads, true, c)); err != nil || o.Err != nil {
				t.Fatalf("%v %+v", err, o)
			}
			var res struct {
				State  string `json:"state"`
				Reason string `json:"reason"`
				Next   string `json:"next"`
				Hint   string `json:"hint"`
			}
			if err := json.Unmarshal([]byte(out.String()), &res); err != nil || res.State != tc.want {
				t.Fatalf("%v, want %s: %q", err, tc.want, out.String())
			}
			if tc.want == "stalled" && (res.Reason == "" || res.Next != "frostline --device alice relaunch" || res.Hint == "") {
				t.Fatalf("no reason or no way out: %q", out.String())
			}
			out.Reset()
			c.Output = wire.OutputHuman
			if o, err := h.Handle(t.Context(), through(&h.Reads, true, c)); err != nil || o.Err != nil {
				t.Fatalf("%v %+v", err, o)
			}
			stands := strings.Contains(out.String(), "Stalled: the display stands") && strings.Contains(out.String(), "  Next  frostline --device alice relaunch")
			if stands != (tc.want == "stalled") || stands == strings.Contains(out.String(), "Running") && tc.want != "app-exited" {
				t.Fatalf("what a person reads: %q", out.String())
			}
		})
	}
}

// Asking the app for its capture state can take a while, and the app can end meanwhile: the answer says that it did, and how.
func TestStatusSaysThatTheAppEndedWhileItWasAsked(t *testing.T) {
	t.Parallel()
	ready := map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "solo", "state": "ready", "supervisor_pid": 7,
		"t_up": 100.0, "ready_at": 110.0, "boot_id": "b"}
	host := fakeHost{
		session: func(context.Context, string) (ports.StatusSession, error) {
			return statusSession(t, ready), nil
		},
		liveness: func(int, uint64) status.Liveness { return status.Liveness{BootID: "b", Runs: true} },
	}
	records := fakeSteps{"status": {"app_alive": json.RawMessage(`true`)}}
	h := statusHandlerOf(host, records, func() time.Time { return time.Unix(200, 0) }, nil)
	h.Capture = func(context.Context, *service.Request) json.RawMessage {
		records["status"] = map[string]json.RawMessage{"state": json.RawMessage(`"app-exited"`), "app_alive": json.RawMessage(`false`),
			"app_exit": json.RawMessage(`{"pid":41,"exit_signal":"SIGTRAP","observed_at":"2026-12-25T06:57:24Z"}`)}
		return nil
	}
	var out statusOut
	c := statusCall(t, "", "")
	c.Stdout = &out
	if o, err := h.Handle(t.Context(), through(&h.Reads, true, c)); err != nil || o.Err != nil {
		t.Fatalf("%+v %v", o, err)
	}
	var res struct {
		State string `json:"state"`
		Exit  struct {
			Signal string `json:"exit_signal"`
			At     string `json:"observed_at"`
		} `json:"app_exit"`
		Alive bool `json:"app_alive"`
	}
	if err := json.Unmarshal([]byte(out.String()), &res); err != nil {
		t.Fatal(err)
	}
	if res.State != "app-exited" || res.Alive || res.Exit.Signal != "SIGTRAP" || res.Exit.At == "" {
		t.Fatalf("status of an app that ended while it was asked: %q", out.String())
	}
}

// A device `device pause` stopped answers status with the paused mark and the call that resumes it, in JSON and in its lines; a
// device it did not stop has no mark.
func TestStatusMarksAPausedDevice(t *testing.T) {
	t.Parallel()
	ready := map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "alice", "state": "ready", "supervisor_pid": 7,
		"t_up": 100.0, "ready_at": 110.0, "boot_id": "b"}
	host := fakeHost{
		session: func(context.Context, string) (ports.StatusSession, error) {
			return statusSession(t, ready), nil
		},
		liveness: func(int, uint64) status.Liveness { return status.Liveness{BootID: "b", Runs: true} },
	}
	for _, paused := range []bool{true, false} {
		h := statusHandlerOf(host, fakeSteps{}, func() time.Time { return time.Unix(200, 0) }, nil)
		h.Paused = func(_ context.Context, device string) bool { return paused && device == "alice" }
		c := statusCall(t, "alice", "alice")
		var out statusOut
		c.Stdout = &out
		if o, err := h.Handle(t.Context(), through(&h.Reads, true, c)); err != nil || o.Err != nil {
			t.Fatalf("%v %+v", err, o)
		}
		var res struct {
			Paused *struct {
				Why  string `json:"why"`
				Next string `json:"next"`
			} `json:"paused"`
			State string `json:"state"`
		}
		if err := json.Unmarshal([]byte(out.String()), &res); err != nil || res.State != "ready" {
			t.Fatalf("%v %q", err, out.String())
		}
		if paused != (res.Paused != nil) || paused && (res.Paused.Next != "frostline --device alice device resume" || res.Paused.Why == "") {
			t.Fatalf("paused %v: %q", paused, out.String())
		}
		out.Reset()
		c.Output = wire.OutputHuman
		if o, err := h.Handle(t.Context(), through(&h.Reads, true, c)); err != nil || o.Err != nil {
			t.Fatalf("%v %+v", err, o)
		}
		if got := strings.Contains(out.String(), "  Next  frostline --device alice device resume"); got != paused ||
			strings.Contains(out.String(), "  Paused  ") != paused {
			t.Fatalf("paused %v: %q", paused, out.String())
		}
	}
}

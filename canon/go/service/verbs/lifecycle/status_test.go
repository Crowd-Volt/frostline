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
	"frostline/service/authz"
)

type statusFacts struct {
	owners  map[string]string
	members []string
}

func (f statusFacts) InGroup(string, string) (bool, error) { return false, nil }
func (f statusFacts) MemberList() ([]string, error)        { return f.members, nil }
func (f statusFacts) UID(a string) (uint32, bool, error) {
	return map[string]uint32{"alice": 5001, "bob": 5002, "carol": 5003}[a], true, nil
}
func (f statusFacts) Owner(d string) (string, bool, error) {
	o, ok := f.owners[d]
	return o, ok, nil
}

type failingFacts struct{ statusFacts }

func (failingFacts) MemberList() ([]string, error) {
	return nil, errors.New("the group database could not be read")
}
func (failingFacts) Owner(string) (string, bool, error) {
	return "", false, errors.New("the owner record could not be read")
}

// fakeHost is ports.StatusHost over functions the case sets.
type fakeHost struct {
	session  func(ctx context.Context, device, account string) (ports.StatusSession, error)
	liveness func(pid int, id string) status.Liveness
	limits   func(ctx context.Context, run string, appRun, frames model.GuestPath) (ports.RunLimitsResult, error)
}

func (f fakeHost) Session(ctx context.Context, device, account string) (ports.StatusSession, error) {
	return f.session(ctx, device, account)
}
func (f fakeHost) Liveness(pid int, id string) status.Liveness {
	if f.liveness == nil {
		return status.Liveness{}
	}
	return f.liveness(pid, id)
}
func (f fakeHost) Limits(ctx context.Context, run string, appRun, frames model.GuestPath) (ports.RunLimitsResult, error) {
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

func statusHandlerOf(host ports.StatusHost, facts authz.Facts, steps ports.Reader, now func() time.Time, installed func(string) bool) *Status {
	return &Status{Reads: Reads{
		Facts: facts, StatusHost: host, State: steps, Now: now,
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

func statusCall(t *testing.T, account string, team bool, device string) *service.Request {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.SchemaDecoder(&cat, "status")(json.RawMessage(`{}`))
	if err != nil {
		t.Fatal(err)
	}
	role := principal.RoleMember
	if account == "" {
		role = principal.RoleService
	}
	return &service.Request{
		Caller: service.Caller{Principal: principal.Principal{Account: account, Role: role}, Team: team},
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
	return ports.StatusSession{ID: "s1", Owner: "alice", Raw: raw}
}

func TestTheStatusHandlerAppliesTheReadGateAndAnswersFromHostFacts(t *testing.T) {
	t.Parallel()
	ready := map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "alice", "state": "ready", "supervisor_pid": 7,
		"t_up": 100.0, "ready_at": 110.0, "boot_id": "b"}
	for _, tc := range []struct {
		sessErr     error
		name        string
		account     string
		device      string
		wantState   string
		wantDenied  string
		wantFailure wire.Code
		team        bool
		live        bool
	}{
		{name: "owner reads their session", account: "alice", team: true, device: "alice", live: true, wantState: "ready"},
		{name: "no device is the member's default", account: "alice", team: true, live: true, wantState: "ready"},
		{name: "a dead supervisor", account: "alice", team: true, device: "alice", wantState: "failed"},
		{name: "another member's run", account: "bob", team: true, device: "alice", sessErr: ports.ErrStatusOwner,
			wantDenied: "Device alice is private to its owner."},
		{name: "another member's run on the caller's own default device", account: "bob", team: true, device: "bob",
			sessErr: ports.ErrStatusOwner, wantDenied: "Device bob is private to its owner."},
		{name: "another member's run on an unclaimed device", account: "bob", team: true, device: "free1",
			sessErr: ports.ErrStatusOwner, wantDenied: "Device free1 is private to its owner."},
		{name: "the default device without a session", account: "alice", team: true, device: "alice", sessErr: os.ErrNotExist, wantState: "none"},
		{name: "an unclaimed device", account: "alice", team: true, device: "free1", sessErr: os.ErrNotExist, wantState: "none"},
		{name: "another member's default device", account: "alice", team: true, device: "bob", sessErr: os.ErrNotExist,
			wantDenied: "Device bob is private to its owner."},
		{name: "an unreadable record fails closed", account: "alice", team: true, device: "alice", sessErr: errors.New("EACCES"),
			wantFailure: wire.CodeDeviceFailure},
		{name: "the service reads every device", device: "alice", live: true, wantState: "ready"},
		{name: "a single-user box", account: "alice", device: "alice", live: true, wantState: "ready"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var askedDevice, askedAccount string
			host := fakeHost{
				session: func(_ context.Context, device, account string) (ports.StatusSession, error) {
					askedDevice, askedAccount = device, account
					if tc.sessErr != nil {
						return ports.StatusSession{}, tc.sessErr
					}
					return statusSession(t, ready), nil
				},
				liveness: func(int, string) status.Liveness { return status.Liveness{BootID: "b", Matches: tc.live} },
			}
			h := statusHandlerOf(host, statusFacts{owners: map[string]string{"alice": "alice"}, members: []string{"alice", "bob"}}, fakeSteps{},
				func() time.Time { return time.Unix(200, 0) }, nil)
			c := statusCall(t, tc.account, tc.team, tc.device)
			var out, errOut statusOut
			c.Stdout, c.Stderr = &out, &errOut
			o, _ := h.Handle(t.Context(), through(&h.Reads, service.ReadStatus, c))
			wantDevice := tc.device
			if wantDevice == "" {
				wantDevice = "alice"
			}
			if askedDevice != wantDevice {
				t.Fatalf("read device %q", askedDevice)
			}
			if tc.team && tc.account != "" && askedAccount != tc.account || (!tc.team || tc.account == "") && askedAccount != "" {
				t.Fatalf("read as %q", askedAccount)
			}
			switch {
			case tc.wantDenied != "":
				// emit: a JSON refusal on stdout, with status.py's hint
				if o.Err == nil || o.Err.Code != wire.CodeDenied || o.Err.Message != tc.wantDenied || errOut.Len() != 0 ||
					!strings.Contains(out.String(), tc.wantDenied) || !strings.Contains(out.String(), statusPermissionNext) {
					t.Fatalf("%+v out %q err %q", o, out.String(), errOut.String())
				}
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
		session: func(context.Context, string, string) (ports.StatusSession, error) {
			return statusSession(t, ready), nil
		},
		liveness: func(int, string) status.Liveness { return status.Liveness{BootID: "b", Matches: true} },
	}
	steps := fakeSteps{"status": {"config": json.RawMessage(`{"cpus":4}`), "state": json.RawMessage(`"app-exited"`),
		"app_pid": json.RawMessage(`null`), "ok": json.RawMessage(`true`), "cmd": json.RawMessage(`"_runtime"`), "ms": json.RawMessage(`999`)}}
	run := func(steps ports.Reader) map[string]any {
		h := statusHandlerOf(host, statusFacts{}, steps, func() time.Time { return time.Unix(200, 0) }, nil)
		c := statusCall(t, "", false, "")
		var out statusOut
		c.Stdout = &out
		o, _ := h.Handle(t.Context(), through(&h.Reads, service.ReadStatus, c))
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
		session: func(context.Context, string, string) (ports.StatusSession, error) {
			return statusSession(t, ready), nil
		},
		liveness: func(int, string) status.Liveness { return status.Liveness{BootID: "b", Matches: true} },
		limits: func(_ context.Context, run string, app, frames model.GuestPath) (ports.RunLimitsResult, error) {
			asked = [3]string{run, app.UnsafeGuestPath(), frames.UnsafeGuestPath()}
			row, _ := limits.ParseLine([]byte("frostline-limit-hit name=live-scenes value=7 limit=6 action=refused n=2 proc=App"))
			return ports.RunLimitsResult{Rows: []limits.Row{row}}, nil
		},
	}
	h := statusHandlerOf(host, statusFacts{}, fakeSteps{}, func() time.Time { return time.Unix(200, 0) }, nil)
	c := statusCall(t, "", false, "")
	var out statusOut
	c.Stdout = &out
	o, _ := h.Handle(t.Context(), through(&h.Reads, service.ReadStatus, c))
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

// Human output is frostline_human.render's lines on stdout; a human refusal is frostline_human.failure's on stderr; a typed reply
// carries the answer and writes nothing.
func TestTheStatusHandlerHumanAndTypedReplies(t *testing.T) {
	t.Parallel()
	host := fakeHost{session: func(context.Context, string, string) (ports.StatusSession, error) {
		return ports.StatusSession{}, os.ErrNotExist
	}}
	h := statusHandlerOf(host, statusFacts{owners: map[string]string{"alice": "alice"}, members: []string{"alice", "bob"}}, fakeSteps{}, time.Now, nil)
	c := statusCall(t, "", false, "")
	c.Output = wire.OutputHuman
	var out statusOut
	c.Stdout = &out
	if o, _ := h.Handle(t.Context(), through(&h.Reads, service.ReadStatus, c)); o.Err != nil ||
		out.String() != "No app is running.  Start one: frostline up NAME   (frostline apps lists them)\n" {
		t.Fatalf("%+v %q", o, out.String())
	}
	out.Reset()
	c.Reply = wire.ReplyTyped
	if o, _ := h.Handle(t.Context(), through(&h.Reads, service.ReadStatus, c)); o.Err != nil || len(o.Result) == 0 || out.Len() != 0 {
		t.Fatalf("typed: %+v %q", o, out.String())
	}
	denied := statusCall(t, "alice", true, "bob")
	denied.Output = wire.OutputHuman
	var dout, derr statusOut
	denied.Stdout, denied.Stderr = &dout, &derr
	if o, _ := h.Handle(t.Context(), through(&h.Reads, service.ReadStatus, denied)); o.Err == nil || dout.Len() != 0 ||
		derr.String() != "✗ Device bob is private to its owner.\n  Next:  "+statusPermissionNext+"\n" {
		t.Fatalf("%+v %q %q", o, dout.String(), derr.String())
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

// Refusals as frostline_human.failure prints them (human, on stderr) and as emit writes them (JSON, on stdout, with ms): a member and
// an admin on another member's device, a caller whose locale prints ASCII marks, and a host fact that could not be read, which keeps
// its own next step (REVIEW-1596 S3, N1, N2).
func TestTheStatusHandlerRefusals(t *testing.T) {
	t.Parallel()
	host := fakeHost{session: func(context.Context, string, string) (ports.StatusSession, error) {
		s := statusSession(t, map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "bob", "state": "ready"})
		s.Owner = "bob"
		return s, nil
	}}
	installed := func(name string) bool { return name == "en_US.ISO-8859-1" }
	facts := statusFacts{owners: map[string]string{"alice": "alice", "bob": "bob"}, members: []string{"alice", "bob", "carol"}}
	run := func(h *Status, account string, role principal.Role, output wire.OutputMode, env map[string]string) (service.Reply, string, string) {
		c := statusCall(t, account, true, "bob")
		c.Principal.Role, c.Output, c.Env = role, output, env
		var out, errOut statusOut
		c.Stdout, c.Stderr = &out, &errOut
		reply, _ := h.Handle(t.Context(), through(&h.Reads, service.ReadStatus, c))
		return reply, out.String(), errOut.String()
	}
	h := statusHandlerOf(host, facts, fakeSteps{}, time.Now, installed)
	o, out, errOut := run(h, "alice", principal.RoleMember, wire.OutputHuman, nil)
	if o.Err == nil || o.Code != 2 || out != "" || errOut != "✗ Device bob is private to its owner.\n  Next:  "+statusPermissionNext+"\n" {
		t.Fatalf("member: %+v %q %q", o, out, errOut)
	}
	o, out, errOut = run(h, "alice", principal.RoleMember, wire.OutputJSON, nil)
	var obj map[string]any
	if err := json.Unmarshal([]byte(out), &obj); o.Err == nil || err != nil || errOut != "" || obj["error"] != "permission" ||
		obj["next"] != statusPermissionNext || obj["ms"] == nil || obj["ok"] != false || obj["cmd"] != "status" {
		t.Fatalf("member json: %+v %q %q", o, out, errOut)
	}
	if _, _, errOut = run(h, "alice", principal.RoleMember, wire.OutputHuman, map[string]string{"LANG": "en_US.ISO-8859-1"}); !strings.HasPrefix(errOut, "x Device bob") {
		t.Fatalf("ascii: %q", errOut)
	}
	if _, _, errOut = run(h, "alice", principal.RoleMember, wire.OutputHuman,
		map[string]string{"LANG": "en_US.ISO-8859-1", "LC_ALL": "C.UTF-8"}); !strings.HasPrefix(errOut, "✗ ") {
		t.Fatalf("LC_ALL first: %q", errOut)
	}
	// an admin reads another member's run no more than a member does (authz.StatusRead): the same refusal
	o, out, errOut = run(h, "carol", principal.RoleAdmin, wire.OutputHuman, nil)
	if o.Err == nil || o.Code != 2 || out != "" || errOut != "✗ Device bob is private to its owner.\n  Next:  "+statusPermissionNext+"\n" {
		t.Fatalf("admin: %+v %q %q", o, out, errOut)
	}
	// no session record, and the owner records cannot be read: the fact error, with its own next step
	failing := statusHandlerOf(fakeHost{session: func(context.Context, string, string) (ports.StatusSession, error) {
		return ports.StatusSession{}, os.ErrNotExist
	}}, failingFacts{}, fakeSteps{}, time.Now, installed)
	o, out, errOut = run(failing, "alice", principal.RoleMember, wire.OutputHuman, nil)
	if o.Err == nil || out != "" || errOut != "✗ "+authz.FactErrorMessage+".\n  Next:  frostline doctor   (or ask an admin)\n" {
		t.Fatalf("fact error: %+v %q %q", o, out, errOut)
	}
	o, out, _ = run(failing, "alice", principal.RoleMember, wire.OutputJSON, nil)
	if err := json.Unmarshal([]byte(out), &obj); o.Err == nil || err != nil || obj["next"] != "frostline doctor   (or ask an admin)" {
		t.Fatalf("fact error json: %+v %q", o, out)
	}
}

// The status lines carry the marks of the caller's locale, as the CLI printed them.
func TestTheStatusHandlerPrintsTheCallersMarks(t *testing.T) {
	t.Parallel()
	ready := map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "solo", "state": "ready", "supervisor_pid": 7,
		"t_up": 100.0, "ready_at": 110.0, "boot_id": "b"}
	host := fakeHost{
		session: func(context.Context, string, string) (ports.StatusSession, error) {
			return statusSession(t, ready), nil
		},
		liveness: func(int, string) status.Liveness { return status.Liveness{BootID: "b", Matches: true} },
	}
	h := statusHandlerOf(host, statusFacts{}, fakeSteps{}, func() time.Time { return time.Unix(200, 0) },
		func(name string) bool { return name == "en_US.ISO-8859-1" })
	for env, want := range map[string]string{"": "✓ Running", "en_US.ISO-8859-1": "+ Running", "en_US.UTF-8": "✓ Running"} {
		c := statusCall(t, "", false, "")
		c.Output, c.Env = wire.OutputHuman, map[string]string{"LANG": env}
		var out statusOut
		c.Stdout = &out
		if o, _ := h.Handle(t.Context(), through(&h.Reads, service.ReadStatus, c)); o.Err != nil || !strings.HasPrefix(out.String(), want) {
			t.Errorf("LANG=%q: %+v %q", env, o, out.String())
		}
	}
}

// A refusal's next step is printed without terminal controls too.
func TestStatusDeniedEscapesItsNextStep(t *testing.T) {
	t.Parallel()
	h := statusHandlerOf(fakeHost{}, statusFacts{}, nil, time.Now, nil)
	c := statusCall(t, "alice", true, "bob")
	c.Output = wire.OutputHuman
	var errOut statusOut
	c.Stderr = &errOut
	h.denied(c, &authz.Denial{Message: authz.FactErrorMessage, Next: "frostline doctor\x1b]52;c;eA==\a\r\n"}, 1)
	if strings.Count(errOut.String(), "\n") != 2 || strings.ContainsAny(errOut.String(), "\x1b\a\r") {
		t.Fatalf("%q", errOut.String())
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
			session: func(context.Context, string, string) (ports.StatusSession, error) {
				if b.session == nil {
					return ports.StatusSession{}, os.ErrNotExist
				}
				return statusSession(t, b.session), nil
			},
			liveness: func(int, string) status.Liveness { return status.Liveness{BootID: "b", Matches: b.alive} },
		}
		h := statusHandlerOf(host, statusFacts{}, fakeSteps{}, func() time.Time { return time.Unix(200, 0) }, nil)
		c := statusCall(t, "", false, "")
		c.Output = wire.OutputHuman
		var out statusOut
		c.Stdout = &out
		o, _ := h.Handle(t.Context(), through(&h.Reads, service.ReadStatus, c))
		if o.Err != nil {
			t.Fatalf("case %d: %+v", i, o.Err)
		}
		lines := []string{}
		if text := strings.TrimSuffix(out.String(), "\n"); text != "" {
			lines = strings.Split(text, "\n")
		}
		if !reflect.DeepEqual(lines, g.Built[i].Lines) {
			t.Errorf("case %d:\n go %q\n py %q", i, lines, g.Built[i].Lines)
		}
	}
}

func TestAStepsOwnNameIsNeverTheNextStepAUserIsTold(t *testing.T) {
	t.Parallel()
	r := &Reads{Now: time.Now}
	var out statusOut
	c := &service.Request{Args: decoded(t, "data", `{"action":"list"}`), Stdout: &out, Stderr: &statusOut{}, Output: wire.OutputJSON}
	failure := &ports.StopFailure{Class: "usage", Message: "the target already has saved data",
		Fields: map[string]json.RawMessage{"next": json.RawMessage(`"frostline _runtime --help"`)}}
	reply, err := r.stepFailure(c, "snapshot", time.Now(), failure)
	if err != nil || reply.Code != 2 || strings.Contains(out.String(), "_runtime") || !strings.Contains(out.String(), "frostline snapshot --help") {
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

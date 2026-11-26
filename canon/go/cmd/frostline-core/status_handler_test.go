package main

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/adapters/hostfacts"
	"frostline/api/local"
	"frostline/api/wire"
	"frostline/domain/limits"
	"frostline/domain/model"
	"frostline/domain/status"
	"frostline/service"
	"frostline/service/authz"
)

// A late-gated read handler runs on the read gate's deferral (an unowned device): it applies the gate itself.
func TestTheStatusLateHandlerRunsOnTheReadDeferral(t *testing.T) {
	t.Parallel()
	var mu sync.Mutex
	var got *service.Call
	b := newBoxLate(t, true, time.Second, nil, map[string]service.Handler{
		"status": func(_ context.Context, c *service.Call) service.Outcome {
			mu.Lock()
			got = c
			mu.Unlock()
			return service.Outcome{Code: 0, Started: true}
		},
	})
	r := roundTrip(t, b.sock, call("status", "free1", `{}`, nil))
	mu.Lock()
	defer mu.Unlock()
	if got == nil || r.exit == nil || r.exit.Code != 0 {
		t.Fatalf("handler call %+v, reply %+v", got, r)
	}
	if !got.Team {
		t.Fatal("the handler was not told the connection is a team connection")
	}
}

// The late registry is only for late-gated reads: NewServer refuses tap there, and status registered both ways
// (REVIEW-1573-r1 N2). A misplaced entry can never run, on a deferral or on a grant.
func TestNewServerRefusesAMisplacedLateReadHandler(t *testing.T) {
	t.Parallel()
	h := func(context.Context, *service.Call) service.Outcome { return service.Outcome{} }
	for _, tc := range []struct {
		native, late map[string]service.Handler
		name         string
	}{
		{name: "tap is not a late-gated read", late: map[string]service.Handler{"tap": h}},
		{name: "a read that is not late-gated", late: map[string]service.Handler{"ui-tree": h}},
		{name: "status in both registries", native: map[string]service.Handler{"status": h}, late: map[string]service.Handler{"status": h}},
	} {
		if _, err := service.NewServer(&service.Config{Handlers: tc.native, LateReadHandlers: tc.late}); !errors.Is(err, service.ErrLateReadHandler) {
			t.Errorf("%s: %v", tc.name, err)
		}
	}
	if _, err := service.NewServer(&service.Config{LateReadHandlers: map[string]service.Handler{"status": h}}); err != nil {
		t.Fatalf("status alone: %v", err)
	}
}

// An ordinary Go handler for a late-gated read still needs a positive grant: on a deferral it never runs.
func TestAnOrdinaryHandlerForALateReadNeedsAGrant(t *testing.T) {
	t.Parallel()
	ran := false
	var mu sync.Mutex
	b := newBoxLate(t, true, time.Second, map[string]service.Handler{
		"status": func(context.Context, *service.Call) service.Outcome {
			mu.Lock()
			ran = true
			mu.Unlock()
			return service.Outcome{Code: 0}
		},
	}, nil)
	r := roundTrip(t, b.sock, call("status", "free1", `{}`, nil))
	mu.Lock()
	defer mu.Unlock()
	if ran || r.exit == nil || r.exit.Code != 2 || r.exit.Error.Code != wire.CodeDenied {
		t.Fatalf("ran %v, reply %+v", ran, r)
	}
}

// The effect-time recheck applies the same late-read rule as dispatch: a registered late handler that commits on the
// read gate's deferral is still authorized at commit (REVIEW-1573-r1 N1).
func TestALateReadHandlerCommitsOnTheDeferral(t *testing.T) {
	t.Parallel()
	var mu sync.Mutex
	var commitErr error
	committed := false
	b := newBoxLate(t, true, time.Second, nil, map[string]service.Handler{
		"status": func(_ context.Context, c *service.Call) service.Outcome {
			err := c.Commit()
			mu.Lock()
			commitErr, committed = err, true
			mu.Unlock()
			if err != nil {
				return service.Outcome{Code: 2, Err: &wire.Error{Code: wire.CodeDenied, Message: err.Error(), Effect: wire.EffectNone}}
			}
			return service.Outcome{Code: 0, Started: true}
		},
	})
	r := roundTrip(t, b.sock, call("status", "free1", `{}`, nil))
	mu.Lock()
	defer mu.Unlock()
	if !committed || commitErr != nil || r.exit == nil || r.exit.Code != 0 {
		t.Fatalf("committed %v err %v reply %+v", committed, commitErr, r)
	}
}

type statusFacts struct {
	owners  map[string]string
	members []string
}

func (f statusFacts) InGroup(string, string) (bool, error) { return false, nil }
func (f statusFacts) MemberList() ([]string, error)        { return f.members, nil }
func (f statusFacts) UID(a string) (uint32, bool, error) {
	return map[string]uint32{"alice": 5001, "bob": 5002}[a], true, nil
}
func (f statusFacts) Owner(d string) (string, bool, error) {
	o, ok := f.owners[d]
	return o, ok, nil
}

type statusOut struct {
	strings.Builder
}

func statusCall(t *testing.T, account string, team bool, device string) *service.Call {
	t.Helper()
	args, err := service.SchemaDecoder(catalog(), "status")(json.RawMessage(`{}`))
	if err != nil {
		t.Fatal(err)
	}
	role := local.RoleMember
	if account == "" {
		role = local.RoleService
	}
	return &service.Call{Args: args, Principal: local.Principal{Account: account, Role: role},
		Team: team, Device: wire.DeviceID(device), Output: wire.OutputJSON, Reply: wire.ReplyText}
}

func session(t *testing.T, fields map[string]any) hostfacts.StatusSession {
	t.Helper()
	raw, err := json.Marshal(fields)
	if err != nil {
		t.Fatal(err)
	}
	return hostfacts.StatusSession{ID: "s1", Owner: "alice", Raw: raw}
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
		{name: "another member's run", account: "bob", team: true, device: "alice", sessErr: hostfacts.ErrStatusOwner,
			wantDenied: "Device alice is private to its owner."},
		{name: "another member's run on the caller's own default device", account: "bob", team: true, device: "bob",
			sessErr: hostfacts.ErrStatusOwner, wantDenied: "Device bob is private to its owner."},
		{name: "another member's run on an unclaimed device", account: "bob", team: true, device: "free1",
			sessErr: hostfacts.ErrStatusOwner, wantDenied: "Device free1 is private to its owner."},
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
			deps := statusDeps{
				session: func(_ context.Context, device, account string) (hostfacts.StatusSession, error) {
					askedDevice, askedAccount = device, account
					if tc.sessErr != nil {
						return hostfacts.StatusSession{}, tc.sessErr
					}
					return session(t, ready), nil
				},
				liveness: func(int, string) status.Liveness { return status.Liveness{BootID: "b", Matches: tc.live} },
				profiles: func() ([]status.Profile, error) { return nil, nil },
				kit:      func() *string { return nil },
				facts:    statusFacts{owners: map[string]string{"alice": "alice"}, members: []string{"alice", "bob"}},
				now:      func() time.Time { return time.Unix(200, 0) },
			}
			c := statusCall(t, tc.account, tc.team, tc.device)
			var out, errOut statusOut
			c.Stdout, c.Stderr = &out, &errOut
			o := statusHandler(deps)(t.Context(), c)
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

// The run's limit hits reach status: limits_hit always, limits_note with the lines (root, 11-25: the Go status reads
// them itself).
func TestTheStatusHandlerReportsTheRunsLimitHits(t *testing.T) {
	t.Parallel()
	ready := map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "solo", "state": "ready", "supervisor_pid": 7,
		"t_up": 100.0, "boot_id": "b", "app_run": "/state/r/1", "frames": "/state/p/frames"}
	var asked [3]string
	deps := statusDeps{
		session:  func(context.Context, string, string) (hostfacts.StatusSession, error) { return session(t, ready), nil },
		liveness: func(int, string) status.Liveness { return status.Liveness{BootID: "b", Matches: true} },
		profiles: func() ([]status.Profile, error) { return nil, nil },
		kit:      func() *string { return nil },
		facts:    statusFacts{},
		now:      func() time.Time { return time.Unix(200, 0) },
		limits: func(_ context.Context, run string, app, frames model.GuestPath) (hostfacts.RunLimitsResult, error) {
			asked = [3]string{run, app.UnsafeGuestPath(), frames.UnsafeGuestPath()}
			row, _ := limits.ParseLine([]byte("frostline-limit-hit name=live-scenes value=7 limit=6 action=refused n=2 proc=App"))
			return hostfacts.RunLimitsResult{Rows: []limits.Row{row}}, nil
		},
	}
	c := statusCall(t, "", false, "")
	var out statusOut
	c.Stdout = &out
	if o := statusHandler(deps)(t.Context(), c); o.Err != nil {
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

// Human output is frostline_human.render's lines on stdout; a human refusal is frostline_human.failure's on stderr; a
// typed reply carries the answer and writes nothing.
func TestTheStatusHandlerHumanAndTypedReplies(t *testing.T) {
	t.Parallel()
	deps := statusDeps{
		session: func(context.Context, string, string) (hostfacts.StatusSession, error) {
			return hostfacts.StatusSession{}, os.ErrNotExist
		},
		profiles: func() ([]status.Profile, error) { return nil, nil },
		kit:      func() *string { return nil },
		facts:    statusFacts{owners: map[string]string{"alice": "alice"}, members: []string{"alice", "bob"}},
		now:      time.Now,
	}
	c := statusCall(t, "", false, "")
	c.Output = wire.OutputHuman
	var out statusOut
	c.Stdout = &out
	if o := statusHandler(deps)(t.Context(), c); o.Err != nil ||
		out.String() != "No app is running.  Start one: frostline up NAME   (frostline apps lists them)\n" {
		t.Fatalf("%+v %q", o, out.String())
	}
	out.Reset()
	c.Reply = wire.ReplyTyped
	if o := statusHandler(deps)(t.Context(), c); o.Err != nil || len(o.Result) == 0 || out.Len() != 0 {
		t.Fatalf("typed: %+v %q", o, out.String())
	}
	denied := statusCall(t, "alice", true, "bob")
	denied.Output = wire.OutputHuman
	var dout, derr statusOut
	denied.Stdout, denied.Stderr = &dout, &derr
	if o := statusHandler(deps)(t.Context(), denied); o.Err == nil || dout.Len() != 0 ||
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

type failingFacts struct{ statusFacts }

func (failingFacts) MemberList() ([]string, error) {
	return nil, errors.New("the group database could not be read")
}
func (failingFacts) Owner(string) (string, bool, error) {
	return "", false, errors.New("the owner record could not be read")
}

// Refusals as frostline_human.failure prints them (human, on stderr) and as emit writes them (JSON, on stdout, with ms):
// a member and an admin on another member's device, a caller whose locale prints ASCII marks, and a host fact that
// could not be read, which keeps its own next step (REVIEW-1596 S3, N1, N2).
func TestTheStatusHandlerRefusals(t *testing.T) {
	t.Parallel()
	deps := statusDeps{
		session: func(context.Context, string, string) (hostfacts.StatusSession, error) {
			s := session(t, map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "bob", "state": "ready"})
			s.Owner = "bob"
			return s, nil
		},
		liveness: func(int, string) status.Liveness { return status.Liveness{} },
		profiles: func() ([]status.Profile, error) { return nil, nil },
		kit:      func() *string { return nil },
		locale:   func(name string) bool { return name == "en_US.ISO-8859-1" },
		facts:    statusFacts{owners: map[string]string{"alice": "alice", "bob": "bob"}, members: []string{"alice", "bob", "carol"}},
		now:      time.Now,
	}
	run := func(d statusDeps, account string, role local.Role, output wire.OutputMode, env map[string]string) (service.Outcome, string, string) {
		c := statusCall(t, account, true, "bob")
		c.Principal.Role, c.Output, c.Env = role, output, env
		var out, errOut statusOut
		c.Stdout, c.Stderr = &out, &errOut
		return statusHandler(d)(t.Context(), c), out.String(), errOut.String()
	}
	o, out, errOut := run(deps, "alice", local.RoleMember, wire.OutputHuman, nil)
	if o.Err == nil || o.Code != 2 || out != "" || errOut != "✗ Device bob is private to its owner.\n  Next:  "+statusPermissionNext+"\n" {
		t.Fatalf("member: %+v %q %q", o, out, errOut)
	}
	o, out, errOut = run(deps, "alice", local.RoleMember, wire.OutputJSON, nil)
	var obj map[string]any
	if err := json.Unmarshal([]byte(out), &obj); o.Err == nil || err != nil || errOut != "" || obj["error"] != "permission" ||
		obj["next"] != statusPermissionNext || obj["ms"] == nil || obj["ok"] != false || obj["cmd"] != "status" {
		t.Fatalf("member json: %+v %q %q", o, out, errOut)
	}
	if _, _, errOut = run(deps, "alice", local.RoleMember, wire.OutputHuman, map[string]string{"LANG": "en_US.ISO-8859-1"}); !strings.HasPrefix(errOut, "x Device bob") {
		t.Fatalf("ascii: %q", errOut)
	}
	if _, _, errOut = run(deps, "alice", local.RoleMember, wire.OutputHuman,
		map[string]string{"LANG": "en_US.ISO-8859-1", "LC_ALL": "C.UTF-8"}); !strings.HasPrefix(errOut, "✗ ") {
		t.Fatalf("LC_ALL first: %q", errOut)
	}
	// an admin reads another member's run no more than a member does (authz.StatusRead): the same refusal
	o, out, errOut = run(deps, "carol", local.RoleAdmin, wire.OutputHuman, nil)
	if o.Err == nil || o.Code != 2 || out != "" || errOut != "✗ Device bob is private to its owner.\n  Next:  "+statusPermissionNext+"\n" {
		t.Fatalf("admin: %+v %q %q", o, out, errOut)
	}
	// no session record, and the owner records cannot be read: the fact error, with its own next step
	failing := deps
	failing.facts = failingFacts{}
	failing.session = func(context.Context, string, string) (hostfacts.StatusSession, error) {
		return hostfacts.StatusSession{}, os.ErrNotExist
	}
	o, out, errOut = run(failing, "alice", local.RoleMember, wire.OutputHuman, nil)
	if o.Err == nil || out != "" || errOut != "✗ "+authz.FactErrorMessage+".\n  Next:  frostline doctor   (or ask an admin)\n" {
		t.Fatalf("fact error: %+v %q %q", o, out, errOut)
	}
	o, out, _ = run(failing, "alice", local.RoleMember, wire.OutputJSON, nil)
	if err := json.Unmarshal([]byte(out), &obj); o.Err == nil || err != nil || obj["next"] != "frostline doctor   (or ask an admin)" {
		t.Fatalf("fact error json: %+v %q", o, out)
	}
}

// The status lines carry the marks of the caller's locale, as the CLI printed them.
func TestTheStatusHandlerPrintsTheCallersMarks(t *testing.T) {
	t.Parallel()
	ready := map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "solo", "state": "ready", "supervisor_pid": 7,
		"t_up": 100.0, "ready_at": 110.0, "boot_id": "b"}
	deps := statusDeps{
		session:  func(context.Context, string, string) (hostfacts.StatusSession, error) { return session(t, ready), nil },
		liveness: func(int, string) status.Liveness { return status.Liveness{BootID: "b", Matches: true} },
		profiles: func() ([]status.Profile, error) { return nil, nil },
		kit:      func() *string { return nil },
		locale:   func(name string) bool { return name == "en_US.ISO-8859-1" },
		facts:    statusFacts{},
		now:      func() time.Time { return time.Unix(200, 0) },
	}
	for env, want := range map[string]string{"": "✓ Running", "en_US.ISO-8859-1": "+ Running", "en_US.UTF-8": "✓ Running"} {
		c := statusCall(t, "", false, "")
		c.Output, c.Env = wire.OutputHuman, map[string]string{"LANG": env}
		var out statusOut
		c.Stdout = &out
		if o := statusHandler(deps)(t.Context(), c); o.Err != nil || !strings.HasPrefix(out.String(), want) {
			t.Errorf("LANG=%q: %+v %q", env, o, out.String())
		}
	}
}

// A refusal's next step is printed without terminal controls too.
func TestStatusDeniedEscapesItsNextStep(t *testing.T) {
	t.Parallel()
	c := statusCall(t, "alice", true, "bob")
	c.Output = wire.OutputHuman
	var errOut statusOut
	c.Stderr = &errOut
	statusDenied(c, &authz.Denial{Message: authz.FactErrorMessage, Next: "frostline doctor\x1b]52;c;eA==\a\r\n"}, status.UnicodeMarks, 1)
	if strings.Count(errOut.String(), "\n") != 2 || strings.ContainsAny(errOut.String(), "\x1b\a\r") {
		t.Fatalf("%q", errOut.String())
	}
}

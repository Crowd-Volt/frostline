package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/service"
)

// What a team box (statusFacts and carol the admin: teamFacts) lets each caller do with every form of `snapshot` on alice's
// device, and that a refused call never reaches the host step. Policy: root and the service read every device, but not from a
// Code Mode run; an admin has no read of another member's session (with --force or without), and changes their saved data only
// with --force; a member reaches neither.
func TestSnapshotGateByCaller(t *testing.T) {
	t.Parallel()
	const capture, list, restore = `{}`, `{"action":"list"}`, `{"action":"restore","snapshot_name":"fresh"}`
	const forcedCapture, forcedRestore = `{"force":true}`, `{"action":"restore","snapshot_name":"fresh","force":true}`
	cases := []struct {
		name, account, device, args, runOwner string
		role                                  principal.Role
		codeMode, allowed                     bool
	}{
		{name: "member B captures A's device", role: principal.RoleMember, account: "bob", device: "alice", args: capture, runOwner: "alice"},
		{name: "member B forces it", role: principal.RoleMember, account: "bob", device: "alice", args: forcedCapture, runOwner: "alice"},
		{name: "member B captures A's run on B's device", role: principal.RoleMember, account: "bob", device: "bob", args: capture, runOwner: "alice"},
		{name: "member B lists on A's device", role: principal.RoleMember, account: "bob", device: "alice", args: list, runOwner: "alice"},
		{name: "member B restores on A's device with --force", role: principal.RoleMember, account: "bob", device: "alice", args: forcedRestore, runOwner: "alice"},
		{name: "Code Mode captures a foreign run", role: principal.RoleMember, account: "bob", device: "bob", args: capture, runOwner: "alice", codeMode: true},
		{name: "Code Mode restores beside a foreign run", role: principal.RoleMember, account: "bob", device: "bob", args: restore, runOwner: "alice", codeMode: true},
		{name: "Code Mode captures its own run", role: principal.RoleMember, account: "bob", device: "bob", args: capture, runOwner: "bob", codeMode: true, allowed: true},
		{name: "member B captures B's own run", role: principal.RoleMember, account: "bob", device: "bob", args: capture, runOwner: "bob", allowed: true},
		{name: "the admin captures A's device", role: principal.RoleAdmin, account: "carol", device: "alice", args: capture, runOwner: "alice"},
		{name: "the admin captures it with --force", role: principal.RoleAdmin, account: "carol", device: "alice", args: forcedCapture, runOwner: "alice"},
		{name: "the admin restores on A's device", role: principal.RoleAdmin, account: "carol", device: "alice", args: restore, runOwner: "alice"},
		{name: "the admin restores there with --force", role: principal.RoleAdmin, account: "carol", device: "alice", args: forcedRestore, runOwner: "alice", allowed: true},
		{name: "the service captures A's device", role: principal.RoleService, device: "alice", args: capture, runOwner: "alice", allowed: true},
		{name: "root captures A's device", role: principal.RoleRoot, device: "alice", args: capture, runOwner: "alice", allowed: true},
		{name: "a service Code Mode run captures", role: principal.RoleService, device: "alice", args: capture, runOwner: "alice", codeMode: true},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			rec := &recorder{answers: map[string]map[string]json.RawMessage{"snapshot": rawObject(t, `{"ok":true,"snapshot":"/r/s"}`)}}
			f := &fakeSaved{anyBundle: true}
			reads := readsWith(rec)
			fillStores(&reads)
			reads.State = threadRecorder{rec: rec}
			reads.Facts = ownedFacts{owners: map[string]string{"alice": "alice", "bob": "bob"}}
			reads.StatusHost = fakeHost{session: func(context.Context, string, string) (ports.StatusSession, error) {
				// The host shows a member only a run of theirs, as ReadStatusSession does.
				if tc.account != "" && tc.runOwner != tc.account {
					return ports.StatusSession{}, ports.ErrStatusOwner
				}
				return ports.StatusSession{Owner: tc.runOwner}, nil
			}}
			var out statusOut
			c := memberCall(t, "snapshot", tc.args, tc.role, tc.account, &out, wire.OutputJSON)
			c.Team, c.RunOwnerOnly, c.Device = true, tc.codeMode, wire.DeviceID(tc.device)
			reply, err := (&Snapshot{Reads: reads, Saved: f}).Handle(t.Context(), through(&reads, service.ReadHanded, c))
			if err != nil {
				t.Fatal(err)
			}
			if tc.allowed {
				if reply.Code != 0 || reached(rec, f) != 1 || deviceOf(rec, f) != tc.device {
					t.Fatalf("refused: %+v %q, asked %+v", reply, out.String(), rec.got)
				}
				return
			}
			if reply.Code != 2 || reply.Err == nil || reply.Err.Code != wire.CodeDenied || reached(rec, f) != 0 {
				t.Fatalf("not refused: %+v %q, asked %+v", reply, out.String(), rec.got)
			}
			if obj := jsonOut(t, &out); obj["error"] != "permission" || obj["cmd"] != "snapshot" || obj["ok"] != false || obj["next"] == nil {
				t.Fatalf("%v", obj)
			}
		})
	}
}

// The actions are judged by the rule for a change, not by the thread snapshot's read gate: each reaches the step where the two
// rules differ (a device of the member's own that nobody has started, an admin's --force), and the thread snapshot does not.
func TestSnapshotActionsAreJudgedAsChangesAndTheCaptureAsARead(t *testing.T) {
	t.Parallel()
	forms := []struct {
		args   string
		change bool
	}{
		{`{}`, false}, {`{"action":"list"}`, true}, {`{"action":"save","snapshot_name":"fresh","snapshot_app":"Demo"}`, true},
		{`{"action":"restore","snapshot_name":"fresh"}`, true}, {`{"action":"rm","snapshot_name":"fresh"}`, true},
	}
	for _, form := range forms {
		for name, tc := range map[string]struct {
			account, device, args string
			role                  principal.Role
		}{
			"bob's second device, never started": {account: "bob", role: principal.RoleMember, device: "bob-2", args: form.args},
			"the admin with --force on alice's":  {account: "carol", role: principal.RoleAdmin, device: "alice", args: withForce(form.args)},
		} {
			rec := &recorder{answers: map[string]map[string]json.RawMessage{"snapshot": rawObject(t, `{"ok":true,"snapshot":"/r/s"}`)}}
			f := &fakeSaved{anyBundle: true}
			reads := readsWith(rec)
			fillStores(&reads)
			reads.State = threadRecorder{rec: rec}
			reads.Facts = ownedFacts{owners: map[string]string{"alice": "alice"}}
			reads.StatusHost = fakeHost{session: func(context.Context, string, string) (ports.StatusSession, error) {
				return ports.StatusSession{}, os.ErrNotExist
			}}
			var out statusOut
			c := memberCall(t, "snapshot", tc.args, tc.role, tc.account, &out, wire.OutputJSON)
			c.Team, c.Device = true, wire.DeviceID(tc.device)
			reply, err := (&Snapshot{Reads: reads, Saved: f}).Handle(t.Context(), through(&reads, service.ReadHanded, c))
			if err != nil || (reached(rec, f) == 1) != form.change {
				t.Errorf("%s, %s: asked the step %d times: %+v %v %q", form.args, name, reached(rec, f), reply, err, out.String())
			}
		}
	}
}

func withForce(args string) string {
	if args == `{}` {
		return `{"force":true}`
	}
	return strings.Replace(args, "{", `{"force":true,`, 1)
}

// A capture that names no device reads the caller's default device and the step runs on the device that was judged; a session
// record that cannot be read stops the call.
func TestSnapshotGateJudgesTheDeviceTheStepRunsOn(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct {
		err     error
		allowed bool
	}{
		"no session on the default device": {err: os.ErrNotExist, allowed: true},
		"a record that cannot be read":     {err: errors.New("disk")},
	} {
		t.Run(name, func(t *testing.T) {
			rec := &recorder{answers: map[string]map[string]json.RawMessage{"snapshot": rawObject(t, `{"ok":true,"snapshot":"/r/s"}`)}}
			f := &fakeSaved{anyBundle: true}
			reads := readsWith(rec)
			fillStores(&reads)
			reads.State = threadRecorder{rec: rec}
			reads.Facts = ownedFacts{}
			judged := ""
			reads.StatusHost = fakeHost{session: func(_ context.Context, device, _ string) (ports.StatusSession, error) {
				judged = device
				return ports.StatusSession{}, tc.err
			}}
			var out statusOut
			c := memberCall(t, "snapshot", `{}`, principal.RoleMember, "bob", &out, wire.OutputJSON)
			c.Team = true
			reply, err := (&Snapshot{Reads: reads, Saved: f}).Handle(t.Context(), through(&reads, service.ReadHanded, c))
			if judged != "bob" {
				t.Fatalf("judged %q", judged)
			}
			if tc.allowed {
				if err != nil || reply.Code != 0 || reached(rec, f) != 1 || deviceOf(rec, f) != "bob" {
					t.Fatalf("%+v %v %+v", reply, err, rec.got)
				}
				return
			}
			if err == nil || reached(rec, f) != 0 {
				t.Fatalf("%+v %v %+v", reply, err, rec.got)
			}
		})
	}
}

// ownedFacts is the team box of teamFacts (carol is the admin) with an ownership record.
type ownedFacts struct {
	teamFacts
	owners map[string]string
}

func (f ownedFacts) Owner(d string) (string, bool, error) {
	o, ok := f.owners[d]
	return o, ok, nil
}

// reached is how many times the call reached the runtime or the saved data, and deviceOf the device it reached them for.
func reached(rec *recorder, f *fakeSaved) int { return len(rec.got) + len(f.calls) }

func deviceOf(rec *recorder, f *fakeSaved) string {
	if len(rec.got) > 0 {
		return rec.got[0].target.Device
	}
	if len(f.calls) > 0 {
		return f.calls[0]
	}
	return ""
}

// threadRecorder is the runtime for the thread snapshot: it answers it from the table and notes who asked.
type threadRecorder struct {
	stepReader
	rec *recorder
}

func (t threadRecorder) Threads(_ context.Context, as ports.RunAs, _ float64) (ports.Report, error) {
	t.rec.got = append(t.rec.got, asked{target: as, phase: "snapshot"})
	return t.rec.answers["snapshot"], nil
}

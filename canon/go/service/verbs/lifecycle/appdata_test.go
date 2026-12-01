package lifecycleverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/service"
)

// asked is one step the verb asked of the device runtime, and as whom.
type asked struct {
	target ports.RunAs
	phase  string
	flags  []string
}

// recorder answers each step from a table and remembers what it was asked.
type recorder struct {
	answers map[string]map[string]json.RawMessage
	fail    map[string]error
	got     []asked
}

func (r *recorder) Step(_ context.Context, t ports.RunAs, phase string, flags ...string) (map[string]json.RawMessage, error) {
	r.got = append(r.got, asked{target: t, phase: phase, flags: flags})
	if err := r.fail[phase]; err != nil {
		return nil, err
	}
	return r.answers[phase], nil
}

func readsWith(steps ports.HostSteps) Reads {
	return Reads{Steps: steps, Now: time.Now}
}

func memberCall(t *testing.T, verb, args string, role principal.Role, account string, out *statusOut, output wire.OutputMode) *service.Request {
	t.Helper()
	return &service.Request{Caller: service.Caller{Principal: principal.Principal{Account: account, Role: role}}, Args: decoded(t, verb, args), Stdout: out, Stderr: &statusOut{}, Output: output}
}

func rawObject(t *testing.T, text string) map[string]json.RawMessage {
	t.Helper()
	var obj map[string]json.RawMessage
	if err := json.Unmarshal([]byte(text), &obj); err != nil {
		t.Fatal(err)
	}
	return obj
}

func jsonOut(t *testing.T, out *statusOut) map[string]any {
	t.Helper()
	var obj map[string]any
	if err := json.Unmarshal([]byte(strings.TrimSpace(out.String())), &obj); err != nil {
		t.Fatalf("%v: %q", err, out.String())
	}
	return obj
}

func TestDataRefusesWhatItWillNotErase(t *testing.T) {
	t.Parallel()
	for _, args := range []string{
		`{"action":"clear"}`,                           // no app, no --all
		`{"action":"clear","all":true,"target":"App"}`, // both
		`{"action":"clear","target":"/etc"}`,           // a path
		`{"action":"clear","target":"../x.app"}`,
		`{"action":"clear","target":"~/App.app"}`,
	} {
		rec := &recorder{}
		h := &Data{Reads: readsWith(rec)}
		var out statusOut
		c := memberCall(t, "data", args, principal.RoleMember, "alice", &out, wire.OutputJSON)
		reply, err := h.Handle(t.Context(), c)
		if err != nil || reply.Code != 2 || reply.Err == nil || len(rec.got) != 0 {
			t.Fatalf("%s: %+v %v, asked %d", args, reply, err, len(rec.got))
		}
		if obj := jsonOut(t, &out); obj["error"] != "usage" || obj["ok"] != false {
			t.Fatalf("%s: %v", args, obj)
		}
	}
}

func TestDataAsksTheStepAsTheCallerWithTheirWordsAndAnswersItsRows(t *testing.T) {
	t.Parallel()
	rec := &recorder{answers: map[string]map[string]json.RawMessage{"data": rawObject(t,
		`{"ok":true,"cmd":"data","ms":3,"dir":"/s/appdata","data":[{"device":"@alice","bundle_id":"com.a.b","bytes":2500000,"saved_at":"t","store":"/s/x"}]}`)}}
	h := &Data{Reads: readsWith(rec)}
	var out statusOut
	c := memberCall(t, "data", `{"action":"list"}`, principal.RoleMember, "alice", &out, wire.OutputJSON)
	c.Device = "alice-2"
	if reply, err := h.Handle(t.Context(), c); err != nil || reply.Code != 0 {
		t.Fatalf("%+v %v", reply, err)
	}
	if len(rec.got) != 1 || rec.got[0].phase != "data" || rec.got[0].target.Account != "alice" || rec.got[0].target.Device != "alice-2" || rec.got[0].target.Force {
		t.Fatalf("%+v", rec.got)
	}
	if want := []string{"--arg", `["list"]`}; strings.Join(rec.got[0].flags, "|") != strings.Join(want, "|") {
		t.Fatalf("flags %q", rec.got[0].flags)
	}
	obj := jsonOut(t, &out)
	if obj["cmd"] != "data" || obj["ok"] != true || obj["dir"] != "/s/appdata" {
		t.Fatalf("%v", obj)
	}
	out.Reset()
	c = memberCall(t, "data", `{"action":"list"}`, principal.RoleMember, "alice", &out, wire.OutputHuman)
	if _, err := h.Handle(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), "@alice") || !strings.Contains(out.String(), "com.a.b") || !strings.Contains(out.String(), "2.5 MB") ||
		!strings.Contains(out.String(), "Erase one: frostline data clear NAME") {
		t.Fatalf("%q", out.String())
	}
}

func TestDataClearHandsAnAdminsForceToTheStepAndAnswersABusyApp(t *testing.T) {
	t.Parallel()
	rec := &recorder{fail: map[string]error{"data": stepErr("busy", "com.a.b is running on device alice; end it first (frostline down)", nil)}}
	h := &Data{Reads: readsWith(rec)}
	var out statusOut
	c := memberCall(t, "data", `{"action":"clear","target":"Demo","force":true}`, principal.RoleMember, "root", &out, wire.OutputJSON)
	reply, err := h.Handle(t.Context(), c)
	if err != nil || reply.Code != 4 || reply.Err == nil || reply.Err.Code != wire.CodeBusy {
		t.Fatalf("%+v %v", reply, err)
	}
	if len(rec.got) != 1 || !rec.got[0].target.Force || rec.got[0].flags[1] != `["--force","clear","Demo"]` {
		t.Fatalf("%+v", rec.got)
	}
	if obj := jsonOut(t, &out); obj["error"] != "busy" || obj["cmd"] != "data" {
		t.Fatalf("%v", obj)
	}
}

func TestSnapshotRefusesNamesAndAppsThatCouldReachAPath(t *testing.T) {
	t.Parallel()
	for _, args := range []string{
		`{"action":"rm","snapshot_name":"../other"}`,
		`{"action":"rm","snapshot_name":"a/b"}`,
		`{"action":"save","snapshot_name":".hidden","snapshot_app":"Demo"}`,
		`{"action":"save","snapshot_name":"` + strings.Repeat("a", 65) + `","snapshot_app":"Demo"}`,
		`{"action":"save","snapshot_name":"ok","snapshot_app":"/etc/passwd"}`,
		`{"action":"save","snapshot_name":"ok","snapshot_app":"../App.app"}`,
	} {
		rec := &recorder{}
		h := &Snapshot{Reads: readsWith(rec)}
		var out statusOut
		c := memberCall(t, "snapshot", args, principal.RoleMember, "alice", &out, wire.OutputJSON)
		reply, err := h.Handle(t.Context(), c)
		if err != nil || reply.Code != 2 || len(rec.got) != 0 {
			t.Fatalf("%s: %+v %v, asked %d", args, reply, err, len(rec.got))
		}
	}
}

func TestSnapshotAsksTheStepAsTheCallerAndSaysWhatItDid(t *testing.T) {
	t.Parallel()
	rec := &recorder{answers: map[string]map[string]json.RawMessage{"snapshot": rawObject(t,
		`{"ok":true,"action":"list","snapshots":[{"name":"fresh","bundle_id":"com.a.b","bytes":1000000,"saved_at":"t"}],"count":1,"next":"frostline snapshot rm NAME   (frees one)"}`)}}
	h := &Snapshot{Reads: readsWith(rec)}
	var out statusOut
	c := memberCall(t, "snapshot", `{"action":"list"}`, principal.RoleMember, "alice", &out, wire.OutputHuman)
	if reply, err := h.Handle(t.Context(), c); err != nil || reply.Code != 0 {
		t.Fatalf("%+v %v", reply, err)
	}
	if len(rec.got) != 1 || rec.got[0].phase != "snapshot" || rec.got[0].target.Account != "alice" || !strings.Contains(out.String(), "fresh") {
		t.Fatalf("%+v %q", rec.got, out.String())
	}
	rec.answers["snapshot"] = rawObject(t, `{"ok":true,"action":"restore","snapshot":"fresh","bundle_id":"com.a.b","device":"@alice"}`)
	out.Reset()
	c = memberCall(t, "snapshot", `{"action":"restore","snapshot_name":"fresh"}`, principal.RoleMember, "alice", &out, wire.OutputHuman)
	if _, err := h.Handle(t.Context(), c); err != nil || !strings.Contains(out.String(), "Restored snapshot fresh into com.a.b on device @alice") {
		t.Fatalf("%v %q", err, out.String())
	}
}

func hostAnswer(t *testing.T, status string) map[string]json.RawMessage {
	t.Helper()
	return rawObject(t, `{"ok":`+fmt.Sprint(status != "fail")+`,"mode":"host","status":"`+status+`","checks":[{"name":"arch","status":"ok","saw":"aarch64","fix":null},`+
		`{"name":"kit","status":"`+status+`","saw":"a kit","fix":"do x"}]}`)
}

func TestDoctorChecksTheMachineForTheMemberAndExitsOneWhenItFails(t *testing.T) {
	t.Parallel()
	rec := &recorder{answers: map[string]map[string]json.RawMessage{"doctor": hostAnswer(t, "fail")}}
	h := &Doctor{Reads: readsWith(rec)}
	var out statusOut
	c := memberCall(t, "doctor", `{"host":true}`, principal.RoleMember, "alice", &out, wire.OutputJSON)
	c.RunOwnerOnly = true
	reply, err := h.Handle(t.Context(), c)
	if err != nil || reply.Code != 1 || reply.Err == nil {
		t.Fatalf("%+v %v", reply, err)
	}
	if len(rec.got) != 1 || rec.got[0].phase != "doctor" || rec.got[0].target.Account != "alice" || !rec.got[0].target.RunOwnerOnly {
		t.Fatalf("%+v", rec.got)
	}
	if obj := jsonOut(t, &out); obj["status"] != "fail" || obj["mode"] != "host" || obj["cmd"] != "doctor" {
		t.Fatalf("%v", obj)
	}
	out.Reset()
	c = memberCall(t, "doctor", `{"host":true}`, principal.RoleMember, "alice", &out, wire.OutputHuman)
	if _, err := h.Handle(t.Context(), c); err != nil || !strings.Contains(out.String(), "Fix the items marked") || !strings.Contains(out.String(), "do x") {
		t.Fatalf("%v %q", err, out.String())
	}
}

func TestSnapshotOfTheThreadsTakesNoOutPath(t *testing.T) {
	t.Parallel()
	rec := &recorder{}
	h := &Snapshot{Reads: readsWith(rec)}
	var out statusOut
	reply, err := h.Handle(t.Context(), memberCall(t, "snapshot", `{"out":"/home/bob/x"}`, principal.RoleMember, "alice", &out, wire.OutputJSON))
	if err != nil || reply.Code != 2 || len(rec.got) != 0 || jsonOut(t, &out)["error"] != "usage" {
		t.Fatalf("%+v %v %d %q", reply, err, len(rec.got), out.String())
	}
}

func TestDoctorAsTheServiceReadsTheMachineAndExplainsARun(t *testing.T) {
	t.Parallel()
	rec := &recorder{answers: map[string]map[string]json.RawMessage{"doctor": hostAnswer(t, "warn")}}
	h := &Doctor{Reads: readsWith(rec)}
	var out statusOut
	c := memberCall(t, "doctor", `{}`, principal.RoleService, "", &out, wire.OutputHuman)
	reply, err := h.Handle(t.Context(), c)
	if err != nil || reply.Code != 0 || len(rec.got) != 1 || !strings.Contains(out.String(), "Ready, with the warnings above.") {
		t.Fatalf("%+v %v %d %q", reply, err, len(rec.got), out.String())
	}
	rec.answers["doctor"] = rawObject(t, `{"tool":"frostline-doctor","runs":[{"outcome":"crashed","findings":[{"title":"the app aborted"}],"limits_hit":["frames cap"],"report":"/r/doctor.md"}],`+
		`"run_dir":"/runs/r1","disk":[{"what":"state tmp","path":"/s/tmp","free_gb":3.5,"inodes_free_pct":90}],"_exit":1}`)
	out.Reset()
	reply, err = h.Handle(t.Context(), memberCall(t, "doctor", `{"run":"r1"}`, principal.RoleService, "", &out, wire.OutputHuman))
	got := out.String()
	if err != nil || reply.Code != 1 || !strings.Contains(got, "Launch r1: crashed") || !strings.Contains(got, "· the app aborted") ||
		!strings.Contains(got, "Disk    state tmp /s/tmp: 3.50 GB free, 90% of inodes") || !strings.Contains(got, "Report  /r/doctor.md") {
		t.Fatalf("%+v %v %q", reply, err, got)
	}
}

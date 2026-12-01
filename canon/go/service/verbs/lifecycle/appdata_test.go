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

package lifecycleverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/service"
)

// asked is one question the verb asked of the device runtime, and as whom.
type asked struct {
	query  ports.DoctorQuery
	phase  string
	target ports.RunAs
}

// recorder answers the doctor from a table and remembers what it was asked: a ports.Reader that serves only that question.
type recorder struct {
	stepReader
	answers map[string]map[string]json.RawMessage
	fail    map[string]error
	got     []asked
}

func (r *recorder) Doctor(_ context.Context, t ports.RunAs, q *ports.DoctorQuery) (ports.Report, error) {
	r.got = append(r.got, asked{target: t, phase: "doctor", query: *q})
	if err := r.fail["doctor"]; err != nil {
		return nil, err
	}
	return r.answers["doctor"], nil
}

func readsWith(r ports.Reader) Reads {
	return Reads{State: r, Now: time.Now}
}

func memberCall(t *testing.T, verb, args, account string, out *statusOut, output wire.OutputMode) *service.Request {
	t.Helper()
	return &service.Request{Caller: service.Caller{Principal: principal.Principal{Account: account}}, Args: decoded(t, verb, args), Stdout: out, Stderr: &statusOut{}, Output: output}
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
	c := memberCall(t, "doctor", `{}`, "alice", &out, wire.OutputJSON)
	c.RunOwnerOnly = true
	reply, err := h.Handle(t.Context(), c)
	if err != nil || reply.Code != 1 || reply.Err == nil {
		t.Fatalf("%+v %v", reply, err)
	}
	if len(rec.got) != 1 || rec.got[0].phase != "doctor" || !rec.got[0].target.RunOwnerOnly {
		t.Fatalf("%+v", rec.got)
	}
	if obj := jsonOut(t, &out); obj["status"] != "fail" || obj["mode"] != "host" || obj["cmd"] != "doctor" {
		t.Fatalf("%v", obj)
	}
	out.Reset()
	c = memberCall(t, "doctor", `{}`, "alice", &out, wire.OutputHuman)
	if _, err := h.Handle(t.Context(), c); err != nil || !strings.Contains(out.String(), "Fix the items marked") || !strings.Contains(out.String(), "do x") {
		t.Fatalf("%v %q", err, out.String())
	}
}

func TestDoctorAsTheServiceReadsTheMachine(t *testing.T) {
	t.Parallel()
	rec := &recorder{answers: map[string]map[string]json.RawMessage{"doctor": hostAnswer(t, "warn")}}
	h := &Doctor{Reads: readsWith(rec)}
	var out statusOut
	c := memberCall(t, "doctor", `{}`, "", &out, wire.OutputHuman)
	reply, err := h.Handle(t.Context(), c)
	if err != nil || reply.Code != 0 || len(rec.got) != 1 || !strings.Contains(out.String(), "Ready, with the warnings above.") {
		t.Fatalf("%+v %v %d %q", reply, err, len(rec.got), out.String())
	}
}

// BUG-kit-swap-bgcache-core: doctor names the runtime's own work that is up, beside the machine's own checks.
func TestDoctorNamesTheBackgroundWork(t *testing.T) {
	rec := &recorder{answers: map[string]map[string]json.RawMessage{"doctor": hostAnswer(t, "ok")}}
	reads := psReads(t, map[string]string{"bgcache": `{"id":"bgcache-1","device":"bgcache","state":"ready","prefix":"/s/dn-aaaaaa/p",` +
		`"t_up":1000,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5}`})
	reads.State, reads.BgFrozen = rec, func() *lifecycle.BgPause { return nil }
	h := &Doctor{Reads: reads}
	var out statusOut
	if _, err := h.Handle(t.Context(), memberCall(t, "doctor", `{}`, "alice", &out, wire.OutputJSON)); err != nil {
		t.Fatal(err)
	}
	obj := jsonOut(t, &out)
	if bg, _ := obj["background"].([]any); len(bg) != 1 {
		t.Fatalf("%v", obj)
	}
}

// doctor carries ps's leftover processes as a host check (SURFACE-V2 2b, 2d): a warning row, and the fields ps had.
func TestDoctorNamesTheLeftoverProcesses(t *testing.T) {
	rec := &recorder{answers: map[string]map[string]json.RawMessage{"doctor": hostAnswer(t, "ok")}}
	reads := psReads(t, nil)
	reads.State = rec
	h := &Doctor{Reads: reads}
	var out statusOut
	if _, err := h.Handle(t.Context(), memberCall(t, "doctor", `{}`, "alice", &out, wire.OutputJSON)); err != nil {
		t.Fatal(err)
	}
	obj := jsonOut(t, &out)
	left, _ := obj["leftover"].([]any)
	if obj["status"] != "warn" || obj["clean"] != false || len(left) != 2 {
		t.Fatalf("%v", obj)
	}
	var found bool
	checks, _ := obj["checks"].([]any)
	for _, check := range checks {
		row, _ := check.(map[string]any)
		found = found || row["name"] == "leftover processes" && row["status"] == "warn" && strings.Contains(fmt.Sprint(row["fix"]), "kill")
	}
	if !found {
		t.Fatalf("no leftover row in %v", obj["checks"])
	}
	reads.Procs = func(context.Context, lifecycle.ProcScope) ([]lifecycle.DeviceProc, error) { return nil, nil }
	out.Reset()
	if _, err := (&Doctor{Reads: reads}).Handle(t.Context(), memberCall(t, "doctor", `{}`, "alice", &out, wire.OutputJSON)); err != nil {
		t.Fatal(err)
	}
	if obj = jsonOut(t, &out); obj["status"] != "ok" || obj["clean"] != true || obj["leftover"] != nil {
		t.Fatalf("a clean box: %v", obj)
	}
}

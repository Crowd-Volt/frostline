package lifecycleverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"io/fs"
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

// root 12-13 F6: doctor shows the warm pool's decision the caller's next down would make, with its source, without a down: the
// same decider (Reads.Pool is hostfacts Stopper.PoolDecision) on this call's environment. An unusable policy is a warning.
func TestDoctorShowsThePoolDecisionAndItsSource(t *testing.T) {
	for name, c := range map[string]struct {
		saw, status string
		cfg         lifecycle.PoolDecision
	}{
		"on":       {cfg: lifecycle.PoolDecision{Size: 1, IdleMin: 10, From: "/etc/frostline/pool/warm-pool"}, saw: "1 standby(s), 10 min idle (from /etc/frostline/pool/warm-pool)", status: "ok"},
		"off":      {cfg: lifecycle.PoolDecision{IdleMin: 10, From: "FROSTLINE_WARM_POOL"}, saw: "off (from FROSTLINE_WARM_POOL)", status: "ok"},
		"unusable": {cfg: lifecycle.PoolDecision{IdleMin: 10, From: "/etc/frostline/pool/warm-pool", Error: "unusable 'x'"}, saw: "off: unusable 'x'", status: "warn"},
	} {
		t.Run(name, func(t *testing.T) {
			rec := &recorder{answers: map[string]map[string]json.RawMessage{"doctor": hostAnswer(t, "ok")}}
			reads := psReads(t, nil)
			reads.State, reads.Procs = rec, nil
			var asked map[string]string
			reads.Pool = func(env map[string]string) lifecycle.PoolDecision { asked = env; return c.cfg }
			var out statusOut
			call := memberCall(t, "doctor", `{}`, "alice", &out, wire.OutputJSON)
			call.Env = map[string]string{"FROSTLINE_WARM_POOL": "0"}
			if _, err := (&Doctor{Reads: reads}).Handle(t.Context(), call); err != nil {
				t.Fatal(err)
			}
			obj := jsonOut(t, &out)
			if asked["FROSTLINE_WARM_POOL"] != "0" {
				t.Errorf("the decider was not given the call's environment: %v", asked)
			}
			pool, _ := obj["warm_pool"].(map[string]any)
			if pool["from"] != c.cfg.From || obj["status"] != c.status {
				t.Fatalf("%v", obj)
			}
			var row map[string]any
			checks, _ := obj["checks"].([]any)
			for _, check := range checks {
				if r, _ := check.(map[string]any); r["name"] == "warm pool" {
					row = r
				}
			}
			if row == nil || row["saw"] != c.saw || row["status"] != c.status {
				t.Fatalf("row %v in %v", row, obj["checks"])
			}
		})
	}
}

// poolStopper is a stop tail with the warm pool's decider (hostfacts Stopper.PoolDecision).
type poolStopper struct {
	ports.Stopper
	d lifecycle.PoolDecision
}

func (p poolStopper) PoolDecision(map[string]string) lifecycle.PoolDecision { return p.d }

// The family's doctor asks the down's own stop tail for the decision: one decider, wired once.
func TestTheFamilysDoctorAsksTheStopTailsDecider(t *testing.T) {
	rec := &recorder{answers: map[string]map[string]json.RawMessage{"doctor": hostAnswer(t, "ok")}}
	d := lifecycle.PoolDecision{Size: 2, IdleMin: 5, From: "/etc/frostline/pool/warm-pool"}
	fam := (&Deps{Reads: &Reads{}, Store: &fakeStore{}, Down: &Down{Stopper: poolStopper{d: d}}, Lent: &service.Lent{},
		Host: &RuntimeReads{State: rec}, Record: &Record{}}).Family()
	for _, v := range fam.Verbs {
		if v.Name != "doctor" {
			continue
		}
		var out statusOut
		if _, err := v.Handle(t.Context(), memberCall(t, "doctor", `{}`, "alice", &out, wire.OutputJSON)); err != nil {
			t.Fatal(err)
		}
		if pool, _ := jsonOut(t, &out)["warm_pool"].(map[string]any); pool["size"] != 2.0 || pool["from"] != d.From {
			t.Fatalf("%v", jsonOut(t, &out))
		}
		return
	}
	t.Fatal("no doctor verb")
}

type dueStopper struct {
	ports.Stopper
	asked *int
}

func (s dueStopper) StartDue(context.Context) { *s.asked++ }

// The core looks for recordings that are due on the host's own tick: the family hands it the stop tail that starts them.
func TestTheHostsTickStartsTheRecordingsThatAreDue(t *testing.T) {
	asked := 0
	reads := &Reads{atStart: func(ctx context.Context, each func(context.Context)) { each(ctx); each(ctx) }}
	(&Deps{Reads: reads, Store: &fakeStore{}, Down: &Down{Stopper: dueStopper{asked: &asked}}, Lent: &service.Lent{},
		Host: &RuntimeReads{}, Record: &Record{}}).Family().Start(t.Context())
	if asked != 2 {
		t.Fatalf("asked %d times in 2 ticks", asked)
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
		found = found || row["name"] == "leftover processes" && row["status"] == "warn" && strings.HasSuffix(fmt.Sprint(row["fix"]), "by its exact PID (3, 7, 8)")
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

type doctorKit map[string]string

func (k doctorKit) ReadKitFile(_ context.Context, name string) ([]byte, error) {
	if v, ok := k[name]; ok {
		return []byte(v), nil
	}
	return nil, fs.ErrNotExist
}

// a contributor's kit (seal.py seal --not-a-release) says so in doctor, as in version: a warning row and the mark.
func TestDoctorSaysAContributorKitIsNotARelease(t *testing.T) {
	t.Parallel()
	const mark = "not a release series, built from c0ffee"
	version := `{"format":"4.12.0","release":null,"content_sha256":"` + strings.Repeat("a", 64) + `"`
	for _, kit := range []doctorKit{{"stack/KIT-VERSION.json": version + `,"not_a_release":"` + mark + `"}`}, {"stack/KIT-VERSION.json": version + `}`}} {
		marked := strings.Contains(kit["stack/KIT-VERSION.json"], mark)
		rec := &recorder{answers: map[string]map[string]json.RawMessage{"doctor": hostAnswer(t, "ok")}}
		h := &Doctor{Reads: readsWith(rec), Kit: kit}
		var out statusOut
		if _, err := h.Handle(t.Context(), memberCall(t, "doctor", `{}`, "alice", &out, wire.OutputJSON)); err != nil {
			t.Fatal(err)
		}
		obj := jsonOut(t, &out)
		if got := obj["not_a_release"] == mark && obj["status"] == "warn"; got != marked {
			t.Fatalf("marked=%v: %v", marked, obj)
		}
		out.Reset()
		if _, err := h.Handle(t.Context(), memberCall(t, "doctor", `{}`, "alice", &out, wire.OutputHuman)); err != nil {
			t.Fatal(err)
		}
		if strings.Contains(out.String(), "NOT A RELEASE: "+mark) != marked {
			t.Fatalf("marked=%v: %q", marked, out.String())
		}
	}
}

// a kit whose metadata cannot be read is not known to be a release: doctor says so (a warning row), never nothing; a public
// core's release seal gets an ok row naming the release and its claim as a person reads it (render.ClaimShown).
func TestDoctorNamesAnUnreadableKitAndAReleaseClaim(t *testing.T) {
	t.Parallel()
	const claim = "release claim, not verified against a published digest"
	digest := `"content_sha256":"` + strings.Repeat("a", 64) + `"`
	released := `{"format":"4.12.0","release":"canon4.38.37",` + digest + `,"release_claim":"` + claim + `"}`
	for _, c := range []struct {
		kit         doctorKit
		status, saw string
	}{
		{doctorKit{}, "warn", "kit metadata unreadable, so not known to be a release"},
		{doctorKit{"stack/KIT-VERSION.json": `{not json`}, "warn", "kit metadata unreadable, so not known to be a release"},
		{doctorKit{"stack/KIT-VERSION.json": `{"format":"4.12.0","release":"canon4.38.37",` + digest + `,"not_a_release":""}`}, "warn", "NOT A RELEASE: "},
		{doctorKit{"stack/KIT-VERSION.json": released, "stack/KIT-RELEASE.json": `{"release":"canon4.38.37","release_claim":"` + claim + `"}`}, "ok", "canon4.38.37: the kit's own release label, not checked by this command; get.sh checks a release download's signature before it installs"},
		// the mark inside the content wins over KIT-VERSION.json, and the key's presence is the mark (null included)
		{doctorKit{"stack/KIT-VERSION.json": released, "stack/KIT-RELEASE.json": `{"release":null,"not_a_release":null}`}, "warn", "NOT A RELEASE: "},
		{doctorKit{"stack/KIT-VERSION.json": released, "stack/KIT-RELEASE.json": `{"release":"canon4.38.36"}`}, "warn", "NOT A RELEASE: "},
		{doctorKit{"stack/KIT-VERSION.json": released, "stack/KIT-RELEASE.json": `{not json`}, "warn", "NOT A RELEASE: "},
		{doctorKit{"stack/KIT-VERSION.json": released}, "warn", "no release mark in its content"},
	} {
		rec := &recorder{answers: map[string]map[string]json.RawMessage{"doctor": hostAnswer(t, "ok")}}
		h := &Doctor{Reads: readsWith(rec), Kit: c.kit}
		var out statusOut
		if _, err := h.Handle(t.Context(), memberCall(t, "doctor", `{}`, "alice", &out, wire.OutputJSON)); err != nil {
			t.Fatal(err)
		}
		obj := jsonOut(t, &out)
		var row map[string]any
		checks, _ := obj["checks"].([]any)
		for _, check := range checks {
			if m, _ := check.(map[string]any); m["name"] == "release" {
				row = m
			}
		}
		if row == nil || row["status"] != c.status || !strings.Contains(fmt.Sprint(row["saw"]), c.saw) || obj["status"] != c.status {
			t.Fatalf("%v: %v", c.kit, obj)
		}
	}
}

// #2871 + #2866 in one doctor: the warm pool row and the release row both show, and either one's warning makes the whole report
// warn; a release kit's ok row never clears a pool warning, and an ok pool never clears a contributor kit's warning.
func TestDoctorShowsThePoolAndTheReleaseTogether(t *testing.T) {
	t.Parallel()
	const claim = "release claim, not verified against a published digest"
	digest := `"content_sha256":"` + strings.Repeat("a", 64) + `"`
	release := doctorKit{"stack/KIT-VERSION.json": `{"format":"4.12.0","release":"canon4.38.39",` + digest + `,"release_claim":"` + claim + `"}`,
		"stack/KIT-RELEASE.json": `{"release":"canon4.38.39","release_claim":"` + claim + `"}`}
	contributor := doctorKit{"stack/KIT-VERSION.json": `{"format":"4.12.0","release":null,` + digest + `,"not_a_release":"built from c0ffee"}`}
	poolOK := lifecycle.PoolDecision{Size: 1, IdleMin: 10, From: "/etc/frostline/pool/warm-pool"}
	poolBad := lifecycle.PoolDecision{IdleMin: 10, From: "/etc/frostline/pool/warm-pool", Error: "unusable 'x'"}
	for name, c := range map[string]struct {
		kit                      doctorKit
		status, poolRow, release string
		pool                     lifecycle.PoolDecision
	}{
		"both ok":                {release, "ok", "ok", "ok", poolOK},
		"pool warns, release ok": {release, "warn", "warn", "ok", poolBad},
		"pool ok, not a release": {contributor, "warn", "ok", "warn", poolOK},
		"both warn":              {contributor, "warn", "warn", "warn", poolBad},
	} {
		t.Run(name, func(t *testing.T) {
			rec := &recorder{answers: map[string]map[string]json.RawMessage{"doctor": hostAnswer(t, "ok")}}
			reads := readsWith(rec)
			reads.Pool = func(map[string]string) lifecycle.PoolDecision { return c.pool }
			var out statusOut
			if _, err := (&Doctor{Reads: reads, Kit: c.kit}).Handle(t.Context(), memberCall(t, "doctor", `{}`, "alice", &out, wire.OutputJSON)); err != nil {
				t.Fatal(err)
			}
			obj := jsonOut(t, &out)
			rows := map[string]string{}
			checks, _ := obj["checks"].([]any)
			for _, check := range checks {
				if m, _ := check.(map[string]any); m["name"] == "warm pool" || m["name"] == "release" {
					rows[fmt.Sprint(m["name"])] = fmt.Sprint(m["status"])
				}
			}
			if obj["status"] != c.status || rows["warm pool"] != c.poolRow || rows["release"] != c.release || obj["warm_pool"] == nil {
				t.Fatalf("rows %v: %v", rows, obj)
			}
		})
	}
}

// doctor says that the last install did not finish, and what finishes it; an install that came to its end adds no row.
func TestDoctorSaysThatTheLastInstallDidNotFinish(t *testing.T) {
	t.Parallel()
	for _, said := range []string{"the last install of a kit did not finish", ""} {
		reads := readsWith(&recorder{answers: map[string]map[string]json.RawMessage{"doctor": hostAnswer(t, "ok")}})
		reads.CutInstall = func() (string, string) { return said, "run it again" }
		var out statusOut
		if _, err := (&Doctor{Reads: reads}).Handle(t.Context(), memberCall(t, "doctor", `{}`, "alice", &out, wire.OutputJSON)); err != nil {
			t.Fatal(err)
		}
		obj := jsonOut(t, &out)
		row := doctorRow(obj, "last install")
		if said == "" && (row != nil || obj["status"] != "ok") {
			t.Fatalf("an install that came to its end: %v %v", row, obj["status"])
		}
		if said != "" && (row == nil || row["status"] != "warn" || row["saw"] != said || row["fix"] != "run it again" || obj["status"] != "warn") {
			t.Fatalf("one that was cut off: %v %v", row, obj["status"])
		}
	}
}

// doctor warns when this account's serve listens on an address a cloud VM's public address can be NATed to, and adds no row for
// loopback or the tailnet.
func TestDoctorWarnsAboutTheServesListenAddress(t *testing.T) {
	t.Parallel()
	const warning = "serve listens on the private address 10.1.2.3: on a cloud VM a private address can be reachable"
	for _, said := range []string{warning, ""} {
		rec := &recorder{answers: map[string]map[string]json.RawMessage{"doctor": hostAnswer(t, "ok")}}
		reads := readsWith(rec)
		reads.ServeWarning = func() string { return said }
		h := &Doctor{Reads: reads}
		var out statusOut
		if _, err := h.Handle(t.Context(), memberCall(t, "doctor", `{}`, "alice", &out, wire.OutputJSON)); err != nil {
			t.Fatal(err)
		}
		obj := jsonOut(t, &out)
		row := doctorRow(obj, "serve address")
		switch {
		case said == "" && (row != nil || obj["status"] != "ok"):
			t.Fatalf("loopback: row %v status %v", row, obj["status"])
		case said != "" && (row == nil || row["status"] != "warn" || row["saw"] != warning || obj["status"] != "warn"):
			t.Fatalf("a private address: row %v status %v", row, obj["status"])
		}
		out.Reset()
		if _, err := h.Handle(t.Context(), memberCall(t, "doctor", `{}`, "alice", &out, wire.OutputHuman)); err != nil {
			t.Fatal(err)
		}
		if strings.Contains(out.String(), warning) != (said != "") {
			t.Fatalf("human doctor, warning %q: %q", said, out.String())
		}
	}
}

// doctorRow is the check named name in a doctor answer, or nil.
func doctorRow(obj map[string]any, name string) map[string]any {
	checks, _ := obj["checks"].([]any)
	for _, c := range checks {
		if row, ok := c.(map[string]any); ok && row["name"] == name {
			return row
		}
	}
	return nil
}

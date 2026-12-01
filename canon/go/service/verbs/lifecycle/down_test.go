package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
)

// downHarness is a host with session records, a stopper that records every step and a supervisor that ends when it is waited
// for. log is the one order every effect lands in: the steps of the stopper, the store's writes, the wait.
type downHarness struct {
	t        *testing.T
	claimErr error
	docs     map[string]string
	stopper  *fakeStopper
	proc     string
	log      []string
	words    []ports.StopSpec
	asked    []string
	claimed  []string // the device each claim was for
	sent     []string // the documents merged into a record, as sent
	claims   int
	exitGone bool
	gone     bool
}

const (
	liveDoc  = `{"id":"s1","device":"d1","state":"ready","prefix":"/s/dn-aaaaaa/p","t_up":1000,"supervisor_pid":4242,"supervisor_t":1099.5}`
	bootDoc  = `{"id":"s1","device":"d1","state":"launching","t_up":1099,"supervisor_pid":4242,"supervisor_t":1099.5}`
	endedDoc = `{"id":"s1","device":"d1","state":"ended","ended":1050,"t_up":1000,"supervisor_pid":4242,"supervisor_t":1000}`
)

func newDown(t *testing.T, docs map[string]string) *downHarness {
	t.Helper()
	h := &downHarness{t: t, docs: docs, exitGone: true, proc: t.TempDir()}
	for pid, sid := range map[string]string{"4242": "s1", "4343": "s2"} { // a supervisor is alive while its command line is there
		if err := os.MkdirAll(filepath.Join(h.proc, pid), 0o700); err != nil {
			t.Fatal(err)
		}
		line := "python\x00frostline.py\x00_supervise\x00" + sid + "\x00"
		if err := os.WriteFile(filepath.Join(h.proc, pid, "cmdline"), []byte(line), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	h.stopper = &fakeStopper{h: h, begin: ports.StopBegin{}, finish: ans(map[string]any{"ok": true, "session": "s1", "state": "ended", "down_s": 2.5, "leftover": []any{}})}
	return h
}

func (h *downHarness) Get(_ context.Context, key string) ([]byte, bool, error) {
	doc, ok := h.docs[key]
	return []byte(doc), ok, nil
}

func (h *downHarness) Merge(_ context.Context, key string, doc []byte, fields []string, expect map[string]json.RawMessage) (bool, error) {
	h.sent = append(h.sent, string(doc))
	stored, patch := map[string]json.RawMessage{}, map[string]json.RawMessage{}
	if err := json.Unmarshal([]byte(h.docs[key]), &stored); err != nil || json.Unmarshal(doc, &patch) != nil {
		return false, errors.New("bad record")
	}
	// the store's rule (sqlite MergeSession): a merge applies only to the record whose id the document carries; expect fields must
	// hold; a field the document lacks is not written; stop_by is written only while the record has none
	if !sameJSON(stored["id"], patch["id"]) {
		return false, nil
	}
	for k, want := range expect {
		if !sameJSON(stored[k], want) {
			return false, nil
		}
	}
	for _, f := range fields {
		v, ok := patch[f]
		if !ok || (f == "stop_by" && !isJSONNull(stored[f])) {
			continue
		}
		stored[f] = v
	}
	merged, err := json.Marshal(stored)
	if err != nil {
		return false, err
	}
	h.docs[key] = string(merged)
	h.log = append(h.log, "merge:"+strings.Join(fields, ","))
	return true, nil
}

func (h *downHarness) down() *Down {
	reads := Reads{
		Facts: teamFacts{},
		Sessions: func(context.Context) (map[string]json.RawMessage, error) {
			out := map[string]json.RawMessage{}
			for k, v := range h.docs {
				out[k] = json.RawMessage(v)
			}
			return out, nil
		},
		Owners: func(context.Context) (map[string]string, error) {
			return map[string]string{"alice": "alice", "bob": "bob"}, nil
		},
		RunOwners: func(context.Context) (map[string]string, error) { return map[string]string{}, nil },
		Judge:     func() service.Judge { return service.Judge{Procfs: h.proc, Now: time.Unix(1100, 0)} },
		Now:       func() time.Time { return time.Unix(1100, 0) },
	}
	return &Down{Reads: reads, Stopper: h.stopper, Sessions: h,
		Claim: func(_ context.Context, device string, _ time.Duration) (func(), error) {
			h.claims++
			h.claimed = append(h.claimed, device)
			h.log = append(h.log, "claim")
			return func() { h.log = append(h.log, "unclaim") }, h.claimErr
		},
		Exit: func(_ context.Context, pid int, _ time.Duration) (bool, error) {
			h.log = append(h.log, fmt.Sprintf("exit:%d", pid))
			h.gone = h.exitGone
			if h.exitGone {
				_ = os.RemoveAll(filepath.Join(h.proc, strconv.Itoa(pid)))
			}
			return h.exitGone, nil
		}}
}

type fakeStopper struct {
	h          *downHarness
	err        map[string]error
	reap       ports.Teardown
	finish     ports.Teardown
	begin      ports.StopBegin
	withdraw   json.RawMessage
	finished   []ports.StopFinish
	finishSIDs []string
	targets    []ports.RunAs
	ask        ports.StopAsk
	allEnded   ports.AllEnded
}

func (f *fakeStopper) step(name string, t ports.RunAs, w *ports.StopSpec) error {
	f.h.log = append(f.h.log, name)
	f.targets = append(f.targets, t)
	if w != nil {
		f.h.words = append(f.h.words, *w)
	}
	return f.err[name]
}

func (f *fakeStopper) Begin(_ context.Context, t ports.RunAs, w ports.StopSpec) (ports.StopBegin, error) {
	return f.begin, f.step("begin", t, &w)
}
func (f *fakeStopper) Refuse(_ context.Context, t ports.RunAs, w ports.StopSpec, message string) error {
	f.h.asked = append(f.h.asked, message)
	return f.step("refuse", t, &w)
}
func (f *fakeStopper) Ask(_ context.Context, t ports.RunAs, w ports.StopSpec, sid string) (ports.StopAsk, error) {
	f.h.asked = append(f.h.asked, sid)
	ask := f.ask
	if ask.By == nil && !ask.Changed {
		ask.By = json.RawMessage(`{"why":"test"}`)
	}
	return ask, f.step("ask", t, &w)
}
func (f *fakeStopper) Reap(_ context.Context, t ports.RunAs, w ports.StopSpec, _ string) (ports.Teardown, error) {
	return f.reap, f.step("reap", t, &w)
}
func (f *fakeStopper) Finish(_ context.Context, t ports.RunAs, w ports.StopSpec, sid string, in *ports.StopFinish) (ports.Teardown, error) {
	f.finished = append(f.finished, *in)
	f.finishSIDs = append(f.finishSIDs, sid)
	return copyAnswer(f.finish), f.step("finish", t, &w)
}
func (f *fakeStopper) End(_ context.Context, t ports.RunAs) error { return f.step("end", t, nil) }
func (f *fakeStopper) AllBegin(_ context.Context, t ports.RunAs) (json.RawMessage, error) {
	return f.withdraw, f.step("all-begin", t, nil)
}
func (f *fakeStopper) AllEnd(_ context.Context, t ports.RunAs, _ ports.AllEnd) (ports.AllEnded, error) {
	return f.allEnded, f.step("all-end", t, nil)
}

func copyAnswer(a ports.Teardown) ports.Teardown {
	out := ports.Report{}
	for k, v := range a.Report {
		out[k] = v
	}
	a.Report = out
	return a
}

// ans is a stop's teardown as the runtime reports it: JSON values.
func ans(m map[string]any) ports.Teardown {
	doc, err := json.Marshal(m)
	if err != nil {
		panic(err)
	}
	return fake.TeardownOf(string(doc))
}

func downArgs(t *testing.T, raw string) service.Args {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.NativeDecoders(&cat)["down"](json.RawMessage(raw))
	if err != nil {
		t.Fatal(err)
	}
	return args
}

func (h *downHarness) call(p principal.Principal, device, raw string) (service.Reply, map[string]any) {
	h.t.Helper()
	var out bytes.Buffer
	c := &service.Request{Caller: service.Caller{Principal: p, Team: true}, Stdout: &out, Output: wire.OutputJSON, Args: downArgs(h.t, raw), Device: wire.DeviceID(device)}
	reply, err := h.down().Handle(h.t.Context(), c)
	if err != nil {
		h.t.Fatal(err)
	}
	var obj map[string]any
	if err := json.Unmarshal(bytes.TrimSpace(out.Bytes()), &obj); err != nil {
		h.t.Fatalf("the answer is not JSON: %q (%v)", out.String(), err)
	}
	return reply, obj
}

func text(obj map[string]any, key string) string {
	s, _ := obj[key].(string)
	return s
}

func (h *downHarness) wantLog(want ...string) {
	h.t.Helper()
	if !slices.Equal(h.log, want) {
		h.t.Fatalf("order of effects:\n got %q\nwant %q", h.log, want)
	}
}

func (h *downHarness) state(key string) string {
	var r struct {
		State string `json:"state"`
	}
	_ = json.Unmarshal([]byte(h.docs[key]), &r)
	return r.State
}

// Design 2.4 (a): the record of a session whose runner was killed is ended after its teardown, and the teardown (which
// releases the runner's mounts) runs before the record says ended: an `up` that replaces the record never meets a mount.
func TestAKilledRunnersSessionIsEndedAfterItsTeardown(t *testing.T) {
	h := newDown(t, map[string]string{"d1": liveDoc})
	reply, obj := h.call(member, "d1", `{"session":"s1","why":"team remove alice"}`)
	if reply.Err != nil || obj["ok"] != true || obj["state"] != "ended" {
		t.Fatalf("down: %+v %v", reply.Err, obj)
	}
	h.wantLog("begin", "ask", "merge:stop_by", "exit:4242", "finish", "merge:state,ended", "end")
	if h.state("d1") != "ended" {
		t.Fatalf("the record is %q", h.state("d1"))
	}
	if got := h.words[0]; got.Session != "s1" || got.Why != "team remove alice" || got.Timeout != 240 {
		t.Fatalf("words %+v", got)
	}
	if fin := h.stopper.finished[0]; fin.Started != 1100 || fin.Deadline != 1340 {
		t.Fatalf("finish %+v", fin)
	}
}

// Design 2.4 (b): `team remove` downs a member's device by its session, through the front, as the member: a device that is
// already down answers as stock, and the same words again change nothing (re-runnable).
func TestATeamRemoveDownIsRerunnable(t *testing.T) {
	h := newDown(t, map[string]string{"d1": liveDoc})
	h.stopper.reap = ans(map[string]any{"ok": true, "session": "s1", "state": "ended", "already": true, "leftover": []any{}, "reaped": []any{}})
	h.call(member, "d1", `{"session":"s1","why":"team remove alice"}`)
	h.log = nil
	reply, obj := h.call(member, "d1", `{"session":"s1","why":"team remove alice"}`)
	if reply.Err != nil || obj["already"] != true || obj["session"] != "s1" {
		t.Fatalf("second down: %+v %v", reply.Err, obj)
	}
	h.wantLog("begin", "reap", "end")
	if tgt := h.stopper.targets[len(h.stopper.targets)-1]; tgt.Device != "d1" || tgt.Account != "alice" {
		t.Fatalf("the step ran for %+v", tgt)
	}
}

// Design 2.4 (c): a down of an ended device answers as stock does: already, its leftover, what was reaped, the shutdown block.
func TestADownOfAnEndedDeviceAnswersAsStock(t *testing.T) {
	h := newDown(t, map[string]string{"d1": endedDoc})
	_ = os.RemoveAll(filepath.Join(h.proc, "4242")) // its supervisor is gone
	h.stopper.reap = ans(map[string]any{"ok": true, "session": "s1", "state": "ended", "already": true, "leftover": []any{}, "reaped": []any{float64(9)},
		"shutdown_resources": map[string]any{"cleanup_verified": true}, "teardown": "already-stopped"})
	reply, obj := h.call(member, "d1", `{}`)
	if reply.Err != nil || obj["already"] != true || obj["cmd"] != "down" || obj["teardown"] != "already-stopped" || obj["ms"] == nil {
		t.Fatalf("down: %+v %v", reply.Err, obj)
	}
	h.wantLog("begin", "reap", "end")
}

// Design 2.4 (d): a down during boot (launching, no prefix yet) stops the supervisor and still ends the record.
func TestADownDuringBootEndsTheRecord(t *testing.T) {
	h := newDown(t, map[string]string{"d1": bootDoc})
	reply, obj := h.call(member, "d1", `{}`)
	if reply.Err != nil || obj["ok"] != true {
		t.Fatalf("down: %+v %v", reply.Err, obj)
	}
	h.wantLog("begin", "ask", "merge:stop_by", "exit:4242", "finish", "merge:state,ended", "end")
	if h.state("d1") != "ended" {
		t.Fatalf("the record is %q", h.state("d1"))
	}
}

func TestADownMeantForAnotherSessionLeavesTheDeviceAlone(t *testing.T) {
	h := newDown(t, map[string]string{"d1": liveDoc})
	reply, obj := h.call(member, "d1", `{"session":"old"}`)
	if reply.Err != nil || obj["not_current"] != true || obj["current"] != "s1" || obj["teardown"] != "already-stopped" || obj["session"] != "old" ||
		obj["message"] != "session old is not on device d1 now (it runs session s1): nothing was stopped" {
		t.Fatalf("down: %+v %v", reply.Err, obj)
	}
	h.wantLog("begin", "refuse", "end")
	if h.state("d1") != "ready" {
		t.Fatal("the record changed")
	}
}

func TestADownWithNothingToStopIsNoSession(t *testing.T) {
	h := newDown(t, map[string]string{})
	reply, obj := h.call(member, "d1", `{}`)
	if reply.Code != 3 || obj["error"] != "no-session" || obj["ok"] != false {
		t.Fatalf("down: %+v %v", reply, obj)
	}
	if res, _ := obj["shutdown_resources"].(map[string]any); res["cleanup_verified"] != false {
		t.Fatalf("shutdown block %v", obj["shutdown_resources"])
	}
	h.wantLog("begin", "end")
}

func TestADownThatTheSupervisorOutlastsSaysTheStopGoesOn(t *testing.T) {
	h := newDown(t, map[string]string{"d1": liveDoc})
	h.exitGone = false
	reply, obj := h.call(member, "d1", `{"timeout":12}`)
	if reply.Code != 5 || obj["error"] != "timeout" || obj["stopping"] != true || obj["teardown"] != "partial" || obj["session"] != "s1" {
		t.Fatalf("down: %+v %v", reply, obj)
	}
	h.wantLog("begin", "ask", "merge:stop_by", "exit:4242", "end")
}

func TestAStandbyIsStoppedUnderItsClaimLockAndASupersededOneIsLeftAlone(t *testing.T) {
	standby := `{"id":"s1","device":"d1","state":"standby","standby":{"claimed_at":0},"t_up":1000,"supervisor_pid":4242,"supervisor_t":1099.5}`
	h := newDown(t, map[string]string{"d1": standby})
	if _, obj := h.call(member, "d1", `{"session":"s1","unclaimed":true}`); obj["ok"] != true {
		t.Fatalf("down: %v", obj)
	}
	h.wantLog("begin", "claim", "ask", "merge:stop_by", "unclaim", "exit:4242", "finish", "merge:state,ended", "end")
	if !slices.Equal(h.claimed, []string{"d1"}) { // REVIEW-1787 B2: the claim is the stopped device's own
		t.Fatalf("the claim was taken for %q", h.claimed)
	}

	busy := newDown(t, map[string]string{"d1": standby})
	busy.claimErr = ports.ErrClaimBusy
	reply, obj := busy.call(member, "d1", `{}`)
	if reply.Code != 4 || obj["error"] != "busy" || !strings.Contains(text(obj, "message"), "nothing was stopped") {
		t.Fatalf("busy: %+v %v", reply, obj)
	}
	if !strings.Contains(text(obj, "next"), "--device d1 down") {
		t.Fatalf("next %v", obj["next"])
	}
}

func TestADeviceThatRunsANewerSessionAfterTheWaitIsLeftAlone(t *testing.T) {
	h := newDown(t, map[string]string{"d1": liveDoc})
	h.stopper.finish = ans(map[string]any{"ok": true, "session": "s1", "state": "ended", "down_s": 1.0, "leftover": []any{}, "superseded_by": "s2"})
	h.stopper.ask = ports.StopAsk{By: json.RawMessage(`{"why":"x"}`)}
	d := h.down()
	d.Exit = func(context.Context, int, time.Duration) (bool, error) { // an `up` waiting on the device lock publishes its own session
		h.gone = true
		_ = os.RemoveAll(filepath.Join(h.proc, "4242"))
		h.docs["d1"] = `{"id":"s2","device":"d1","state":"launching","t_up":1101,"supervisor_pid":4343,"supervisor_t":1099.9}`
		return true, nil
	}
	var out bytes.Buffer
	reply, err := d.Handle(t.Context(), &service.Request{Caller: service.Caller{Principal: member, Team: true}, Stdout: &out, Output: wire.OutputJSON, Args: downArgs(t, `{}`), Device: "d1"})
	if err != nil || reply.Err != nil {
		t.Fatalf("down: %v %+v", err, reply.Err)
	}
	if got := h.stopper.finishSIDs; !slices.Equal(got, []string{"s1"}) { // the step is told the session meant; what it reads is its own
		t.Fatalf("finish was asked for %v", got)
	}
	if h.state("d1") != "launching" {
		t.Fatal("the newer session's record was changed")
	}
}

// The installer's form: the old kit's `--device bgcache down --session SID --why ...`. The runtime's own device is stopped by
// name, and the word of its session is kept.
func TestTheInstallersBgcacheFormIsServed(t *testing.T) {
	h := newDown(t, map[string]string{bgDevice: strings.Replace(liveDoc, `"d1"`, `"bgcache"`, 1)})
	svc := principal.Principal{Role: principal.RoleService}
	reply, obj := h.call(svc, bgDevice, `{"session":"s1","why":"upgrade: stop the old kit's cache build"}`)
	if reply.Err != nil || obj["ok"] != true {
		t.Fatalf("down: %+v %v", reply.Err, obj)
	}
	if tgt := h.stopper.targets[0]; tgt.Device != bgDevice || tgt.Account != "" {
		t.Fatalf("the step ran for %+v", tgt)
	}
	if h.words[0].Why != "upgrade: stop the old kit's cache build" || h.words[0].Session != "s1" {
		t.Fatalf("words %+v", h.words[0])
	}
}

func TestADownOfAnOverlayDoesNotStartTheBackgroundHold(t *testing.T) {
	h := newDown(t, map[string]string{"d1": liveDoc})
	h.stopper.begin.Overlay = true
	h.call(member, "d1", `{}`)
	if slices.Contains(h.log, "end") {
		t.Fatalf("log %q", h.log)
	}
}

func TestDownRefusesWhatItCannotMean(t *testing.T) {
	h := newDown(t, map[string]string{"d1": liveDoc})
	reply, obj := h.call(member, "d1", `{"all":true,"session":"s1"}`)
	if reply.Code != 2 || obj["error"] != "usage" || obj["next"] != "frostline down --help" || !strings.HasPrefix(text(obj, "message"), "down --all stops every device of yours") {
		t.Fatalf("all+session: %+v %v", reply, obj)
	}
	reply, obj = h.call(member, "d1", `{"started_before":-1}`)
	if reply.Code != 2 || !strings.HasPrefix(text(obj, "message"), "--started-before takes a time in seconds since 1970") {
		t.Fatalf("started_before: %+v %v", reply, obj)
	}
	h.wantLog()
}

// down --all on a shared box: a member stops only their own devices, each by the session its listing saw (a standby only
// while unclaimed), asking the pool for no refill; the answer is the stock one.
func TestDownAllStopsTheMembersOwnDevicesBySession(t *testing.T) {
	doc := func(device, id, pid, state string) string {
		return `{"id":"` + id + `","device":"` + device + `","state":"` + state + `","prefix":"/s/dn-` + id + `/p","t_up":1000,"supervisor_pid":` + pid + `,"supervisor_t":1099.5}`
	}
	h := newDown(t, map[string]string{"alice": doc("alice", "s1", "4242", "ready"), "bob": doc("bob", "s2", "4343", "ready")})
	h.stopper.finish = ans(map[string]any{"ok": true, "session": "s1", "state": "ended", "down_s": 1.5, "leftover": []any{}, "reaped": []any{}})
	h.stopper.allEnded = ports.AllEnded{Settled: true, Freed: json.RawMessage(`["v1"]`)}
	h.stopper.withdraw = json.RawMessage(`1`)
	reply, obj := h.call(member, "", `{"all":true}`)
	if reply.Err != nil || obj["ok"] != true || obj["count"] != float64(1) || obj["teardown"] != "complete" || obj["stable_views_released"] == nil {
		t.Fatalf("down --all: %+v %v", reply.Err, obj)
	}
	if len(h.stopper.targets) == 0 || h.stopper.targets[0].Account != "alice" || h.stopper.targets[0].Force {
		t.Fatalf("the member's all-begin ran for %+v", h.stopper.targets)
	}
	rows, _ := obj["stopped"].([]any)
	if first, _ := rows[0].(map[string]any); first["device"] != "alice" || first["session"] != "s1" || first["ok"] != true {
		t.Fatalf("stopped %v", rows)
	}
	child := h.words[1]
	if child.Session != "s1" || child.Why != "down --all" || !child.NoRefill || child.Unclaimed {
		t.Fatalf("child words %+v", child)
	}
	if h.state("bob") != "ready" {
		t.Fatal("another member's device was touched")
	}
	for _, tgt := range h.stopper.targets {
		if tgt.Force {
			t.Fatalf("a member's down --all forced a step: %+v", tgt)
		}
	}
	if h.log[0] != "all-begin" || h.log[len(h.log)-1] != "all-end" {
		t.Fatalf("order %q", h.log)
	}
}

// An admin's `down --all` stops every device of the box, another account's too: the stock children ran with the owner gate off,
// so each child step is told --force (lab 5 r17: without it every other member's device answered "is not yours").
func TestDownAllByAnAdminForcesTheStepOntoOtherAccountsDevices(t *testing.T) {
	doc := func(device, id, pid string) string {
		return `{"id":"` + id + `","device":"` + device + `","state":"ready","prefix":"/s/dn-` + id + `/p","t_up":1000,"supervisor_pid":` + pid + `,"supervisor_t":1099.5}`
	}
	h := newDown(t, map[string]string{"alice": doc("alice", "s1", "4242"), "bob": doc("bob", "s2", "4343")})
	h.stopper.finish = ans(map[string]any{"ok": true, "session": "s1", "state": "ended", "down_s": 1, "leftover": []any{}, "reaped": []any{}})
	h.stopper.allEnded = ports.AllEnded{Settled: true}
	h.stopper.withdraw = json.RawMessage(`1`)
	if reply, obj := h.call(admin, "", `{"all":true}`); reply.Err != nil || obj["count"] != float64(2) {
		t.Fatalf("down --all: %+v %v", reply.Err, obj)
	}
	forced := 0
	for _, tgt := range h.stopper.targets {
		if tgt.Device != "" && tgt.Force {
			forced++
		}
	}
	if forced == 0 {
		t.Fatalf("no device step was forced: %+v", h.stopper.targets)
	}
}

func TestDownAllThatLeavesProcessesIsCleanupFailed(t *testing.T) {
	h := newDown(t, map[string]string{"alice": `{"id":"s1","device":"alice","state":"ready","prefix":"/s/dn-a/p","t_up":1000,"supervisor_pid":4242,"supervisor_t":1099.5}`})
	h.stopper.finish = ans(map[string]any{"ok": true, "session": "s1", "state": "ended", "leftover": []any{}})
	h.stopper.allEnded = ports.AllEnded{Left: json.RawMessage(`[{"pid":77,"comm":"mldr","prefix":"/s/dn-a/p","age_s":3}]`), Waited: 12}
	reply, obj := h.call(member, "", `{"all":true,"wait":true}`)
	if reply.Code != 1 || obj["error"] != "cleanup-failed" || obj["teardown"] != "partial" ||
		obj["message"] != "down --all stopped 1 device(s) but 1 process(es) are left after 12 s" || !strings.HasSuffix(text(obj, "next"), "kill 77") {
		t.Fatalf("down --all: %+v %v", reply, obj)
	}
}

func TestDownHumanLines(t *testing.T) {
	m := status.UnicodeMarks
	for _, tc := range []struct {
		o    map[string]any
		want string
	}{
		{map[string]any{"down_s": 75.0}, "✓ Stopped  (1m 15s)"},
		{map[string]any{"already": true}, "✓ Nothing was running."},
		{map[string]any{"not_current": true, "message": "x: nothing was stopped"}, "✓ x: nothing was stopped"},
		// the Python r_down's tests (test_r_down_says_what_it_left_alone), which were deleted with it
		{map[string]any{"not_current": true}, "✓ That session is not running here: nothing was stopped."},
		{map[string]any{"not_current": true, "already": true, "message": "session old is not on device a-x now: nothing was stopped"}, "✓ session old is not on device a-x now: nothing was stopped"},
		{map[string]any{"session": "A", "superseded_by": "B", "down_s": 1.0}, "✓ Stopped  (1 s)\n  The device runs a newer session B now, which this down left alone."},
		{map[string]any{"all": true, "stopped": []any{}, "started_meanwhile": []string{"a-2", "a-3"}, "down_s": 1.0}, "✓ Stopped  (1 s)\n  Left alone: a newer session started meanwhile on a-2\n  Left alone: a newer session started meanwhile on a-3"},
		{map[string]any{"leftover": []any{"1 a", "2 b", "3 c", "4 d", "5 e", "6 f"}}, "! Stopped, but 6 processes outlived the session:\n  1 a\n  2 b\n  3 c\n  4 d\n  5 e\n  Next:  frostline down   (again; it only ever touches this session)"},
		{map[string]any{"leftover": []any{strings.Repeat("x", 130)}}, "! Stopped, but 1 process outlived the session:\n  " + strings.Repeat("x", 120) + "\n  Next:  frostline down   (again; it only ever touches this session)"},
		{map[string]any{"leftover": []any{"12 mldr"}, "superseded_by": "s2"}, "! Stopped, but 1 process outlived the session:\n  12 mldr\n  The device runs a newer session s2 now, which this down left alone.\n  Next:  frostline down   (again; it only ever touches this session)"},
	} {
		if got := strings.Join(downLines(m, tc.o), "\n"); got != tc.want {
			t.Errorf("%v:\n got %q\nwant %q", tc.o, got, tc.want)
		}
	}
}

func TestDownIsRegisteredAsAGrantedVerbOnTheLiveDevice(t *testing.T) {
	var found bool
	for _, n := range Natives(&Reads{}, &fakeStore{}, nil, Budget{}, &Down{}, nil, TestHost{}, nil, PushBudget{}, &service.PageSlot{}, &RuntimeReads{}, &Record{}) {
		if n.Name == "down" {
			found = n.Repeat == service.Converges && n.Gate == service.GrantRequired && n.OnLiveDevice && n.NothingRunning != nil
		}
	}
	if !found {
		t.Fatal("down is not registered as a granted, converging verb on the live device")
	}
}

// The human refusal prints the step to take after it: the one the failure names (raw JSON in its fields), else the class's own.
func TestAHumanRefusalPrintsItsNextStep(t *testing.T) {
	h := newDown(t, map[string]string{"d1": liveDoc})
	h.exitGone = false
	for name, tc := range map[string]struct{ raw, want string }{
		"default of its class": {`{"all":true,"session":"s"}`, "  Next:  frostline down --help"},
		"named by the failure": {`{"timeout":12}`, "  Next:  frostline --device d1 wait --for device-gone --timeout 120"},
	} {
		var out, errOut bytes.Buffer
		c := &service.Request{Caller: service.Caller{Principal: member, Team: true}, Stdout: &out, Stderr: &errOut, Output: wire.OutputHuman, Args: downArgs(t, tc.raw), Device: "d1"}
		if _, err := h.down().Handle(t.Context(), c); err != nil {
			t.Fatal(err)
		}
		if !strings.Contains(errOut.String(), tc.want) {
			t.Errorf("%s: %q lacks %q", name, errOut.String(), tc.want)
		}
	}
}

// sameJSON compares two JSON values by value, a missing one being null (the store's jsonEqual).
func sameJSON(a, b json.RawMessage) bool {
	var x, y any
	if len(a) > 0 && json.Unmarshal(a, &x) != nil {
		return false
	}
	if len(b) > 0 && json.Unmarshal(b, &y) != nil {
		return false
	}
	return fmt.Sprint(x) == fmt.Sprint(y)
}

func isJSONNull(raw json.RawMessage) bool {
	return len(raw) == 0 || string(raw) == "null"
}

// REVIEW-1787 B3: the store applies a merge only to the record whose id the document carries, so every write down sends names
// its session; the harness's own Merge refuses one that does not.
func TestEveryRecordWriteDownSendsNamesItsSession(t *testing.T) {
	h := newDown(t, map[string]string{"d1": liveDoc})
	if reply, obj := h.call(member, "d1", `{}`); reply.Err != nil || obj["ok"] != true {
		t.Fatalf("down: %+v %v", reply.Err, obj)
	}
	if len(h.sent) != 2 {
		t.Fatalf("down wrote %d documents: %q", len(h.sent), h.sent)
	}
	for _, doc := range h.sent {
		var m map[string]json.RawMessage
		if json.Unmarshal([]byte(doc), &m) != nil || string(m["id"]) != `"s1"` {
			t.Errorf("a write without the session's id: %s", doc)
		}
	}
	if h.state("d1") != "ended" || !strings.Contains(h.docs["d1"], `"stop_by"`) {
		t.Fatalf("the record: %s", h.docs["d1"])
	}
}

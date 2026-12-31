package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"frostline/domain/model"
	"frostline/service/webgl"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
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
	t       *testing.T
	docs    map[string]string
	stopper *fakeStopper
	watch   *webgl.Watch
	saves   func(ctx context.Context, run string) (bool, string)
	// the device processes the host lists (by pid; an exit wait on one removes it unless it stays listed)
	procs map[int]lifecycle.DeviceProc
	stays map[int]bool
	live  map[int]bool // the supervisors that run (service.Judge.Runs)
	// exitHook replaces the exit wait (nil: the process is gone when waited for, while exitGone); changed answers Changed;
	// clock replaces the fixed time of the calls
	exitHook func(ctx context.Context, pid int, within time.Duration) (bool, error)
	changed  func(key string) <-chan struct{}
	clock    func() time.Time
	keyed    func(*service.Request) // gives the call its key (SetKey)
	claimErr error
	log      []string
	words    []ports.StopSpec
	asked    []string
	claimed  []string        // the device each claim was for
	sent     []string        // the documents merged into a record, as sent
	procsErr []error         // each process query's context error when it started
	within   []time.Duration // how long each exit wait was given
	liveMu   sync.Mutex
	mu       sync.Mutex // the records: an up and a down read them at once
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
	h := &downHarness{t: t, docs: docs, exitGone: true, live: map[int]bool{4242: true, 4343: true}}
	h.stopper = &fakeStopper{h: h, begin: ports.StopBegin{}, finish: ans(map[string]any{"ok": true, "session": "s1", "state": "ended", "down_s": 2.5, "leftover": []any{}})}
	return h
}

// runs is service.Judge.Runs over the harness's supervisors; end makes one exit.
func (h *downHarness) runs(pid int, _ uint64) bool {
	h.liveMu.Lock()
	defer h.liveMu.Unlock()
	return h.live[pid]
}

func (h *downHarness) end(pid int) {
	h.liveMu.Lock()
	defer h.liveMu.Unlock()
	delete(h.live, pid)
}

func (h *downHarness) Changed(key string) <-chan struct{} {
	if h.changed != nil {
		return h.changed(key)
	}
	return nil
}

// proc is a device process on a launch's prefix.
func proc(pid int, prefix string) lifecycle.DeviceProc {
	return lifecycle.DeviceProc{PID: pid, Comm: "mldr", Folder: prefix}
}

func (h *downHarness) withProcs(procs ...lifecycle.DeviceProc) *downHarness {
	h.procs = map[int]lifecycle.DeviceProc{}
	for _, p := range procs {
		h.procs[p.PID] = p
	}
	return h
}

func (h *downHarness) exits() []string {
	var out []string
	for _, l := range h.log {
		if strings.HasPrefix(l, "exit:") {
			out = append(out, l)
		}
	}
	return out
}

func (h *downHarness) Get(_ context.Context, key string) ([]byte, bool, error) {
	h.mu.Lock()
	defer h.mu.Unlock()
	doc, ok := h.docs[key]
	return []byte(doc), ok, nil
}

func (h *downHarness) Merge(_ context.Context, key string, doc []byte, fields []string, expect map[string]json.RawMessage) (bool, error) {
	h.mu.Lock()
	defer h.mu.Unlock()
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
		Sessions: func(context.Context) (map[string]json.RawMessage, error) {
			out := map[string]json.RawMessage{}
			for k, v := range h.docs {
				out[k] = json.RawMessage(v)
			}
			return out, nil
		},
		Judge: func() service.Judge { return service.Judge{Runs: h.runs, Now: time.Unix(1100, 0)} },
		Now: func() time.Time {
			if h.clock != nil {
				return h.clock()
			}
			return time.Unix(1100, 0)
		},
		Procs: func(ctx context.Context, scope lifecycle.ProcScope) ([]lifecycle.DeviceProc, error) {
			h.mu.Lock()
			defer h.mu.Unlock()
			if !scope.AllServed {
				return nil, errors.New("not _ps's scope")
			}
			h.procsErr = append(h.procsErr, ctx.Err())
			out := []lifecycle.DeviceProc{}
			for _, p := range h.procs {
				out = append(out, p)
			}
			slices.SortFunc(out, func(a, b lifecycle.DeviceProc) int { return a.PID - b.PID })
			return out, nil
		},
	}
	return &Down{Reads: reads, Stopper: h.stopper, Sessions: h, WebGL: h.watch, FinalSave: h.saves, Appear: 50 * time.Millisecond,
		Claim: func(_ context.Context, device string, _ time.Duration) (func(), error) {
			h.claims++
			h.claimed = append(h.claimed, device)
			h.log = append(h.log, "claim")
			return func() { h.log = append(h.log, "unclaim") }, h.claimErr
		},
		Exit: func(ctx context.Context, pid int, within time.Duration) (bool, error) {
			h.mu.Lock()
			h.log = append(h.log, fmt.Sprintf("exit:%d", pid))
			h.within = append(h.within, within)
			hook := h.exitHook
			h.mu.Unlock()
			if hook != nil {
				return hook(ctx, pid, within)
			}
			h.mu.Lock()
			defer h.mu.Unlock()
			h.gone = h.exitGone
			if h.exitGone {
				h.end(pid)
				if !h.stays[pid] {
					delete(h.procs, pid)
				}
			}
			return h.exitGone, nil
		}}
}

type fakeStopper struct {
	h           *downHarness
	err         map[string]error
	begin       ports.StopBegin
	withdraw    json.RawMessage
	unwithdrawn []ports.Unwithdrawn
	freed       json.RawMessage
	finished    []ports.StopFinish
	finishSIDs  []string
	targets     []ports.RunAs
	ask         ports.StopAsk
	finish      ports.Teardown
	reap        ports.Teardown
	slow        bool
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
func (f *fakeStopper) Finish(ctx context.Context, t ports.RunAs, w ports.StopSpec, sid string, in *ports.StopFinish) (ports.Teardown, error) {
	if f.slow {
		<-ctx.Done()
		return ports.Teardown{}, fmt.Errorf("the finish step: %w", ctx.Err())
	}
	f.finished = append(f.finished, *in)
	f.finishSIDs = append(f.finishSIDs, sid)
	return copyAnswer(f.finish), f.step("finish", t, &w)
}
func (f *fakeStopper) End(_ context.Context, t ports.RunAs) error { return f.step("end", t, nil) }
func (f *fakeStopper) Kick(_ context.Context, t ports.RunAs, w ports.StopSpec, _ string) (map[string]json.RawMessage, error) {
	return nil, f.step("kick", t, &w)
}
func (f *fakeStopper) AllBegin(_ context.Context, t ports.RunAs) (ports.AllBegun, error) {
	return ports.AllBegun{Withdrawn: f.withdraw, Unwithdrawn: f.unwithdrawn}, f.step("all-begin", t, nil)
}
func (f *fakeStopper) ReleaseStable(_ context.Context, t ports.RunAs) json.RawMessage {
	_ = f.step("release-stable", t, nil)
	return f.freed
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
	return h.callCtx(h.t.Context(), p, device, raw)
}

func (h *downHarness) callCtx(ctx context.Context, p principal.Principal, device, raw string) (service.Reply, map[string]any) {
	h.t.Helper()
	var out bytes.Buffer
	c := &service.Request{Caller: service.Caller{Principal: p}, Stdout: &out, Output: wire.OutputJSON, Args: downArgs(h.t, raw), Device: wire.DeviceID(device)}
	if h.keyed != nil {
		h.keyed(c)
	}
	reply, err := h.down().Handle(ctx, c)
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

// REVIEW-2180 F1: no standby takes the place of a device an agent stops, or of one an agent session holds: a standby is a newer
// run, which would end the session's claim and hand its saved data to the next `up`. A person's down of a device no agent
// session holds may refill as before.
func TestADownLeavesNoStandbyOnAnAgentsDevice(t *testing.T) {
	for _, c := range []struct {
		why, device  string
		agent, owned bool
		refill       bool
	}{
		{"a person's down of a device no agent session holds", "d1", false, false, true},
		{"an agent's down", "d1", true, false, false},
		{"a person's down of a device an agent session holds", "d1", false, true, false},
		{"a plain down of a session's own device, as its agent's shell types it", "a-7d2f0c1e", false, false, false},
	} {
		t.Run(c.why, func(t *testing.T) {
			h := newDown(t, map[string]string{c.device: liveDoc})
			var out bytes.Buffer
			req := &service.Request{Caller: service.Caller{Principal: member, RunOwnerOnly: c.agent, Session: map[bool]string{true: "sessa"}[c.agent]},
				Stdout: &out, Output: wire.OutputJSON, Args: downArgs(t, `{}`), Device: wire.DeviceID(c.device)}
			req.SetCustody(func(string, string) (string, string, bool) { return "", "", !c.owned }, nil, nil, nil)
			if _, err := h.down().Handle(t.Context(), req); err != nil {
				t.Fatal(err)
			}
			if got := h.words[0].NoRefill; got == c.refill {
				t.Errorf("no_refill %v", got)
			}
		})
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
	if tgt := h.stopper.targets[len(h.stopper.targets)-1]; tgt.Device != "d1" {
		t.Fatalf("the step ran for %+v", tgt)
	}
}

// Design 2.4 (c): a down of an ended device answers as stock does: already, its leftover, what was reaped, the shutdown block.
func TestADownOfAnEndedDeviceAnswersAsStock(t *testing.T) {
	h := newDown(t, map[string]string{"d1": endedDoc})
	h.end(4242) // its supervisor is gone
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

// The launch open-url's switch to Safari (or a relaunch) started in place of s0 answers to s0: the caller's teardown of the
// launch it named stops it, and the stop step is asked for the session that runs.
func TestADownForALaunchStopsTheOneThatTookItsPlace(t *testing.T) {
	h := newDown(t, map[string]string{"d1": strings.Replace(liveDoc, `"t_up":1000`, `"t_up":1000,"continues_sessions":["s0"]`, 1)})
	reply, obj := h.call(member, "d1", `{"session":"s0"}`)
	if reply.Err != nil || obj["ok"] != true || obj["state"] != "ended" || obj["not_current"] != nil {
		t.Fatalf("down: %+v %v", reply.Err, obj)
	}
	h.wantLog("begin", "ask", "merge:stop_by", "exit:4242", "finish", "merge:state,ended", "end")
	if h.state("d1") != "ended" {
		t.Fatalf("the record is %q", h.state("d1"))
	}
	// a chain: a relaunch of Safari, which took the place of the caller's launch: the first name still stops it
	h = newDown(t, map[string]string{"d1": strings.Replace(liveDoc, `"t_up":1000`, `"t_up":1000,"continues_sessions":["s0","fc-check"]`, 1)})
	if reply, obj := h.call(member, "d1", `{"session":"fc-check"}`); reply.Err != nil || obj["state"] != "ended" {
		t.Fatalf("down of the first launch in the chain: %+v %v", reply.Err, obj)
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
		h.end(4242)
		h.docs["d1"] = `{"id":"s2","device":"d1","state":"launching","t_up":1101,"supervisor_pid":4343,"supervisor_t":1099.9}`
		return true, nil
	}
	var out bytes.Buffer
	reply, err := d.Handle(t.Context(), &service.Request{Caller: service.Caller{Principal: member}, Stdout: &out, Output: wire.OutputJSON, Args: downArgs(t, `{}`), Device: "d1"})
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
	svc := principal.Principal{}
	reply, obj := h.call(svc, bgDevice, `{"session":"s1","why":"upgrade: stop the old kit's cache build"}`)
	if reply.Err != nil || obj["ok"] != true {
		t.Fatalf("down: %+v %v", reply.Err, obj)
	}
	if tgt := h.stopper.targets[0]; tgt.Device != bgDevice {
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

// down --all stops every device, each by the session its listing saw (a standby only while unclaimed), asking the pool for no
// refill; the answer is the stock one.
func TestDownAllStopsEveryDeviceBySession(t *testing.T) {
	doc := func(device, id, pid, state string) string {
		return `{"id":"` + id + `","device":"` + device + `","state":"` + state + `","prefix":"/s/dn-` + id + `/p","t_up":1000,"supervisor_pid":` + pid + `,"supervisor_t":1099.5}`
	}
	h := newDown(t, map[string]string{"alice": doc("alice", "s1", "4242", "ready"), "bob": doc("bob", "s2", "4343", "ready")})
	h.stopper.finish = ans(map[string]any{"ok": true, "session": "s1", "state": "ended", "down_s": 1.5, "leftover": []any{}, "reaped": []any{}})
	h.stopper.freed = json.RawMessage(`["v1"]`)
	h.withProcs(proc(70, "/s/dn-s1/p"), proc(71, "/s/dn-s2/p")) // the launches' processes, gone when waited for
	h.stopper.withdraw = json.RawMessage(`1`)
	reply, obj := h.call(member, "", `{"all":true,"wait":true}`)
	if reply.Err != nil || obj["ok"] != true || obj["count"] != float64(2) || obj["teardown"] != "complete" || obj["stable_views_released"] == nil {
		t.Fatalf("down --all: %+v %v", reply.Err, obj)
	}
	if len(h.stopper.targets) == 0 {
		t.Fatalf("the all-begin ran for %+v", h.stopper.targets)
	}
	rows, _ := obj["stopped"].([]any)
	if first, _ := rows[0].(map[string]any); first["device"] != "alice" || first["session"] != "s1" || first["ok"] != true {
		t.Fatalf("stopped %v", rows)
	}
	child := h.words[1]
	if child.Session != "s1" || child.Why != "down --all" || !child.NoRefill || child.Unclaimed {
		t.Fatalf("child words %+v", child)
	}
	if h.state("bob") == "ready" {
		t.Fatal("a device was left up")
	}
	if h.log[0] != "all-begin" || h.log[len(h.log)-1] != "release-stable" {
		t.Fatalf("order %q", h.log)
	}
	if ex := h.exits(); !slices.Contains(ex, "exit:70") || !slices.Contains(ex, "exit:71") {
		t.Fatalf("the check did not wait for the launches' processes: %q", ex)
	}
}

// A device whose supervisor died before its record ended (an OOM kill, a crash) keeps its launch unit and its mounts: down --all stops
// it too, by its session, and does not answer "nothing of yours was up" beside its live processes.
func TestDownAllAlsoStopsAnOrphanedSession(t *testing.T) {
	h := newDown(t, map[string]string{
		"alice": `{"id":"s1","device":"alice","state":"ready","prefix":"/s/dn-a/p","t_up":1000,"supervisor_pid":4242,"supervisor_t":1099.5}`,
		"gone":  `{"id":"s9","device":"gone","state":"ready","prefix":"/s/dn-g/p","t_up":900,"supervisor_pid":9999,"supervisor_t":900}`,
	})
	h.stopper.finish = ans(map[string]any{"ok": true, "session": "s1", "state": "failed", "down_s": 1.5, "leftover": []any{}, "reaped": []any{}}) // an orphan reads failed
	reply, obj := h.call(member, "", `{"all":true}`)
	if reply.Err != nil || obj["ok"] != true || obj["count"] != float64(2) {
		t.Fatalf("down --all: %+v %v", reply.Err, obj)
	}
	if got := h.state("gone"); got != "failed" {
		t.Fatalf("the orphaned session was left %q", got)
	}
}

// A record that names no supervisor, with no up of the core's in flight, is an abandoned launch (the client of its up was
// killed before the supervisor started): down --all ends it too.
func TestDownAllAlsoEndsALaunchWithNoSupervisor(t *testing.T) {
	h := newDown(t, map[string]string{
		"alice": `{"id":"s1","device":"alice","state":"ready","prefix":"/s/dn-a/p","t_up":1000,"supervisor_pid":4242,"supervisor_t":1099.5}`,
		"boot":  `{"id":"s8","device":"boot","state":"booting","t_up":1099}`,
	})
	reply, obj := h.call(member, "", `{"all":true}`)
	if reply.Err != nil || obj["count"] != float64(2) {
		t.Fatalf("down --all: %+v %v", reply.Err, obj)
	}
	if got := h.state("boot"); got != "ended" {
		t.Fatalf("the abandoned launch was left %q", got)
	}
}

func TestDownAllThatLeavesProcessesIsCleanupFailed(t *testing.T) {
	h := newDown(t, map[string]string{"alice": `{"id":"s1","device":"alice","state":"ready","prefix":"/s/dn-a/p","t_up":1000,"supervisor_pid":4242,"supervisor_t":1099.5}`})
	h.stopper.finish = ans(map[string]any{"ok": true, "session": "s1", "state": "ended", "leftover": []any{}})
	h.withProcs(proc(77, "/s/dn-a/p"), proc(90, "/s/other/p"))
	h.exitHook = func(_ context.Context, pid int, _ time.Duration) (bool, error) { // the supervisor goes, its processes outlast every wait
		if pid == 4242 {
			h.end(4242)
			return true, nil
		}
		return false, nil
	}
	t0 := time.Unix(1100, 0)
	h.clock = func() time.Time { t0 = t0.Add(time.Second); return t0 }
	reply, obj := h.call(member, "", `{"all":true,"wait":true,"timeout":12}`)
	if reply.Code != 1 || obj["error"] != "cleanup-failed" || obj["teardown"] != "partial" ||
		!strings.HasPrefix(text(obj, "message"), "down --all stopped 1 device(s) but 1 process(es) are left after ") || text(obj, "next") != "frostline doctor" || !strings.HasSuffix(text(obj, "hint"), "(77)") {
		t.Fatalf("down --all: %+v %v", reply, obj)
	}
	// the call's own launch is in left_processes, not in what others left over
	if left, _ := obj["left_processes"].([]any); len(left) != 1 {
		t.Fatalf("left %v", obj["left_processes"])
	}
	others, _ := obj["other_leftover"].([]any)
	if len(others) != 1 {
		t.Fatalf("other_leftover %v", obj["other_leftover"])
	}
	if first, _ := others[0].(map[string]any); first["prefix"] != "/s/other/p" {
		t.Fatalf("other_leftover %v", obj["other_leftover"])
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
		{map[string]any{"leftover": []any{"1 a", "2 b", "3 c", "4 d", "5 e", "6 f"}}, "! Stopped, but 6 processes outlived the session:\n  1 a\n  2 b\n  3 c\n  4 d\n  5 e\n  Next:  frostline --device d1 down\n  Hint:  again: it only ever touches this session"},
		{map[string]any{"leftover": []any{strings.Repeat("x", 130)}}, "! Stopped, but 1 process outlived the session:\n  " + strings.Repeat("x", 120) + "\n  Next:  frostline --device d1 down\n  Hint:  again: it only ever touches this session"},
		{map[string]any{"leftover": []any{"12 mldr"}, "superseded_by": "s2"}, "! Stopped, but 1 process outlived the session:\n  12 mldr\n  The device runs a newer session s2 now, which this down left alone.\n  Next:  frostline --device d1 down\n  Hint:  again: it only ever touches this session"},
	} {
		if got := strings.Join(downLines(m, tc.o, "d1"), "\n"); got != tc.want {
			t.Errorf("%v:\n got %q\nwant %q", tc.o, got, tc.want)
		}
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
		c := &service.Request{Caller: service.Caller{Principal: member}, Stdout: &out, Stderr: &errOut, Output: wire.OutputHuman, Args: downArgs(t, tc.raw), Device: "d1"}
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

// A stop that did not save the app's data says so: nobody else tells that the next up starts from an older save.
func TestADownSaysThatTheAppsDataWasNotSaved(t *testing.T) {
	kept := strings.Replace(liveDoc, `"state"`, `"run":"/s/r/1","app_data":{"store":"/s/appdata/d1/com.example.a"},"state"`, 1)
	for name, c := range map[string]struct {
		doc, why, says string
		saved          bool
	}{
		"saved":                  {doc: kept, saved: true},
		"not saved":              {doc: kept, why: "no space left on device", says: "What the app wrote since its last save is lost"},
		"not all of it":          {doc: kept, saved: true, why: "Documents/x (the older copy stays)", says: "saved without what could not be read: Documents/x"},
		"the restore was not":    {doc: kept, why: "the restore was skipped (it did not fit)", says: "started without all of the app's saved data"},
		"keeps no data":          {doc: liveDoc, why: "the stop wrote no record of a save"},
		"it never came to start": {doc: strings.Replace(kept, "ready", "launching", 1), why: "the stop wrote no record of a save"},
	} {
		for _, all := range []bool{false, true} {
			h := newDown(t, map[string]string{"d1": c.doc})
			h.saves = func(_ context.Context, run string) (bool, string) {
				if run != "/s/r/1" {
					t.Errorf("%s: asked about %q", name, run)
				}
				return c.saved, c.why
			}
			args := `{"session":"s1"}`
			if all {
				args = `{"all":true}`
			}
			reply, obj := h.call(member, "d1", args)
			if reply.Err != nil || obj["ok"] != true {
				t.Fatalf("%s: %+v %v", name, reply.Err, obj)
			}
			row, shown := obj, obj
			if rows, _ := obj["stopped"].([]any); all && len(rows) == 1 {
				row, _ = rows[0].(map[string]any)
				shown = map[string]any{"ok": true, "stopped": []map[string]any{row}} // as the core has it, which the JSON has lost
			}
			said, _ := row["unsaved"].(string)
			lines := strings.Join(downLines(status.Marks{OK: "ok"}, shown, "d1"), "\n")
			if (said == "") != (c.says == "") || !strings.Contains(said, c.says) || !strings.Contains(said, c.why) && c.says != "" {
				t.Errorf("%s, all %v: unsaved %q", name, all, said)
			}
			if c.says != "" && !strings.Contains(lines, c.says) {
				t.Errorf("%s, all %v: lines %q", name, all, lines)
			}
		}
	}
}

// appLog is a session whose app's stderr holds TEXT.
type appLog struct{ doc, text string }

func (l appLog) Session(context.Context, string) ([]byte, error) { return []byte(l.doc), nil }
func (l appLog) Open(context.Context, model.GuestPath, string) (ports.LogFile, error) {
	return openLog{strings.NewReader(l.text)}, nil
}

type openLog struct{ *strings.Reader }

func (openLog) Close() error               { return nil }
func (openLog) Identity() (uint64, uint64) { return 1, 2 }

type filedApps struct{ ids []string }

func (a *filedApps) AskedForWebGL(_ context.Context, bundleID string) (bool, error) {
	a.ids = append(a.ids, bundleID)
	return true, nil
}

// A down files an app that asked for WebGL in a launch without it, and says so unless a look already had.
func TestADownFilesAWebGLRequest(t *testing.T) {
	logged := appLog{doc: `{"id":"s1","app_run":"/s/launch/r/1","app":{"bundle_id":"com.example.a"}}`, text: "x " + webgl.Mark + ": a page asked\n"}
	for name, c := range map[string]struct {
		log          appLog
		looked, note bool
		filed        int
	}{
		"nothing asked":         {log: appLog{doc: logged.doc, text: "quiet\n"}},
		"no look had told":      {log: logged, note: true, filed: 1},
		"a look had told":       {log: logged, looked: true, filed: 1},
		"another session's log": {log: appLog{doc: strings.Replace(logged.doc, "s1", "s9", 1), text: logged.text}},
	} {
		h := newDown(t, map[string]string{"d1": liveDoc})
		box := &filedApps{}
		h.watch = &webgl.Watch{Logs: c.log, Apps: box}
		if c.looked {
			h.watch.Check(t.Context(), "d1", "")
		}
		reply, obj := h.call(member, "d1", `{"session":"s1"}`)
		if reply.Err != nil || len(box.ids) != c.filed {
			t.Fatalf("%s: %+v filed %v", name, reply.Err, box.ids)
		}
		if note, _ := obj["webgl_note"].(string); (note == webgl.DownNote) != c.note || (!c.note && note != "") {
			t.Fatalf("%s: note %q", name, note)
		}
		lines := strings.Join(downLines(status.Marks{OK: "ok"}, obj, "d1"), "\n")
		if strings.Contains(lines, webgl.DownNote) != c.note {
			t.Fatalf("%s: lines %q", name, lines)
		}
	}
}

// CI proof, 12-05: one stop on a box short of memory outlived the call's 300 s, and the last check "did not start: context
// deadline exceeded", answered as an internal error. The stops now leave the check its part of the call's time.
func TestADownAllThatRunsOutOfTimeStillChecksAndNamesWhatIsLeft(t *testing.T) {
	doc := func(device, id, pid string) string {
		return `{"id":"` + id + `","device":"` + device + `","state":"ready","prefix":"/s/dn-` + id + `/p","t_up":1000,"supervisor_pid":` + pid + `,"supervisor_t":1099.5}`
	}
	h := newDown(t, map[string]string{"alice": doc("alice", "s1", "4242"), "bob": doc("bob", "s2", "4343")})
	h.stopper.slow = true
	h.withProcs(proc(70, "/s/dn-s1/p")) // a process of alice's launch outlasts the check
	var checkMu sync.Mutex
	var checkWaits []time.Duration // the check's own waits (on 70); a check left no time does one read and none
	h.exitHook = func(ctx context.Context, pid int, within time.Duration) (bool, error) {
		if pid != 70 {
			h.end(pid)
			return true, nil
		}
		checkMu.Lock()
		checkWaits = append(checkWaits, within)
		checkMu.Unlock()
		select {
		case <-ctx.Done():
		case <-time.After(within):
		}
		return false, nil
	}
	h.clock = time.Now
	ctx, cancel := context.WithTimeout(t.Context(), 3*time.Second)
	defer cancel()
	reply, obj := h.callCtx(ctx, member, "", `{"all":true,"wait":true}`)
	if ctx.Err() != nil {
		t.Fatal("the answer came after the call had ended")
	}
	if reply.Err == nil || obj["error"] != "timeout" || !strings.Contains(text(obj, "message"), "alice, bob") {
		t.Fatalf("down --all out of time: %+v %v", reply.Err, obj)
	}
	if text(obj, "next") != "frostline device list" || !strings.Contains(text(obj, "hint"), "longer --timeout") {
		t.Fatalf("next %q, hint %q", text(obj, "next"), text(obj, "hint"))
	}
	if len(h.procsErr) == 0 || h.procsErr[0] != nil {
		t.Fatalf("the last check: %d reads, context %v", len(h.procsErr), h.procsErr)
	}
	checkMu.Lock()
	defer checkMu.Unlock()
	for _, got := range checkWaits { // never a device stop's own wait
		if got > time.Second {
			t.Fatalf("the check may wait %s of a call that has about 1 s left", got)
		}
	}
	rows, _ := obj["stopped"].([]any)
	if len(rows) != 2 {
		t.Fatalf("rows %v", rows)
	}
	for _, r := range rows {
		if row, _ := r.(map[string]any); row["ok"] != false || !strings.Contains(fmt.Sprint(row["message"]), "out of time") {
			t.Fatalf("row %v", row)
		}
	}
}

// A down meant for an earlier session (the keeper's --started-before) stops the launch a restart made, which says on its record
// that it continues the one it replaced; a newer launch is left alone.
func TestADownMeantForAnEarlierSessionStopsARestartedLaunch(t *testing.T) {
	for name, c := range map[string]struct {
		doc  string
		want string
	}{
		"restarted": {strings.Replace(liveDoc, `"t_up":1000`, `"t_up":1090,"continues_t_up":1000`, 1), "ended"},
		"newer":     {strings.Replace(liveDoc, `"t_up":1000`, `"t_up":1090`, 1), ""},
	} {
		h := newDown(t, map[string]string{"d1": c.doc})
		_, obj := h.call(member, "d1", `{"started_before":1050}`)
		if text(obj, "state") != c.want {
			t.Fatalf("%s: %v", name, obj)
		}
	}
}

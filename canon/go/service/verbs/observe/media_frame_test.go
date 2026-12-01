package observeverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"io/fs"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/adapters/pyruntime" //nolint:depguard // the frame verb is tested over the real clock protocol, on an in-memory folder
	"frostline/domain/model"
	"frostline/domain/principal"
	"frostline/ports"
)

// fakeFrame is a device's control folder in memory, and the runner that answers in it: the runner reacts each time the verb
// waits, as the real one does between the verb's polls.
type fakeFrame struct {
	files       map[string][]byte
	mtimes      map[string]int64
	locked      map[string]bool
	pngs        map[string][]byte
	runner      func(f *fakeFrame)
	owner       model.Owner
	alive       ports.Aliveness
	tick        int64
	displayStep bool
	sparseLog   bool
	noLaunch    bool
	noControl   bool
}

func newFakeFrame() *fakeFrame {
	return &fakeFrame{files: map[string][]byte{}, mtimes: map[string]int64{}, locked: map[string]bool{}, pngs: map[string][]byte{}, alive: ports.AliveYes,
		displayStep: true}
}

// opener is the clock of the fake folder: the real protocol (adapters/pyruntime) over an in-memory control folder.
func (f *fakeFrame) opener() ports.ClockOpener {
	return func(_ context.Context, _ model.DeviceID, w ports.Waiter) (ports.ClockControl, error) {
		return pyruntime.NewClock(f, w), nil
	}
}

func (f *fakeFrame) put(name, body string) {
	f.tick++
	f.files[name], f.mtimes[name] = []byte(body), f.tick
}

func (f *fakeFrame) Owner() model.Owner                        { return f.owner }
func (f *fakeFrame) HasLaunch() bool                           { return !f.noLaunch }
func (f *fakeFrame) HasControl() bool                          { return !f.noControl }
func (f *fakeFrame) DisplayStep(context.Context) (bool, error) { return f.displayStep, nil }
func (f *fakeFrame) Path(name string) string                   { return "/s/control/launch/" + name }
func (f *fakeFrame) Exists(name string) bool                   { _, ok := f.files[name]; return ok }
func (f *fakeFrame) ModTime(name string) (int64, bool)         { at, ok := f.mtimes[name]; return at, ok }
func (f *fakeFrame) Alive() ports.Aliveness                    { return f.alive }
func (f *fakeFrame) Close()                                    {}
func (f *fakeFrame) Changes() (<-chan struct{}, func())        { return nil, func() {} }
func (f *fakeFrame) Rename(from, to string) error {
	f.files[to] = slices.Clone(f.files[from])
	f.tick++
	f.mtimes[to] = f.tick
	delete(f.files, from)
	return nil
}
func (f *fakeFrame) PNG(id string, k int) []byte { return f.pngs[fmt.Sprintf("%s/%d", id, k)] }
func (f *fakeFrame) Read(name string, limit int) ([]byte, error) {
	body, ok := f.files[name]
	if !ok {
		return nil, fs.ErrNotExist
	}
	return body[:min(len(body), limit)], nil
}

func (f *fakeFrame) Create(name string, data []byte) error {
	if _, ok := f.files[name]; ok {
		return fs.ErrExist
	}
	f.put(name, string(data))
	return nil
}

func (f *fakeFrame) Link(from, to string) error {
	if _, ok := f.files[to]; ok {
		return fs.ErrExist
	}
	f.put(to, string(f.files[from]))
	return nil
}

func (f *fakeFrame) Remove(name string) error {
	if _, ok := f.files[name]; !ok {
		return fs.ErrNotExist
	}
	delete(f.files, name)
	return nil
}

func (f *fakeFrame) Lock(name string) (func(), bool, error) {
	if f.locked[name] {
		return nil, true, nil
	}
	f.locked[name] = true
	return func() { delete(f.locked, name) }, false, nil
}

// Hold is the newest status that holds the clock: no final reply written, the runner alive.
func (f *fakeFrame) Hold() (json.RawMessage, bool) {
	var best string
	for name := range f.files {
		if strings.HasPrefix(name, "frostline-frame-step-") && strings.HasSuffix(name, ".status") && f.mtimes[name] >= f.mtimes[best] {
			best = name
		}
	}
	if best == "" {
		return nil, false
	}
	doc := ports.ParseClockDoc(f.files[best])
	switch doc.Str("state") {
	case "warmup", "stepping", "paused", "frozen":
	default:
		return nil, false
	}
	if _, over := f.files["frostline-time-scale-"+doc.Str("id")+".json"]; over || f.alive == ports.AliveNo {
		return nil, false
	}
	return f.files[best], true
}

// A runner that freezes at once and steps one frame per requested frame, writing each frame's row and PNG.
func (f *fakeFrame) cooperative(dropped bool) {
	f.runner = func(f *fakeFrame) {
		for name, body := range f.files {
			switch {
			case strings.HasPrefix(name, "frostline-time-scale-") && strings.HasSuffix(name, ".req"):
				id := ports.ParseClockDoc(body).Str("id")
				f.put("frostline-frame-step-"+id+".status", fmt.Sprintf(`{"id":%q,"state":"frozen","interactive":true,"step":-1,"b0_ns":1000}`, id))
				delete(f.files, name)
			case strings.HasPrefix(name, "frostline-frame-step-") && strings.HasSuffix(name, ".cmd"):
				id := strings.TrimSuffix(strings.TrimPrefix(name, "frostline-frame-step-"), ".cmd")
				cmd := ports.ParseClockDoc(body)
				delete(f.files, name)
				seq := cmd.Str("seq")
				if cmd.Str("op") == "resume" {
					f.put("frostline-time-scale-"+id+".json", `{"ok":true,"steps":7,"missed":1,"inexact_steps":2,"frame_exact":false,"released":true,"n_after":1,"clock":"live","wall_s":0.5}`)
					continue
				}
				var n int
				_ = json.Unmarshal(cmd.Get("n"), &n)
				frames, rows := []string{}, []string{}
				for k := 0; k < n; k++ {
					frames = append(frames, fmt.Sprintf(`{"png":"/dev/x","saved":true,"index":%d,"wall_ms":%d,"hash":"h%d"}`, k, 10+k, k))
					rows = append(rows, fmt.Sprintf(`{"k":%d}`, k))
					f.pngs[fmt.Sprintf("%s/%d", id, k)] = []byte("\x89PNG-" + fmt.Sprint(k))
				}
				if !f.sparseLog {
					f.put("frostline-frame-step-"+id+".jsonl", strings.Join(rows, "\n")+"\n")
				}
				extra := ""
				if dropped {
					extra = `,"dropped":[1,2],"inexact":[1,2],"inexact_why":{"late":2}`
				}
				f.put("frostline-frame-step-"+id+".step-"+seq+".json", fmt.Sprintf(`{"ok":true,"index":%d,"changed":true,"expected":%d,"presented":%d,"exact":%d,"frame_exact":%t,"clock":"held","wall_s":0.1,"frames":[%s]%s}`,
					n-1, n, n, n, !dropped, strings.Join(frames, ","), extra))
			}
		}
	}
}

func (f *fakeFrame) frameVerbs(w *oracleWorld) *Verbs {
	now := time.Unix(0, int64(w.Now*1e9))
	verbs := mediaVerbs(w, nil)
	verbs.Frame = f.opener()
	verbs.Clock = Clock{Now: func() time.Time { return now }, Wait: func(_ context.Context, d time.Duration) error {
		now = now.Add(d)
		if f.runner != nil {
			f.runner(f)
		}
		return nil
	}}
	return verbs
}

func (f *fakeFrame) serve(t *testing.T, m *mediaCase, args string) (int, map[string]json.RawMessage, []sent) {
	t.Helper()
	verbs := f.frameVerbs(reviewWorld(nil))
	reply, got, artifacts := m.serve(t, verbs, "frame", args)
	return reply.Code, got, artifacts
}

func TestFrameStatusSaysWhyItCannotStep(t *testing.T) {
	t.Parallel()
	f := newFakeFrame()
	f.displayStep = false
	code, got, _ := f.serve(t, &mediaCase{}, `{"action":"status"}`)
	if code != 0 || string(got["available"]) != "false" || string(got["frozen"]) != "false" || !strings.Contains(text(t, got["why"]), "started without frame stepping") ||
		text(t, got["next"]) != "frostline down; frostline up APP" {
		t.Errorf("no display.step: %v", got)
	}
	f.put("frostline-frame-step.off.json", `{"why":"the box setting is off","code":"box-off"}`)
	_, got, _ = f.serve(t, &mediaCase{}, `{"action":"status"}`)
	if !strings.HasPrefix(text(t, got["why"]), "this device started without frame stepping: the box setting") ||
		text(t, got["next"]) != "frostline down; frostline up APP --variant framestep" {
		t.Errorf("the runner's own reason: %v", got)
	}
	_, got, _ = f.serve(t, &mediaCase{role: principal.RoleMember}, `{"action":"status"}`)
	if next := text(t, got["next"]); !strings.HasPrefix(next, "ask your box admin") || strings.Contains(next, "--variant") {
		t.Errorf("a member cannot pass --variant: %v", got)
	}
	f.files["frostline-time-page.unsupported"] = []byte("x")
	_, got, _ = f.serve(t, &mediaCase{}, `{"action":"status"}`)
	if text(t, got["code"]) != "core-lacks-d251" || text(t, got["next"]) != "frostline update" {
		t.Errorf("a core without live time: %v", got)
	}
}

func TestFrameStatusReportsAFreezeAndAnUnknownClock(t *testing.T) {
	t.Parallel()
	f := newFakeFrame()
	f.put("frostline-frame-step-frz1.status", `{"id":"frz1","state":"frozen","interactive":true,"step":4}`)
	_, got, _ := f.serve(t, &mediaCase{}, `{"action":"status"}`)
	if string(got["frozen"]) != "true" || text(t, got["id"]) != "frz1" || string(got["index"]) != "4" || text(t, got["state"]) != "frozen" || string(got["available"]) != "true" {
		t.Errorf("a freeze: %v", got)
	}
	f.put("frostline-time-page.state.json", `{"clock":"unknown","why":"the runner lost the page"}`)
	_, got, _ = f.serve(t, &mediaCase{}, `{"action":"status"}`)
	if text(t, got["frozen"]) != "unknown" || text(t, got["clock"]) != "unknown" || text(t, got["clock_why"]) != "the runner lost the page" {
		t.Errorf("an unknown clock: %v", got)
	}
}

func TestFrameNeedsARunningDeviceAndALiveRunner(t *testing.T) {
	t.Parallel()
	w := reviewWorld(nil)
	w.Sessions["ready"] = json.RawMessage(strings.Replace(string(w.Sessions["ready"]), `"ready"`, `"launching"`, 1))
	w.Stored["solo"] = w.Sessions["ready"]
	f := newFakeFrame()
	verbs := f.frameVerbs(w)
	reply, got, _ := (&mediaCase{}).serve(t, verbs, "frame", `{"action":"freeze"}`)
	if text(t, got["error"]) != "no-session" || reply.Code != 3 || text(t, got["message"]) != "frame needs a running device (launching)" || text(t, got["next"]) != "frostline up APP" {
		t.Errorf("a device that is not ready: %v (exit %d)", got, reply.Code)
	}
	g := newFakeFrame()
	g.alive = ports.AliveNo
	g.put("frostline-time-page.warden.json", `{"clock":"live","display":true}`)
	for _, action := range []string{"freeze", "status", "resume"} {
		code, got, _ := g.serve(t, &mediaCase{}, fmt.Sprintf(`{"action":%q}`, action))
		if text(t, got["error"]) != "gone" || code != 6 || text(t, got["code"]) != "runner-gone" ||
			!strings.Contains(text(t, got["message"]), "the warden put the clock back to live time and released the display") || string(got["warden"]) == "null" {
			t.Errorf("%s with the runner gone: %v (exit %d)", action, got, code)
		}
	}
}

func TestFrameFreezeAsksTheRunnerAndSaysItIsFrozen(t *testing.T) {
	t.Parallel()
	f := newFakeFrame()
	f.cooperative(false)
	code, got, _ := f.serve(t, &mediaCase{}, `{"action":"freeze","hz":30,"idle_timeout":60}`)
	if code != 0 || string(got["frozen"]) != "true" || string(got["hz"]) != "30" || string(got["index"]) != "-1" || string(got["b0_ns"]) != "1000" || string(got["idle_timeout_s"]) != "60" ||
		!strings.Contains(text(t, got["note"]), "resumes by itself after 60s") && !strings.Contains(text(t, got["note"]), "after 60s without a command") || text(t, got["next"]) != "frostline frame step" {
		t.Errorf("freeze: %v (exit %d)", got, code)
	}
	code, got, _ = f.serve(t, &mediaCase{}, `{"action":"freeze"}`)
	if code != 0 || string(got["already"]) != "true" || text(t, got["next"]) != "frostline frame step" {
		t.Errorf("a second freeze is a no-op: %v", got)
	}
	for _, args := range []string{`{"action":"freeze","hz":0}`, `{"action":"freeze","hz":241}`, `{"action":"freeze","idle_timeout":0}`} {
		g := newFakeFrame()
		if code, got, _ = g.serve(t, &mediaCase{}, args); text(t, got["error"]) != "usage" || code != 2 || len(g.files) != 0 {
			t.Errorf("%s: %v", args, got)
		}
	}
}

func TestFrameFreezeRefusals(t *testing.T) {
	t.Parallel()
	take := newFakeFrame()
	take.put("frostline-frame-step-take1.status", `{"id":"take1","state":"stepping"}`)
	if code, got, _ := take.serve(t, &mediaCase{}, `{"action":"freeze"}`); text(t, got["error"]) != "busy" || code != 4 || text(t, got["code"]) != "busy" {
		t.Errorf("a take holds the clock: %v", got)
	}
	unknown := newFakeFrame()
	unknown.put("frostline-time-page.state.json", `{"clock":"unknown","why":"lost"}`)
	if code, got, _ := unknown.serve(t, &mediaCase{}, `{"action":"freeze"}`); text(t, got["error"]) != "device-failed" || code != 20 || text(t, got["code"]) != "clock-unknown" {
		t.Errorf("an unknown clock: %v", got)
	}
	core := newFakeFrame()
	core.put("frostline-time-page.unsupported", "x")
	if code, got, _ := core.serve(t, &mediaCase{}, `{"action":"freeze"}`); text(t, got["error"]) != "unsupported" || code != 12 || text(t, got["code"]) != "core-lacks-d251" {
		t.Errorf("a core without live time: %v (exit %d)", got, code)
	}
	off := newFakeFrame()
	off.noControl = true
	if _, got, _ := off.serve(t, &mediaCase{}, `{"action":"freeze"}`); text(t, got["error"]) != "unsupported" || !strings.HasPrefix(text(t, got["message"]), "frame stepping is not available here: this launch has no host-owned control folder") {
		t.Errorf("no control folder: %v", got)
	}
	refused := newFakeFrame()
	refused.runner = func(f *fakeFrame) {
		for name, body := range f.files {
			if strings.HasSuffix(name, ".req") {
				f.put("frostline-time-scale-"+ports.ParseClockDoc(body).Str("id")+".json", `{"ok":false,"code":"core-lacks-d251","error":"no live time page"}`)
			}
		}
	}
	if code, got, _ := refused.serve(t, &mediaCase{}, `{"action":"freeze"}`); text(t, got["error"]) != "unsupported" || code != 12 || !strings.HasPrefix(text(t, got["next"]), "frostline update (a kit with the 4.38 core)") ||
		text(t, got["message"]) != "the freeze did not start: no live time page" {
		t.Errorf("the runner refuses: %v", got)
	}
}

func TestFrameFreezeThatNeverStartsIsWithdrawnOrCancelled(t *testing.T) {
	t.Parallel()
	f := newFakeFrame() // the runner never answers
	code, got, _ := f.serve(t, &mediaCase{}, `{"action":"freeze"}`)
	if text(t, got["error"]) != "timeout" || code != 5 || !strings.Contains(text(t, got["message"]), "did not freeze within 120 s") {
		t.Fatalf("no freeze: %v", got)
	}
	for name := range f.files {
		if strings.HasSuffix(name, ".req") {
			t.Errorf("the request %s was not withdrawn", name)
		}
	}
	g := newFakeFrame() // the runner took the request and is still warming up
	g.runner = func(f *fakeFrame) {
		for name := range f.files {
			if strings.HasSuffix(name, ".req") {
				delete(f.files, name)
			}
		}
	}
	g.serve(t, &mediaCase{}, `{"action":"freeze"}`)
	cancels := 0
	for name := range g.files {
		if strings.HasSuffix(name, ".cancel") {
			cancels++
		}
	}
	if cancels != 1 {
		t.Errorf("a freeze the runner took and never finished leaves one cancel, got %d (%v)", cancels, g.files)
	}
}

func TestFrameStepFreezesFirstAndKeepsTheFramesForTheCaller(t *testing.T) {
	t.Parallel()
	f := newFakeFrame()
	f.cooperative(false)
	code, got, artifacts := f.serve(t, &mediaCase{}, `{"action":"step","n":3,"out":"/home/a/sheet"}`)
	if code != 0 || string(got["froze_first"]) != "true" || string(got["b0_ns"]) != "1000" || string(got["frozen"]) != "true" || string(got["index"]) != "2" ||
		string(got["frame_exact"]) != "true" || string(got["wall_ms_per_frame"]) != "11.0" || string(got["steps_log_complete"]) != "" || string(got["flags"]) != "" {
		t.Fatalf("step: %v (exit %d)", got, code)
	}
	var frames []map[string]json.RawMessage
	if err := json.Unmarshal(got["frames"], &frames); err != nil || len(frames) != 3 {
		t.Fatalf("frames: %v %v", got["frames"], err)
	}
	if text(t, frames[0]["png"]) != "/home/a/sheet/000000.png" || frames[0]["saved"] != nil || string(frames[2]["index"]) != "2" {
		t.Errorf("a frame's png is where the caller's folder will hold it, and the runner's own fields are gone: %v", frames[0])
	}
	if text(t, got["steps_log"]) != "frostline-frame-step-"+text(t, got["id"])+".jsonl" {
		t.Errorf("steps_log: %s", got["steps_log"])
	}
	if len(artifacts) != 1 || artifacts[0].name != "out" || artifacts[0].kind != "out-dir" {
		t.Fatalf("artifacts: %v", artifacts)
	}
	files := untar(t, artifacts[0].body)
	if len(files) != 3 || files["000002.png"] != "\x89PNG-2" {
		t.Errorf("the folder: %v", files)
	}
	if !strings.HasPrefix(text(t, got["id"]), "frz") {
		t.Errorf("id %s", got["id"])
	}
	// the freeze holds: the next step does not freeze again and the keys of a first step are gone
	_, got, _ = f.serve(t, &mediaCase{}, `{"action":"step","no_save":true}`)
	if got["froze_first"] != nil || string(got["index"]) != "0" {
		t.Errorf("a step on a frozen device: %v", got)
	}
	_, got, _ = f.serve(t, &mediaCase{}, `{"action":"step"}`)
	var kept []map[string]json.RawMessage
	_ = json.Unmarshal(got["frames"], &kept)
	if len(kept) != 1 || !strings.HasPrefix(text(t, kept[0]["png"]), "frame-step-frz") || strings.Contains(string(got["steps_log"]), "/s/") {
		t.Errorf("the answer names the frame by its folder, not by a host path: %v", got)
	}
}

func TestFrameStepFlagsFramesThatWereNotExact(t *testing.T) {
	t.Parallel()
	f := newFakeFrame()
	f.cooperative(true)
	_, got, _ := f.serve(t, &mediaCase{}, `{"action":"step","n":4}`)
	var flags []string
	_ = json.Unmarshal(got["flags"], &flags)
	want := []string{"NOT frame-exact: 2 of 4 frames were not presented whole (frames 1, 2)", "NOT frame-exact: 2 of 4 frames were not exact (late x2)"}
	if !slices.Equal(flags, want) || string(got["frame_exact"]) != "false" {
		t.Errorf("flags %q, want %q", flags, want)
	}
	f.sparseLog = true
	delete(f.files, "frostline-frame-step-"+text(t, got["id"])+".jsonl")
	_, got, _ = f.serve(t, &mediaCase{}, `{"action":"step","n":2}`)
	if string(got["steps_log_complete"]) != "false" {
		t.Errorf("a step log that lacks the rows says so: %v", got)
	}
}

func TestFrameStepRefusals(t *testing.T) {
	t.Parallel()
	f := newFakeFrame()
	f.cooperative(false)
	for _, args := range []string{`{"action":"step","n":0}`, `{"action":"step","n":601}`} {
		if code, got, _ := f.serve(t, &mediaCase{}, args); text(t, got["error"]) != "usage" || code != 2 || text(t, got["message"]) != "N is 1..600 frames per step command" {
			t.Errorf("%s: %v", args, got)
		}
	}
	f.put("frostline-frame-step-frz9.status", `{"id":"frz9","state":"frozen","interactive":true,"step":-1}`)
	f.locked["frostline-frame-step-frz9.slot"] = true
	if code, got, _ := f.serve(t, &mediaCase{}, `{"action":"step"}`); text(t, got["error"]) != "busy" || code != 4 || text(t, got["message"]) != "another frame command to this device is running" {
		t.Errorf("a second caller in the slot: %v", got)
	}
	delete(f.locked, "frostline-frame-step-frz9.slot")
	f.put("frostline-frame-step-frz9.cmd", `{"seq":"someone"}`)
	f.runner = nil
	if _, got, _ := f.serve(t, &mediaCase{}, `{"action":"step"}`); text(t, got["error"]) != "busy" || text(t, got["message"]) != "another frame command to this device is waiting" {
		t.Errorf("a command already waiting: %v", got)
	}
	delete(f.files, "frostline-frame-step-frz9.cmd")
	f.put("frostline-frame-step-frz9.status", `{"id":"frz9","state":"stepping","interactive":true,"seq":"c1"}`)
	if _, got, _ := f.serve(t, &mediaCase{}, `{"action":"step"}`); text(t, got["error"]) != "busy" || !strings.Contains(text(t, got["message"]), "a frame command (c1) is still running") {
		t.Errorf("a command still running: %v", got)
	}
}

func TestFrameStepThatTheRunnerRefusesOrEnds(t *testing.T) {
	t.Parallel()
	for _, c := range []struct{ answer, kind, code, text string }{
		{`{"ok":false,"error":"n is too large"}`, "usage", "", "n is too large"},
		{`{"ok":false,"code":"ended","error":"the freeze ended"}`, "device-failed", "ended", "the freeze ended"},
	} {
		f := newFakeFrame()
		f.put("frostline-frame-step-frz2.status", `{"id":"frz2","state":"frozen","interactive":true,"step":-1}`)
		f.runner = func(f *fakeFrame) {
			for name, body := range f.files {
				if strings.HasSuffix(name, ".cmd") {
					delete(f.files, name)
					f.put("frostline-frame-step-frz2.step-"+ports.ParseClockDoc(body).Str("seq")+".json", c.answer)
				}
			}
		}
		if code, got, _ := f.serve(t, &mediaCase{}, `{"action":"step"}`); text(t, got["error"]) != c.kind || text(t, got["message"]) != c.text || (c.code != "" && text(t, got["code"]) != c.code) || code == 0 {
			t.Errorf("%s: %v", c.answer, got)
		}
	}
	over := newFakeFrame()
	over.put("frostline-frame-step-frz3.status", `{"id":"frz3","state":"frozen","interactive":true,"step":-1}`)
	over.runner = func(f *fakeFrame) {
		f.put("frostline-time-scale-frz3.json", `{"ok":true,"resumed":true}`)
	}
	_, got, _ := over.serve(t, &mediaCase{}, `{"action":"step"}`)
	if text(t, got["error"]) != "device-failed" || text(t, got["code"]) != "ended" || !strings.Contains(text(t, got["message"]), "the freeze ended before this step ran (it was resumed)") || got["take"] == nil {
		t.Errorf("a freeze that ended: %v", got)
	}
}

func TestFrameStepThatNeverAnswersStallsAndWithdrawsItsCommand(t *testing.T) {
	t.Parallel()
	f := newFakeFrame()
	f.put("frostline-frame-step-frz4.status", `{"id":"frz4","state":"frozen","interactive":true,"step":-1}`)
	code, got, _ := f.serve(t, &mediaCase{}, `{"action":"step"}`)
	if text(t, got["error"]) != "timeout" || code != 5 || !strings.Contains(text(t, got["message"]), "the frozen device made no frame for 90 s; the command was withdrawn") || text(t, got["next"]) != "frostline frame resume" {
		t.Errorf("a stalled device: %v", got)
	}
	if f.Exists("frostline-frame-step-frz4.cmd") {
		t.Error("the command was left for the runner")
	}
	// a runner that dies under the wait ends it at once
	g := newFakeFrame()
	g.put("frostline-frame-step-frz5.status", `{"id":"frz5","state":"frozen","interactive":true,"step":-1}`)
	g.runner = func(f *fakeFrame) { f.alive = ports.AliveNo }
	_, got, _ = g.serve(t, &mediaCase{}, `{"action":"step"}`)
	if text(t, got["error"]) != "gone" || text(t, got["code"]) != "runner-gone" {
		t.Errorf("a runner that died: %v", got)
	}
}

func TestFrameResumeGivesTheClockBack(t *testing.T) {
	t.Parallel()
	f := newFakeFrame()
	f.cooperative(false)
	_, got, _ := f.serve(t, &mediaCase{}, `{"action":"resume"}`)
	if string(got["frozen"]) != "false" || string(got["already"]) != "true" {
		t.Errorf("a device that is live: %v", got)
	}
	f.serve(t, &mediaCase{}, `{"action":"freeze"}`)
	code, got, _ := f.serve(t, &mediaCase{}, `{"action":"resume"}`)
	if code != 0 || string(got["frozen"]) != "false" || string(got["frames"]) != "7" || string(got["presented"]) != "6" || string(got["expected"]) != "7" || string(got["exact"]) != "5" ||
		string(got["frame_exact"]) != "false" || string(got["released"]) != "true" || text(t, got["clock"]) != "live" || string(got["ok"]) != "true" {
		t.Errorf("resume: %v (exit %d)", got, code)
	}
	take := newFakeFrame()
	take.put("frostline-frame-step-take1.status", `{"id":"take1","state":"paused"}`)
	if code, got, _ = take.serve(t, &mediaCase{}, `{"action":"resume"}`); text(t, got["error"]) != "busy" || code != 4 {
		t.Errorf("a take's hold is not this verb's to end: %v", got)
	}
	bad := newFakeFrame()
	bad.put("frostline-frame-step-frz6.status", `{"id":"frz6","state":"frozen","interactive":true,"step":-1}`)
	bad.runner = func(f *fakeFrame) {
		for name := range f.files {
			if strings.HasSuffix(name, ".cmd") {
				delete(f.files, name)
				f.put("frostline-time-scale-frz6.json", `{"ok":false,"clock":"unknown","error":"the clock was not released","inexact":["a"]}`)
			}
		}
	}
	if code, got, _ = bad.serve(t, &mediaCase{}, `{"action":"resume"}`); string(got["ok"]) != "false" || text(t, got["error"]) != "device-failed" ||
		text(t, got["message"]) != "the device was not given back cleanly: the clock was not released" {
		t.Errorf("a clock that was not released: %v (exit %d)", got, code)
	}
}

// What a caller does not own is not theirs to freeze: another member's device, and a code-mode run of another member.
func TestFrameRefusesWhatIsNotTheCallers(t *testing.T) {
	t.Parallel()
	w := reviewWorld(nil)
	w.Owners["bobdev"] = "bob"
	f := newFakeFrame()
	f.cooperative(false)
	verbs := f.frameVerbs(w)
	reply, got, _ := (&mediaCase{account: "alice", device: "bobdev"}).serve(t, verbs, "frame", `{"action":"freeze"}`)
	if text(t, got["error"]) != "permission" || reply.Code != 2 || len(f.files) != 0 {
		t.Errorf("another member's device: %v (exit %d, files %v)", got, reply.Code, f.files)
	}
	f.owner = "bob"
	reply, got, _ = (&mediaCase{account: "alice", owner: true}).serve(t, verbs, "frame", `{"action":"freeze"}`)
	if text(t, got["error"]) != "permission" || reply.Code != 2 || len(f.files) != 0 {
		t.Errorf("another member's run: %v (exit %d)", got, reply.Code)
	}
}

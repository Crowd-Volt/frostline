package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/nextstep"
	"frostline/domain/principal"
	"frostline/domain/room"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// fakeTake is one recording in the custody of the test: a folder, and what was done with it.
type fakeTake struct {
	check    error
	sendErr  error
	stuck    error // Discard's answer
	custody  *fakeTakes
	dir      string
	sent     int
	exported bool
	closed   bool
	waited   bool // a call waits for it: started without --background
}

func (t *fakeTake) Path() string     { return t.dir }
func (t *fakeTake) Check() error     { return t.check }
func (t *fakeTake) Exported() bool   { return t.exported }
func (t *fakeTake) Instance() string { return "one" }
func (t *fakeTake) Foreground() bool { return t.waited }
func (t *fakeTake) Close()           { t.closed = true }
func (t *fakeTake) Send(_ context.Context, _ *service.Request) error {
	t.sent++
	t.exported = t.sendErr == nil
	return t.sendErr
}
func (t *fakeTake) Discard(context.Context) error { t.custody.discarded++; return t.stuck }

type fakeTakes struct {
	take      *fakeTake
	beginErr  error
	openErr   error
	began     int
	opened    int
	discarded int
}

func (f *fakeTakes) Take(_ context.Context, _ *service.Request, fresh bool) (Take, error) {
	if fresh {
		f.began++
		return f.take, f.beginErr
	}
	f.opened++
	if f.openErr != nil {
		return nil, f.openErr
	}
	return f.take, nil
}

type fakeRecordSteps struct {
	err    error
	got    *ports.RecordIn
	answer ports.StopAnswer
	phase  string
	target ports.RunAs
}

func (f *fakeRecordSteps) Start(_ context.Context, t ports.RunAs, in *ports.RecordIn) (ports.StopAnswer, error) {
	f.phase, f.got, f.target = "start", in, t
	return f.answer, f.err
}

func (f *fakeRecordSteps) Run(_ context.Context, t ports.RunAs, in *ports.RecordIn) (ports.StopAnswer, error) {
	f.phase, f.got, f.target = "run", in, t
	return f.answer, f.err
}

type fakeFolders struct {
	liveErr  error
	stopErr  error
	live     ports.StopAnswer
	alive    *bool
	summary  ports.StopAnswer
	session  string
	dir      string
	already  bool
	complete bool
	kept     bool
}

func (f *fakeFolders) Live(dir string) (ports.StopAnswer, string, error) {
	f.dir = dir
	return f.live, f.session, f.liveErr
}

func (f *fakeFolders) Alive(string) (bool, bool) {
	if f.alive == nil {
		return false, false
	}
	return *f.alive, true
}

func (f *fakeFolders) Stop(_ context.Context, dir string, _ time.Duration) (ports.StopAnswer, bool, error) {
	f.dir = dir
	return f.summary, f.already, f.stopErr
}
func (f *fakeFolders) Complete(string) bool { return f.complete }
func (f *fakeFolders) Kept(string) bool     { return f.kept }

type recordHarness struct {
	*downHarness
	steps   *fakeRecordSteps
	folders *fakeFolders
	takes   *fakeTakes
	record  *Record
	events  []wire.Event
	remote  bool // the call comes from a serve or MCP token
}

const callerPath = "/caller/take"

func newRecord(t *testing.T, docs map[string]string) *recordHarness {
	t.Helper()
	h := &recordHarness{downHarness: newDown(t, docs), steps: &fakeRecordSteps{}, folders: &fakeFolders{}}
	private := filepath.Join(t.TempDir(), "take-1")
	h.takes = &fakeTakes{take: &fakeTake{dir: private}}
	h.takes.take.custody = h.takes
	down := h.down()
	h.record = &Record{Steps: h.steps, Folders: h.folders, Takes: h.takes, Sessions: h, Reads: down.Reads}
	return h
}

func (h *recordHarness) output() string { return filepath.Join(h.takes.take.dir, "output") }

func recordArgs(t *testing.T, raw string) service.Args {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.NativeDecoders(&cat)["record"](json.RawMessage(raw))
	if err != nil {
		t.Fatal(err)
	}
	return args
}

func (h *recordHarness) request(raw string, mode wire.OutputMode, out, errOut io.Writer) *service.Request {
	h.t.Helper()
	return &service.Request{
		Caller: service.Caller{Principal: principal.Principal{Account: "alice", UID: 1001}},
		Stdout: out,
		Stderr: errOut,
		Output: mode,
		Args:   recordArgs(h.t, raw),
		Device: "d1",
		Env:    map[string]string{"LANG": "C.UTF-8"},
		Remote: h.remote,
		Event:  func(e wire.Event) error { h.events = append(h.events, e); return nil },
	}
}

// call runs one record call as alice on device d1 and returns the reply, what it printed on each stream, and the decoded answer.
func (h *recordHarness) call(raw string, mode wire.OutputMode) (service.Reply, string, string, map[string]any) {
	h.t.Helper()
	var out, errOut bytes.Buffer
	reply, err := h.record.Handle(h.t.Context(), h.request(raw, mode, &out, &errOut))
	if err != nil {
		h.t.Fatal(err)
	}
	var obj map[string]any
	if mode == wire.OutputJSON {
		line := strings.TrimSpace(out.String())
		if line == "" {
			line = strings.TrimSpace(errOut.String())
		}
		if err := json.Unmarshal([]byte(line), &obj); err != nil {
			h.t.Fatalf("the answer is not JSON: %q %q (%v)", out.String(), errOut.String(), err)
		}
	}
	return reply, out.String(), errOut.String(), obj
}

func doc(t *testing.T, v map[string]any) ports.StopAnswer {
	t.Helper()
	out := ports.StopAnswer{}
	for k, item := range v {
		b, err := json.Marshal(item)
		if err != nil {
			t.Fatal(err)
		}
		out[k] = b
	}
	return out
}

func liveDocs() map[string]string { return map[string]string{"d1": liveDoc} }

// The CLI's own words for the takes it refuses before anything starts (lab 4 oracle, 4.38.7), with the time block it adds.
func TestStartRefusesWhatTheTakeCannotBeAsTheCLIDid(t *testing.T) {
	cases := []struct {
		raw     string
		message string
		extra   string
		timed   bool
	}{
		{`{"out":"/caller/x","seconds":5000}`, "--seconds 5000.0 exceeds the 1200 host seconds a take may last", "host_cap_s", true},
		{`{"out":"/caller/x","seconds":"wall:1201s"}`, "--seconds wall:1201s exceeds the 1200 host seconds a take may last", "host_cap_s", true},
		{`{"out":"/caller/x","region":"1,2","seconds":1}`, "--region x,y,w,h (points)", "", false},
		{`{"out":"/caller/x","region":"nan,0,10,10","seconds":1}`, "--region x,y,w,h (points)", "", false},
		{`{"out":"/caller/x","min_frames":0,"seconds":1}`, "--min-frames is 1 or more (the default 1 keeps a take of a still screen; 2 fails it)", "", true},
		{`{"out":"/caller/x","max_mb":4000,"seconds":1}`, "--max-mb must be between 1 and 3840 for core recordings", "", true},
		{`{"out":"/caller/x","owner":"abc","seconds":1}`, "--owner is PID:START_TICKS (field 22 of /proc/PID/stat)", "", true},
		{`{"out":"/caller/x","element":"A","rect":"1,2,3,4","seconds":1}`, "choose one crop target, with PNG frames and without --region", "", false},
		{`{"out":"/caller/x","scale":"4","seconds":1}`, "--scale native|1|2|3", "", true},
		{`{"out":"/caller/x","native":true,"region":"1,2,3,4","seconds":1}`, "--region is not supported with --native", "", true},
	}
	for _, tc := range cases {
		t.Run(tc.message, func(t *testing.T) {
			h := newRecord(t, liveDocs())
			reply, _, _, obj := h.call(tc.raw, wire.OutputJSON)
			if reply.Code != 2 || obj["error"] != "usage" || obj["message"] != tc.message || obj["ok"] != false || obj["cmd"] != "record" {
				t.Fatalf("exit %d: %v", reply.Code, obj)
			}
			if _, has := obj["time"]; has != tc.timed {
				t.Fatalf("time block: %v", obj)
			}
			if tc.extra != "" && obj[tc.extra] != float64(1200) {
				t.Fatalf("%s: %v", tc.extra, obj)
			}
			if h.takes.began != 0 || h.steps.got != nil {
				t.Fatal("a refused take must not make a take or start a step")
			}
		})
	}
}

func TestTheRefusedSecondsShowInTheTimeBlock(t *testing.T) {
	h := newRecord(t, liveDocs())
	_, _, _, obj := h.call(`{"out":"/caller/x","seconds":5000}`, wire.OutputJSON)
	want := `{"app_ms":5000000.0,"wall_ms":5000000.0,"given":"5000.0"}`
	got, _ := json.Marshal(asMap(asMap(obj["time"])["durations"])["seconds"])
	var a, b map[string]any
	if json.Unmarshal(got, &a) != nil || json.Unmarshal([]byte(want), &b) != nil || a["given"] != b["given"] || a["app_ms"] != b["app_ms"] {
		t.Fatalf("durations %s", got)
	}
}

// A take on a device with no running app says why nothing is running, with the exit and next step of the class.
func TestStartOnADeviceWithNoAppIsNoSession(t *testing.T) {
	for name, docs := range map[string]map[string]string{"never started": {}, "ended": {"d1": endedDoc}} {
		t.Run(name, func(t *testing.T) {
			h := newRecord(t, docs)
			reply, _, _, obj := h.call(`{"out":"/caller/x","seconds":2}`, wire.OutputJSON)
			if reply.Code != 3 || obj["error"] != "no-session" || !strings.HasPrefix(answerText(obj["message"]), "no app is running") || obj["next"] == "" {
				t.Fatalf("exit %d: %v", reply.Code, obj)
			}
			if h.takes.began != 0 {
				t.Fatal("no take is made for a device with nothing running")
			}
		})
	}
}

func TestBackgroundStartAsksTheStepAndAnswersWithTheCallersPath(t *testing.T) {
	h := newRecord(t, liveDocs())
	private := h.output()
	h.steps.answer = doc(t, map[string]any{"ok": true, "pid": 4711, "out": private, "stop": "frostline record --stop " + private,
		"status": "frostline record --status " + private + "   (frames written)", "error": nil})
	reply, _, _, obj := h.call(`{"out":"`+callerPath+`","background":true,"seconds":20}`, wire.OutputJSON)
	if reply.Code != 0 || obj["ok"] != true || obj["out"] != callerPath || obj["stop"] != "frostline record --stop "+callerPath || obj["pid"] != float64(4711) {
		t.Fatalf("exit %d: %v", reply.Code, obj)
	}
	if strings.Contains(answerText(obj["status"]), private) {
		t.Fatalf("the take's private folder shows in the answer: %v", obj)
	}
	if h.steps.phase != "start" || h.steps.got.Work != h.takes.take.dir || h.steps.got.Commit == nil {
		t.Fatalf("step %q in %+v", h.steps.phase, h.steps.got)
	}
	for _, word := range h.steps.got.Argv {
		if word == "--background" || word == "--stop" || word == "--status" {
			t.Fatalf("the action is the step's own, not a word: %v", h.steps.got.Argv)
		}
	}
	if h.steps.target.Device != "d1" || h.takes.discarded != 0 || h.takes.take.sent != 0 || !h.takes.take.closed {
		t.Fatalf("target %+v discarded %d sent %d closed %t", h.steps.target, h.takes.discarded, h.takes.take.sent, h.takes.take.closed)
	}
}

func TestACommitCheckIsTheCallsThenTheTakesSession(t *testing.T) {
	h := newRecord(t, liveDocs())
	h.steps.answer = doc(t, map[string]any{"ok": true, "pid": 1})
	h.call(`{"out":"`+callerPath+`","background":true}`, wire.OutputJSON)
	if err := h.steps.got.Commit(); err != nil {
		t.Fatalf("both hold: %v", err)
	}
	h.takes.take.check = errors.New("the session changed")
	if err := h.steps.got.Commit(); err == nil {
		t.Fatal("a take whose session is no longer the device's must not start its step")
	}
}

func TestAStepThatCouldNotBeCommittedIsRefusedAndLeavesNothing(t *testing.T) {
	h := newRecord(t, liveDocs())
	h.steps.err = ports.ErrNotCommitted
	reply, _, _ := h.recordCallNoJSON(`{"out":"` + callerPath + `","background":true}`)
	if reply.Code != principal.RefusedExit || reply.Started || h.takes.discarded != 1 {
		t.Fatalf("reply %+v discarded %d", reply, h.takes.discarded)
	}
}

// answerText, asMap and asList read an answer's value as the type it should have (the zero value when it has not).
func answerText(v any) string { s, _ := v.(string); return s }

func asMap(v any) map[string]any { m, _ := v.(map[string]any); return m }

func asList(v any) []any { l, _ := v.([]any); return l }

func (h *recordHarness) recordCallNoJSON(raw string) (service.Reply, string, string) {
	h.t.Helper()
	var out, errOut bytes.Buffer
	c := &service.Request{
		Caller: service.Caller{Principal: principal.Principal{Account: "alice", UID: 1001}},
		Stdout: &out,
		Stderr: &errOut,
		Output: wire.OutputJSON,
		Args:   recordArgs(h.t, raw),
		Device: "d1",
	}
	reply, err := h.record.Handle(h.t.Context(), c)
	if err != nil {
		h.t.Fatal(err)
	}
	return reply, out.String(), errOut.String()
}

func TestABackgroundStartThatFailedLeavesNoTake(t *testing.T) {
	h := newRecord(t, liveDocs())
	h.steps.err = &ports.StopFailure{Class: "disk", Message: "less than --max-mb + 2 GB free under /x", Fields: map[string]json.RawMessage{"next": json.RawMessage(`"frostline gc --dry-run"`)}}
	reply, _, _, obj := h.call(`{"out":"`+callerPath+`","background":true,"seconds":20}`, wire.OutputJSON)
	if reply.Code != 9 || obj["error"] != "disk" || obj["next"] != "frostline gc --dry-run" || h.takes.discarded != 1 {
		t.Fatalf("exit %d discarded %d: %v", reply.Code, h.takes.discarded, obj)
	}
}

func TestForegroundTakeIsHandedToTheCallerAndKept(t *testing.T) {
	h := newRecord(t, liveDocs())
	private := h.output()
	h.steps.answer = doc(t, map[string]any{"ok": true, "kept": 8, "fps": 9.45, "out": private, "video": private + "/video.mp4", "seconds": 2.0,
		"time": map[string]any{"base": "app", "scale": 1, "durations": map[string]any{"seconds": map[string]any{"app_ms": 2000.0, "wall_ms": 2000.0, "given": "2.0"}}}})
	reply, _, errOut, obj := h.call(`{"out":"`+callerPath+`","seconds":2,"video":true}`, wire.OutputJSON)
	if reply.Code != 0 || obj["ok"] != true || obj["out"] != callerPath || obj["video"] != callerPath+"/video.mp4" || obj["kept"] != float64(8) {
		t.Fatalf("exit %d: %v %s", reply.Code, obj, errOut)
	}
	if h.steps.phase != "run" || h.steps.got.Stderr == nil || h.takes.take.sent != 1 || h.takes.discarded != 0 { // sent is not arrived: the caller says that
		t.Fatalf("phase %q sent %d discarded %d", h.steps.phase, h.takes.take.sent, h.takes.discarded)
	}
	if _, has := obj["time"]; !has || obj["cmd"] != "record" {
		t.Fatalf("the answer has the call's own time: %v", obj)
	}
}

// lab 5 r6: a take in which nothing moved is `still` (exit 17): the take is whole, it is handed over, and the answer is a failure.
func TestAStillTakeIsKeptAndHandedOverWithExit17(t *testing.T) {
	h := newRecord(t, liveDocs())
	h.folders.complete = true
	h.steps.err = &ports.StopFailure{Class: "still", Message: "the take has 17 frames, fewer than --min-frames 50", Fields: map[string]json.RawMessage{
		"out": mustRaw(h.output()), "kept": json.RawMessage(`17`), "failure": json.RawMessage(`{"kind":"still"}`)}}
	reply, _, _, obj := h.call(`{"out":"`+callerPath+`","seconds":2,"min_frames":50}`, wire.OutputJSON)
	if reply.Code != 17 || obj["error"] != "still" || obj["out"] != callerPath || obj["kept"] != float64(17) || obj["ok"] != false {
		t.Fatalf("exit %d: %v", reply.Code, obj)
	}
	if obj["next"] != nil || !strings.Contains(answerText(obj["hint"]), "--start-on-motion") || h.takes.take.sent != 1 {
		t.Fatalf("next %v, hint %v, sent %d", obj["next"], obj["hint"], h.takes.take.sent)
	}
}

// A take that failed before it wrote anything has nothing to hand over: it is let go and the failure says why.
func TestAForegroundTakeThatNeverStartedLeavesNoTake(t *testing.T) {
	h := newRecord(t, liveDocs())
	h.steps.err = &ports.StopFailure{Class: "capture-start", Message: "the recorder could not start", Fields: map[string]json.RawMessage{}}
	reply, _, _, obj := h.call(`{"out":"`+callerPath+`","seconds":2}`, wire.OutputJSON)
	if reply.Code != 1 || obj["error"] != "capture-start" || h.takes.take.sent != 0 || h.takes.discarded != 1 {
		t.Fatalf("exit %d sent %d discarded %d: %v", reply.Code, h.takes.take.sent, h.takes.discarded, obj)
	}
}

func TestAnArtifactThatCouldNotBePublishedKeepsTheTake(t *testing.T) {
	h := newRecord(t, liveDocs())
	h.steps.answer = doc(t, map[string]any{"ok": true, "kept": 1})
	h.takes.take.sendErr = errors.New("publish refused")
	var errOut bytes.Buffer
	c := &service.Request{
		Caller: service.Caller{Principal: principal.Principal{Account: "alice", UID: 1001}},
		Stdout: &bytes.Buffer{},
		Stderr: &errOut,
		Output: wire.OutputJSON,
		Args:   recordArgs(t, `{"out":"`+callerPath+`","seconds":2}`),
		Device: "d1",
	}
	reply, err := h.record.Handle(t.Context(), c)
	if err != nil || reply.Code != 125 || h.takes.discarded != 0 {
		t.Fatalf("reply %+v err %v discarded %d", reply, err, h.takes.discarded)
	}
}

func TestTheCustodyRefusalsAreTheCLIsWords(t *testing.T) {
	for name, tc := range map[string]struct {
		err   error
		class string
		text  string
		exit  int
	}{
		"folder taken": {ErrTakeExists, "ownership", "recording evidence already exists; use a new output directory", 1},
		"no room":      {ErrTakeSpace, "disk", "no room for another recording", 9},
		"session":      {ErrTakeSession, "session", "source session changed", 3},
	} {
		t.Run(name, func(t *testing.T) {
			h := newRecord(t, liveDocs())
			h.takes.beginErr = tc.err
			reply, _, _, obj := h.call(`{"out":"`+callerPath+`","background":true}`, wire.OutputJSON)
			if reply.Code != tc.exit || obj["error"] != tc.class || !strings.Contains(answerText(obj["message"]), tc.text) || obj["next"] == "" {
				t.Fatalf("exit %d: %v", reply.Code, obj)
			}
			if h.steps.got != nil {
				t.Fatal("no step starts without a take")
			}
		})
	}
}

// The box lets go of a take that a call waited for when its caller says that the files are written, by the name the call was told, and at
// no other word; a take started with --background is never let go so.
func TestOnlyTheCallersWordLetsAForegroundTakeGo(t *testing.T) {
	word := func(name string) string { return `{"out":"` + callerPath + `","received":"` + name + `"}` }
	h := newRecord(t, liveDocs())
	h.steps.answer = doc(t, map[string]any{"ok": true, "kept": 1})
	h.takes.take.waited = true
	if reply, _, _, obj := h.call(word("one"), wire.OutputJSON); reply.Code != 2 || h.takes.discarded != 0 {
		t.Fatalf("let go before it was handed over: exit %d %v", reply.Code, obj)
	}
	h.call(`{"out":"`+callerPath+`","seconds":2}`, wire.OutputJSON)
	if len(h.events) != 1 || h.events[0].Kind != wire.EventTake || string(h.events[0].Data) != `{"instance":"one"}` || h.takes.discarded != 0 {
		t.Fatalf("the caller was told %v, discarded %d", h.events, h.takes.discarded)
	}
	if reply, _, _, obj := h.call(word("another"), wire.OutputJSON); reply.Code != 2 || obj["error"] != "not-found" || h.takes.discarded != 0 {
		t.Fatalf("another take's name: exit %d %v", reply.Code, obj)
	}
	h.takes.take.stuck = errors.New("a recorder has it")
	if _, err := h.record.Handle(t.Context(), h.request(word("one"), wire.OutputJSON, io.Discard, io.Discard)); err == nil {
		t.Fatal("a take that was not removed is said to be")
	}
	h.takes.take.stuck, h.takes.discarded = nil, 0
	if reply, _, _, obj := h.call(word("one"), wire.OutputJSON); reply.Code != 0 || obj["received"] != true || h.takes.discarded != 1 {
		t.Fatalf("its own name: exit %d %v", reply.Code, obj)
	}
	if reply, _, _, _ := h.call(`{"out":"`+callerPath+`","received":"one","stop":true}`, wire.OutputJSON); reply.Code != 2 {
		t.Fatalf("two actions at once: exit %d", reply.Code)
	}
	h.takes.take.waited, h.events = false, nil
	h.folders.summary = doc(t, map[string]any{"kept": 1})
	h.call(`{"out":"`+callerPath+`","background":true}`, wire.OutputJSON)
	h.call(`{"out":"`+callerPath+`","stop":true}`, wire.OutputJSON)
	if reply, _, _, _ := h.call(word("one"), wire.OutputJSON); reply.Code != 2 || h.takes.discarded != 1 || len(h.events) != 0 {
		t.Fatalf("a background take: exit %d, discarded %d, told %v", reply.Code, h.takes.discarded, h.events)
	}
}

// A take whose recorder was cut off with frames on the disk is handed over with the failure; one that has none goes at once.
func TestATakeCutOffWithFramesIsHandedOver(t *testing.T) {
	for kept, want := range map[bool][2]int{true: {1, 0}, false: {0, 1}} {
		h := newRecord(t, liveDocs())
		h.steps.err, h.folders.kept = errors.New("signal: killed"), kept
		reply, _, _, _ := h.call(`{"out":"`+callerPath+`","seconds":2}`, wire.OutputJSON)
		if got := [2]int{h.takes.take.sent, h.takes.discarded}; reply.Code == 0 || got != want {
			t.Errorf("frames on the disk %t: exit %d, sent and discarded %v, want %v", kept, reply.Code, got, want)
		}
	}
}

// A take that could not be sent, and a name that an uncollected take holds, are answered with the command that returns the recording.
func TestARecordingThatDidNotArriveIsNamedWithItsCommand(t *testing.T) {
	h := newRecord(t, liveDocs())
	h.steps.answer = doc(t, map[string]any{"ok": true, "kept": 1})
	h.takes.take.sendErr = errors.New("write " + h.takes.take.dir + "/artifact.tar: broken pipe")
	_, _, errOut, _ := h.call(`{"out":"/caller/my take","seconds":2}`, wire.OutputHuman)
	if !strings.Contains(errOut, "the recording is kept on the box: frostline --device d1 record --stop '/caller/my take' returns it") || strings.Contains(errOut, h.takes.take.dir) {
		t.Fatalf("not sent: %s", errOut)
	}
	over, cancel := context.WithCancel(t.Context())
	cancel()
	var said bytes.Buffer
	reply, err := h.record.Handle(over, h.request(`{"out":"/caller/my take","seconds":2}`, wire.OutputHuman, io.Discard, &said))
	if err != nil || reply.Err == nil || !strings.Contains(string(reply.Err.Data), `"next":"frostline --device d1 record --stop '/caller/my take'"`) ||
		!strings.Contains(said.String(), "the call was interrupted; the recording is kept") {
		t.Fatalf("its call was cancelled: %+v %v %s", reply, err, said.String())
	}
	made := time.Date(2026, 12, 22, 18, 31, 5, 0, time.UTC)
	for device, want := range map[string]string{"": "frostline --device d1 record --status '/caller/my take'", "d2": "frostline --device d2 record --status '/caller/my take'"} {
		h.takes.beginErr = &TakeKeptError{Device: device, Made: made}
		reply, _, _, obj := h.call(`{"out":"/caller/my take","seconds":2}`, wire.OutputJSON)
		if next := answerText(obj["next"]); reply.Code == 0 || obj["error"] != "ownership" || next != want || !errors.Is(h.takes.beginErr, ErrTakeExists) ||
			!strings.HasPrefix(answerText(obj["hint"]), "record into another folder. If the recording on the box is yours") ||
			!strings.Contains(answerText(obj["message"]), "made 2026-12-22 18:31:05 UTC, and nothing said that it arrived. It may come from another machine") {
			t.Errorf("the name is held on %q: exit %d %v", device, reply.Code, obj)
		}
	}
}

// The capture step does not count the app's layer export against --max-mb, so a take that keeps one (--layers, and what implies them)
// has room for it in its hold.
func TestATakeThatKeepsItsLayersHoldsRoomForThem(t *testing.T) {
	mb, yes, some, slow := int64(512), true, "0,0,10,10", int64(4)
	plain := room.SizeTake(TakeAsk(&schema.RecordArgs{MaxMb: &mb}), TakeCapMB, TakeCapFrames)
	for name, args := range map[string]*schema.RecordArgs{
		"--layers":  {MaxMb: &mb, Layers: &yes},
		"--slowmo":  {MaxMb: &mb, Slowmo: &slow},
		"--element": {MaxMb: &mb, Element: &some},
		"--rect":    {MaxMb: &mb, Rect: &some},
	} {
		if got := room.SizeTake(TakeAsk(args), TakeCapMB, TakeCapFrames); plain.MB != 512 || got.MB <= plain.MB {
			t.Errorf("%s is held at %d MB, a take without layers at %d", name, got.MB, plain.MB)
		}
	}
}

// #3010: a take refused room says which limit it would pass, what holds the room and this call's ask, in the budget's words, with a
// way out a recording has (not an upload's "fewer --same-path folders") and why the disk need not be full. A stop refused room for
// the take's tar keeps the take, to stop again, and is not told to record less: it is recorded.
func TestARecordingRefusedRoomNamesTheShareItsUseAndTheAsk(t *testing.T) {
	share := &room.Refusal{Cause: errors.New("archive would exceed caller or box storage limits"), Step: room.Smaller(),
		What: "your account would hold more than its 20.0 GiB share of the box: recordings 18.0 GiB, this call 2.6 GiB"}
	const pack = "`app remove` with a name of the list frees room"
	device := *share // the budget's way out could remove the very recording that is being stopped
	device.Step, device.Removes = nextstep.Words("a new start of d1 frees it"), true
	for name, tc := range map[string]struct {
		set               func(h *recordHarness, err error)
		refused           *room.Refusal
		body, words, hint string
	}{
		"start": {func(h *recordHarness, err error) { h.takes.beginErr = err }, share,
			`{"out":"` + callerPath + `","background":true}`, "there is no room for another recording of yours: your account would hold",
			"record a take that holds less, with --seconds or --max-mb"},
		"stop": {func(h *recordHarness, err error) { h.takes.take.sendErr = err }, share,
			`{"out":"` + callerPath + `","seconds":2}`, "there is no room to pack the stopped recording for you (it is kept", pack},
		"stop, the room is in recordings that ended": {func(h *recordHarness, err error) { h.takes.take.sendErr = err }, &device,
			`{"out":"` + callerPath + `","seconds":2}`, "there is no room to pack the stopped recording for you (it is kept", pack},
	} {
		t.Run(name, func(t *testing.T) {
			h := newRecord(t, liveDocs())
			h.steps.answer = doc(t, map[string]any{"ok": true, "kept": 1})
			tc.set(h, fmt.Errorf("%w: %w", ErrTakeSpace, tc.refused))
			reply, _, _, obj := h.call(tc.body, wire.OutputJSON)
			message := answerText(obj["message"])
			if reply.Code != 9 || obj["error"] != "disk" || !strings.Contains(message, tc.words) ||
				!strings.Contains(message, "recordings 18.0 GiB, this call 2.6 GiB") || strings.Contains(message, "on this box") ||
				!strings.HasPrefix(answerText(obj["hint"]), tc.hint) || obj["why"] != recordRoomWhy {
				t.Fatalf("exit %d: %v", reply.Code, obj)
			}
			if or, _ := obj["or"].([]any); tc.hint == pack && (obj["next"] != "frostline app list" || len(or) != 1 || or[0] != "frostline --device d1 record --stop "+callerPath) {
				t.Fatalf("the way to the kept recording: %v", obj)
			}
			if h.takes.discarded != 0 {
				t.Fatal("a take refused room was let go")
			}
			_, _, errOut, _ := h.call(tc.body, wire.OutputHuman)
			if strings.Contains(errOut, "Launches need free space") || !strings.Contains(errOut, recordRoomWhy) {
				t.Fatalf("human text %q", errOut)
			}
		})
	}
}

// What a stop or a status of a folder that is no take of the caller's says: the oracle's words, not-found, exit 2.
func TestNoRecordingAtTheFolderIsNotFoundWithExit2(t *testing.T) {
	for _, action := range []string{"stop", "status"} {
		h := newRecord(t, liveDocs())
		h.takes.openErr = ErrTakeNone
		reply, _, _, obj := h.call(`{"out":"/tmp/rb-none","`+action+`":true}`, wire.OutputJSON)
		if reply.Code != 2 || obj["error"] != "not-found" || obj["message"] != "no recording at /tmp/rb-none (no running take of yours, no finished one)" ||
			obj["next"] != "frostline record --help" || !strings.Contains(answerText(obj["hint"]), "the same folder with --stop ends it") {
			t.Fatalf("%s: exit %d: %v", action, reply.Code, obj)
		}
	}
	h := newRecord(t, liveDocs())
	h.takes.openErr = ErrTakeBusy
	if reply, _, _, obj := h.call(`{"out":"/tmp/rb-none","stop":true}`, wire.OutputJSON); reply.Err == nil || reply.Err.Code != wire.CodeBusy || obj["error"] != "busy" || obj["next"] != "frostline --device d1 record --status /tmp/rb-none" {
		t.Fatalf("one in use: %+v %v", reply, obj)
	}
	h.takes.openErr = ErrTakeForeground
	if reply, _, _, obj := h.call(`{"out":"/tmp/rb-none","stop":true}`, wire.OutputJSON); reply.Err == nil || reply.Err.Code != wire.CodeBusy || obj["error"] != "busy" ||
		!strings.Contains(answerText(obj["message"]), "runs in the foreground of another command") || !strings.Contains(answerText(obj["hint"]), "Ctrl-C in that command") {
		t.Fatalf("one that its own call waits for: %+v %v", reply, obj)
	}
	h.takes.openErr = ErrTakeNone
	_, _, errOut, _ := h.call(`{"out":"/tmp/rb-none","stop":true}`, wire.OutputHuman)
	if !strings.Contains(errOut, "No recording at /tmp/rb-none (no running take of yours, no finished one)") || strings.Contains(errOut, "Nothing on screen") ||
		!strings.Contains(errOut, "\n  Next:  frostline record --help\n") {
		t.Fatalf("human text %q", errOut)
	}
}

func TestStatusAnswersWhatTheRecorderLastSaidAndMarksAHandedOverTake(t *testing.T) {
	h := newRecord(t, liveDocs())
	h.folders.live = doc(t, map[string]any{"state": "recording", "frames_written": 12, "seconds": 20.0})
	h.folders.session = "s1"
	reply, _, _, obj := h.call(`{"out":"`+callerPath+`","status":true}`, wire.OutputJSON)
	if reply.Code != 0 || obj["state"] != "recording" || obj["ok"] != true || obj["out"] != callerPath || obj["frames_written"] != float64(12) || obj["already_ended"] != nil {
		t.Fatalf("exit %d: %v", reply.Code, obj)
	}
	if h.folders.dir != h.output() || h.takes.opened != 1 {
		t.Fatalf("status read %q", h.folders.dir)
	}
	h.folders.live = doc(t, map[string]any{"state": "done", "frames_written": 42})
	h.takes.take.exported = true
	_, _, _, obj = h.call(`{"out":"`+callerPath+`","status":true}`, wire.OutputJSON)
	if obj["state"] != "done" || obj["already_ended"] != true {
		t.Fatalf("a take handed over: %v", obj)
	}
}

func TestStatusSaysTheSessionIsOverWhileTheWorkerStillClaimsToRecord(t *testing.T) {
	for name, docs := range map[string]map[string]string{
		"taken down":   {"d1": `{"id":"s1","device":"d1","state":"ended","reason":"down","ended":1050,"supervisor_pid":4242,"supervisor_t":1000}`},
		"ran out":      {"d1": `{"id":"s1","device":"d1","state":"ended","reason":"app bound reached","ended":1050,"supervisor_pid":4242,"supervisor_t":1000}`},
		"started over": {"d1": `{"id":"s2","device":"d1","state":"ready","supervisor_pid":4343,"supervisor_t":1099}`},
		"gone":         {},
	} {
		t.Run(name, func(t *testing.T) {
			h := newRecord(t, docs)
			h.folders.live = doc(t, map[string]any{"state": "recording", "frames_written": 3})
			h.folders.session = "s1"
			_, _, _, obj := h.call(`{"out":"`+callerPath+`","status":true}`, wire.OutputJSON)
			ended, _ := obj["session_ended"].(map[string]any)
			if obj["state"] != "session-ended" || ended == nil || !strings.Contains(answerText(obj["note"]), "frostline record --stop "+callerPath+" returns them") {
				t.Fatalf("%v", obj)
			}
		})
	}
}

func TestARecordingSaysInWordsWhyItsSessionIsOver(t *testing.T) {
	for reason, want := range map[string]string{
		"app exited":        "the app had ended, and nobody started it again",
		"app bound reached": "its --minutes limit ran out",
		"down":              "it was taken down (frostline down)",
		"another reason":    "another reason",
	} {
		if got := sessionWords(reason); got != want {
			t.Errorf("%s: %q, want %q", reason, got, want)
		}
	}
}

func TestStatusSaysTheRecorderIsGoneWhenItsProcessIs(t *testing.T) {
	h := newRecord(t, liveDocs())
	h.folders.live = doc(t, map[string]any{"state": "waiting-for-motion", "frames_written": 3})
	h.folders.session = "s1"
	no := false
	h.folders.alive = &no
	_, _, _, obj := h.call(`{"out":"`+callerPath+`","status":true}`, wire.OutputJSON)
	if obj["state"] != "recorder-gone" || !strings.Contains(answerText(obj["note"]), "frostline record --stop "+callerPath+" returns what is on disk") {
		t.Fatalf("%v", obj)
	}
	h = newRecord(t, liveDocs())
	h.folders.live = doc(t, map[string]any{"state": "recording"})
	h.folders.session = "s1"
	yes := true
	h.folders.alive = &yes
	if _, _, _, obj = h.call(`{"out":"`+callerPath+`","status":true}`, wire.OutputJSON); obj["state"] != "recording" {
		t.Fatalf("a live recorder in a live session records: %v", obj)
	}
}

func TestStatusOfATakeThatHasNotStartedIsNotFound(t *testing.T) {
	h := newRecord(t, liveDocs())
	h.folders.liveErr = ports.ErrNoLive
	reply, _, _, obj := h.call(`{"out":"`+callerPath+`","status":true}`, wire.OutputJSON)
	if reply.Code != 7 || obj["error"] != "not-found" || !strings.Contains(answerText(obj["message"]), "no recording status at "+callerPath+" (live.json)") {
		t.Fatalf("exit %d: %v", reply.Code, obj)
	}
}

func TestStopHandsTheTakeOverAndAnswersItsSummary(t *testing.T) {
	h := newRecord(t, liveDocs())
	h.folders.summary = doc(t, map[string]any{"kept": 41, "fps": 10.48, "encode_status": "complete", "video": h.output() + "/video.mp4"})
	reply, _, _, obj := h.call(`{"out":"`+callerPath+`","stop":true}`, wire.OutputJSON)
	if reply.Code != 0 || obj["ok"] != true || obj["out"] != callerPath || obj["video"] != callerPath+"/video.mp4" || obj["already_ended"] != nil {
		t.Fatalf("exit %d: %v", reply.Code, obj)
	}
	if h.takes.take.sent != 1 || h.takes.discarded != 0 {
		t.Fatalf("a stopped take is kept as handed over: sent %d discarded %d", h.takes.take.sent, h.takes.discarded)
	}
}

func TestAStopOfATakeThatHadEndedSaysNothingWasStopped(t *testing.T) {
	h := newRecord(t, liveDocs())
	h.folders.summary = doc(t, map[string]any{"kept": 41, "already_ended": true})
	h.folders.already = true
	_, _, _, obj := h.call(`{"out":"`+callerPath+`","stop":true}`, wire.OutputJSON)
	if obj["already_ended"] != true || obj["note"] != "this recording had already ended; this is its result (nothing was stopped)" || obj["ok"] != true {
		t.Fatalf("%v", obj)
	}
}

func TestAStopSaysTheWorkersVerdictAndStillHandsOverTheTake(t *testing.T) {
	h := newRecord(t, liveDocs())
	h.folders.summary = doc(t, map[string]any{"kept": 1, "failure": map[string]any{"kind": "still", "message": "the screen never changed"}})
	reply, _, _, obj := h.call(`{"out":"`+callerPath+`","stop":true}`, wire.OutputJSON)
	if reply.Code != 17 || obj["ok"] != false || obj["error"] != "still" || obj["message"] != "the screen never changed" || h.takes.take.sent != 1 {
		t.Fatalf("exit %d sent %d: %v", reply.Code, h.takes.take.sent, obj)
	}
}

func TestAStopOfARecorderThatDiedWithoutFramesIsRecorderGone(t *testing.T) {
	h := newRecord(t, liveDocs())
	h.folders.summary = doc(t, map[string]any{"kept": 0, "frames": 0, "recovered": true, "ended_by": "recorder-gone", "note": "nothing was captured"})
	reply, _, _, obj := h.call(`{"out":"`+callerPath+`","stop":true}`, wire.OutputJSON)
	if reply.Code != 1 || obj["error"] != "recorder-gone" || obj["message"] != "nothing was captured" || obj["ok"] != false {
		t.Fatalf("exit %d: %v", reply.Code, obj)
	}
}

func TestAStopThatCannotBeProvedIsAnOwnershipRefusalThatKeepsTheTake(t *testing.T) {
	h := newRecord(t, liveDocs())
	h.folders.stopErr = &ports.OwnershipError{Message: "stop timed out after 60 s; signal refused; retain recording at " + h.output() + " (recorder process identity changed)"}
	reply, _, _, obj := h.call(`{"out":"`+callerPath+`","stop":true}`, wire.OutputJSON)
	if reply.Code != 1 || obj["error"] != "ownership" || strings.Contains(answerText(obj["message"]), h.output()) || !strings.Contains(answerText(obj["message"]), callerPath) {
		t.Fatalf("exit %d: %v", reply.Code, obj)
	}
	recovery := asMap(asList(obj["recovery"])[0])
	if recovery["state"] != "retained; stop incomplete" || recovery["path"] != callerPath || h.takes.take.sent != 0 || h.takes.discarded != 0 {
		t.Fatalf("%v sent %d discarded %d", recovery, h.takes.take.sent, h.takes.discarded)
	}
}

func TestOnlyOneActionAtATimeAndAFolderToRecordInto(t *testing.T) {
	h := newRecord(t, liveDocs())
	reply, _, _, obj := h.call(`{"out":"`+callerPath+`","stop":true,"background":true}`, wire.OutputJSON)
	if reply.Code != 2 || obj["message"] != "choose one of --background, --stop or --status" {
		t.Fatalf("exit %d: %v", reply.Code, obj)
	}
}

func TestRecordIsRegisteredAsADeviceRead(t *testing.T) {
	native := (&Record{}).Native()
	if native.Name != "record" || native.Repeat != service.ReadOnly || native.Usage == nil {
		t.Fatalf("%+v", native)
	}
	if _, err := service.NewNatives(native); err != nil {
		t.Fatal(err)
	}
}

func TestTheHumanLinesAreWhatRCRecordSaid(t *testing.T) {
	m := status.UnicodeMarks
	join := func(lines []string) string { return strings.Join(lines, "\n") }
	if got := join(recordLines(m, map[string]any{"stop": "frostline record --stop /d", "pid": json.Number("77")})); got != "✓ Recording in the background  (pid 77)\n  Stop  frostline record --stop /d" {
		t.Fatalf("%q", got)
	}
	if got := join(recordLines(m, map[string]any{"state": "recording", "frames_written": json.Number("12")})); got != "✓ Recording recording · 12 frames" {
		t.Fatalf("%q", got)
	}
	done := map[string]any{"kept": json.Number("8"), "fps": json.Number("9.45"), "out": "/tmp/t", "video": "/tmp/t/video.mp4",
		"frame_budget":   map[string]any{"throttled_ms": json.Number("2500"), "recorded_fps_wall": json.Number("11.5")},
		"frame_delivery": map[string]any{"longest_gap_ms": json.Number("1500"), "time_base": "wall"},
		"pace_line":      "a 16x take shows few frames", "pace": map[string]any{"full": false}}
	want := "✓ Recorded 8 frames at 9.45 fps  (/tmp/t)\n  Pace   a 16x take shows few frames\n! Frame sampling throttled for 2.50 s (11.50 recorded fps)\n" +
		"  Longest interval without a recorded frame 1.50 wall s\n  Video  /tmp/t/video.mp4"
	if got := join(recordLines(m, done)); got != want {
		t.Fatalf("%q\nwant %q", got, want)
	}
	unfinished := join(recordLines(m, map[string]any{"kept": json.Number("2"), "out": "/t", "video": "/t/video.unfinished.mp4",
		"encode_status": "unfinished", "why": "the MP4 could not be finished"}))
	if unfinished != "✓ Recorded 2 frames  (/t)\n  Video  /t/video.unfinished.mp4\n! the MP4 could not be finished" {
		t.Fatalf("%q", unfinished)
	}
	if got := join(recordLines(m, map[string]any{"kept": json.Number("2"), "out": "/t", "navigation": status.InstantNavigation})); got != "✓ Recorded 2 frames  (/t)\n! Navigation "+status.InstantNavigation {
		t.Fatalf("%q", got)
	}
	pace := map[string]any{"kept": json.Number("31"), "out": "/tmp/t", "pace_line": "full", "pace": map[string]any{"full": true}}
	if got := join(recordLines(m, pace)); strings.Contains(got, "Pace") {
		t.Fatalf("a take with every frame says nothing of pace: %q", got)
	}
	nowhere := join(recordLines(m, map[string]any{"kept": json.Number("2"), "out": "/t", "video_wanted": true, "why": "ffmpeg is not installed.", "next": "sudo apt install ffmpeg"}))
	if nowhere != "✓ Recorded 2 frames  (/t)\n! No video: ffmpeg is not installed.\n  Next:  sudo apt install ffmpeg" {
		t.Fatalf("%q", nowhere)
	}
}

// the private folder is never a path the caller named, and it never leaves the core in an answer.
func TestAnswersNameTheCallersFolderNeverThePrivateOne(t *testing.T) {
	h := newRecord(t, liveDocs())
	private := h.output()
	h.steps.answer = doc(t, map[string]any{"ok": true, "kept": 1, "out": private, "video": private + "/video.mp4",
		"nested": map[string]any{"list": []any{private + "/frames"}}})
	_, stdout, _, _ := h.call(`{"out":"`+callerPath+`","seconds":1}`, wire.OutputJSON)
	if strings.Contains(stdout, filepath.Dir(private)) {
		t.Fatalf("the private folder shows: %s", stdout)
	}
	_ = os.Getpid
}

// A remote caller (a token) gets the bounded recorder and --video; the options that take scratch space outside the take's charge
// or change the device are a person's at the box.
func TestARemoteCallerIsOfferedTheBoundedRecorder(t *testing.T) {
	h := newRecord(t, liveDocs())
	h.remote = true
	h.steps.answer = doc(t, map[string]any{"ok": true, "kept": 4, "out": h.output()})
	for _, raw := range []string{`{"out":"` + callerPath + `","seconds":2,"video":true,"strip_count":6,"strip_every":0.5}`, `{"out":"` + callerPath + `","background":true,"fps":5,"max_mb":100}`} {
		if reply, _, _, obj := h.call(raw, wire.OutputJSON); reply.Code != 0 || obj["error"] != nil {
			t.Fatalf("%s: exit %d %v", raw, reply.Code, obj)
		}
	}
	for flag, raw := range map[string]string{
		"--native": `{"out":"/caller/x","native":true}`, "--rect": `{"out":"/caller/x","rect":"1,2,3,4"}`, "--element": `{"out":"/caller/x","element":"Go"}`,
		"--owner": `{"out":"/caller/x","background":true,"owner":"1:2"}`, "--layers": `{"out":"/caller/x","layers":true}`,
	} {
		before := h.takes.began
		reply, _, _, obj := h.call(raw, wire.OutputJSON)
		if reply.Code != 2 || obj["error"] != "usage" || !strings.Contains(answerText(obj["message"]), "not offered to a remote caller: "+flag) || h.takes.began != before {
			t.Fatalf("%s: exit %d %v begun %d", flag, reply.Code, obj, h.takes.began)
		}
	}
	h.remote = false
	if reply, _, _, obj := h.call(`{"out":"`+callerPath+`","seconds":2,"native":true}`, wire.OutputJSON); obj["error"] != nil && strings.Contains(answerText(obj["message"]), "remote caller") {
		t.Fatalf("a caller at the box was refused as remote: exit %d %v", reply.Code, obj)
	}
}

// The step works on a private folder and names it in its commands. The caller's folder comes into the words of the command, quoted for its own name.
func TestTheCommandOfARecordingNamesTheCallersFolderAsOneWord(t *testing.T) {
	for folder, word := range map[string]string{"/home/me/my take": "'/home/me/my take'", "/home/me/it's my take": `'/home/me/it'"'"'s my take'`, "/home/me/take": "/home/me/take"} {
		args, _ := json.Marshal(map[string]any{"out": folder, "seconds": 2})
		for _, refused := range []bool{false, true} {
			h := newRecord(t, liveDocs())
			private := h.output()
			said := map[string]any{"next": "frostline --device d1 record analyze " + private + " --element Pay", "or": []string{"frostline app list", "ls " + private},
				"note": "the take is in " + private}
			if refused {
				h.steps.err = &ports.StopFailure{Class: "disk", Message: "full", Fields: doc(t, said)}
			} else {
				said["ok"], said["kept"] = true, 1
				h.steps.answer = doc(t, said)
			}
			_, _, _, obj := h.call(string(args), wire.OutputJSON)
			or, _ := obj["or"].([]any)
			if answerText(obj["next"]) != "frostline --device d1 record analyze "+word+" --element Pay" || len(or) != 2 || or[1] != "ls "+word || answerText(obj["note"]) != "the take is in "+folder {
				t.Errorf("%s (refused: %v): next %v, or %v, note %v", folder, refused, obj["next"], or, obj["note"])
			}
		}
	}
}

// What a run without a phone printed names the folders of the caller too.
func TestTheStageShowsTheCallersFoldersInACommandAsOneWord(t *testing.T) {
	t.Parallel()
	s := &stage{shown: map[string]string{"/srv/stage/products": "/home/me/my products"}}
	got := s.view(`{"message":"no /srv/stage/products/A.app","next":"frostline app add /srv/stage/products/A.app"}` + "\n  Next:  frostline app add /srv/stage/products/A.app\n")
	want := `{"message":"no /home/me/my products/A.app","next":"frostline app add '/home/me/my products/A.app'"}` + "\n  Next:  frostline app add '/home/me/my products/A.app'\n"
	if got != want {
		t.Errorf("%s\nwant %s", got, want)
	}
}

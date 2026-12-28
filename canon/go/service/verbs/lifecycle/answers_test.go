package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service"
)

// answering is a ready phone whose control server serves from the look number serves on (0: never).
type answering struct {
	DownSessions
	changed chan struct{}
	record  map[string]any
	serves  int
	looks   int
	known   bool
}

func (a *answering) Get(context.Context, string) ([]byte, bool, error) {
	raw, err := json.Marshal(a.record)
	return raw, true, err
}

func (a *answering) Changed(string) <-chan struct{} { return a.changed }

func (a *answering) liveness(int, uint64) status.Liveness {
	a.looks++
	l := status.Liveness{BootID: "b", Runs: true}
	if a.known {
		up := make(chan struct{})
		if a.serves > 0 && a.looks >= a.serves {
			close(up)
		}
		l.Serving = up
	}
	return l
}

func readyRecord(more map[string]any) map[string]any {
	r := map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "solo", "state": "ready", "supervisor_pid": os.Getpid(), "t_up": 990.0, "ready_at": 1000.0,
		"first_ui": true, "boot_id": "b"}
	for k, v := range more {
		r[k] = v
	}
	return r
}

// `up --no-wait`, `wait --for ready`, `look`: the look was refused 6 of 6 times on 0.2.0, because ready was said before the server that
// answers it served.
func TestReadyIsSaidOnceThePhoneAnswersLookAndTap(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct {
		record         map[string]any
		message        string
		serves         int
		waited, atMost float64
		code           int
		known          bool
	}{
		"it serves already":                    {readyRecord(map[string]any{"control_due": true}), "", 1, 0, 0, 0, true},
		"it serves at the ninth look":          {readyRecord(map[string]any{"control_due": true}), "", 9, 2, 2, 0, true},
		"an older kit's record":                {readyRecord(nil), "", 0, 0, 0, 0, true},
		"a core that holds no channel to it":   {readyRecord(map[string]any{"control_due": true}), "", 0, 0, 0, 0, false},
		"it never serves":                      {readyRecord(map[string]any{"control_due": true}), "did not start", 0, status.ControlGraceS, status.ControlGraceS + 1, 8, true},
		"its supervisor says it will not":      {readyRecord(map[string]any{"control_due": false, "control_why": "no pin"}), "did not start: no pin", 0, 0, 0, 8, true},
		"long ready, being started again":      {readyRecord(map[string]any{"control_due": true, "ready_at": 500.0}), "", 5, 1, 1, 0, true},
		"long ready, and nothing answers it":   {readyRecord(map[string]any{"control_due": true, "ready_at": 500.0}), "did not start", 0, status.ControlGraceS, status.ControlGraceS + 1, 8, true},
		"ready with no time in the old record": {readyRecord(map[string]any{"ready_at": nil}), "", 0, 0, 0, 0, true},
	} {
		a := &answering{record: tc.record, known: tc.known, serves: tc.serves}
		r := newWaitRig(t, tc.record, nil, nil)
		r.h.StatusHost = fakeHost{session: func(context.Context, string) (ports.StatusSession, error) { return statusSession(t, tc.record), nil }, liveness: a.liveness}
		r.h.DisplayHeld = func(context.Context, string) bool { return tc.code != 0 } // it draws nothing either: that nothing will answer is said at once
		o, obj, text := r.run(t, `{"cond":["ready"]}`)
		waited, _ := obj["waited_s"].(float64)
		message, _ := obj["message"].(string)
		if o.Code != tc.code || waited < tc.waited || waited > tc.atMost || !strings.Contains(message, tc.message) {
			t.Errorf("%s: exit %d after %v s: %s", name, o.Code, waited, text)
		}
		if tc.code != 0 && (obj["next"] != "frostline status" || obj["hint"] != unansweredNext("").Said("").Hint || obj["error"] != "launch-failed") {
			t.Errorf("%s: %s", name, text)
		}
	}
}

// The other conditions do not wait for it: the app's first screen is there, and `down` needs no answer.
func TestFirstUIDoesNotWaitForTheServer(t *testing.T) {
	t.Parallel()
	a := &answering{record: readyRecord(map[string]any{"control_due": true}), known: true}
	r := newWaitRig(t, a.record, nil, nil)
	r.h.StatusHost = fakeHost{session: func(context.Context, string) (ports.StatusSession, error) { return statusSession(t, a.record), nil }, liveness: a.liveness}
	if o, obj, text := r.run(t, `{"cond":["first-ui"]}`); o.Code != 0 || obj["waited_s"] != 0.0 {
		t.Fatalf("%+v %s", o, text)
	}
}

func TestAnUpEndsOnceItsPhoneAnswers(t *testing.T) {
	t.Parallel()
	due := map[string]any{"control_due": true}
	for name, tc := range map[string]struct {
		record  map[string]any
		refused string
		serves  int
		looks   int
		known   bool
	}{
		"it serves already: one look, no pause": {readyRecord(due), "", 1, 1, true},
		"it serves at the third look":           {readyRecord(due), "", 3, 3, true},
		"an older kit's record":                 {readyRecord(nil), "", 0, 1, true},
		"no channel":                            {readyRecord(due), "", 0, 1, false},
		"another launch's record":               {readyRecord(map[string]any{"control_due": true, "id": "s2"}), "", 0, 0, true},
		"it will not serve":                     {readyRecord(map[string]any{"control_due": false, "control_why": "no pin"}), "did not start: no pin", 0, 1, true},
	} {
		woken := make(chan struct{}) // its record changes all the time: every look comes at once
		close(woken)
		a := &answering{record: tc.record, known: tc.known, serves: tc.serves, changed: woken}
		h := &Up{Sessions: a}
		h.StatusHost = fakeHost{liveness: a.liveness}
		f := h.awaitAnswers(t.Context(), answersGrace, soloKey, "s1")
		if a.looks != tc.looks || (f == nil) != (tc.refused == "") || (f != nil && (!strings.Contains(f.Message, tc.refused) || f.Said().Next != "frostline status" || !strings.HasSuffix(f.Said().Hint, "then start the app again (relaunch keeps the old supervisor)"))) {
			t.Errorf("%s: %d looks, %+v", name, a.looks, f)
		}
	}
	// it never comes: the up ends with the reason once the grace is over, and a caller who went away gets no reason of ours
	a := &answering{record: readyRecord(due), known: true}
	h := &Up{Sessions: a}
	h.StatusHost = fakeHost{liveness: a.liveness}
	if f := h.awaitAnswers(t.Context(), 20*time.Millisecond, "solo", "s1"); f == nil || !strings.HasSuffix(f.Message, "did not start") || a.looks != 2 {
		t.Fatalf("%d looks, %+v", a.looks, f)
	}
	gone, cancel := context.WithCancel(t.Context())
	cancel()
	if f := h.awaitAnswers(gone, answersGrace, "solo", "s1"); f != nil {
		t.Fatalf("the caller is gone: %+v", f)
	}
}

// Both ways through `up` ask: a launch that is answered at once and one that is followed until it settles.
func TestUpAsksWhetherItsPhoneAnswers(t *testing.T) {
	t.Parallel()
	const ready = `{"ok":true,"session":"s1","device":"d1","state":"ready","app":{}}`
	for name, runtime := range map[string]*fake.Runtime{
		"answered at once": {BootFn: func(ports.RunAs, *ports.BootSpec) (ports.Launch, error) {
			return ports.Launch{Done: fake.ReportOf(ready), Device: "d1"}, nil
		}},
		"followed": {
			BootFn: func(ports.RunAs, *ports.BootSpec) (ports.Launch, error) {
				return ports.Launch{Session: "s1", Device: "d1", WaitS: 1}, nil
			},
			SettleFn: func(ports.RunAs, *ports.BootSpec, *ports.Launch, ports.Observed) (ports.Report, error) {
				return fake.ReportOf(ready), nil
			}},
	} {
		for _, serves := range []int{0, 1} {
			a := &answering{record: readyRecord(map[string]any{"control_due": serves == 1, "device": "d1"}), known: true, serves: serves, changed: make(chan struct{})}
			h := &Up{Runtime: runtime, Sessions: a}
			h.Judge = func() service.Judge { return service.Judge{} }
			h.StatusHost = fakeHost{liveness: a.liveness}
			var out bytes.Buffer
			c := &service.Request{Caller: service.Caller{Principal: member}, Stdout: &out, Stderr: &bytes.Buffer{}, Output: wire.OutputJSON, Args: folderArgs(t, "up", `{"target":"Demo"}`)}
			reply, err := h.Handle(t.Context(), c)
			if err != nil {
				t.Fatal(err)
			}
			o := decode(t, out.String())
			if serves == 1 && (reply.Code != 0 || o["ok"] != true) {
				t.Errorf("%s: a phone that answers: exit %d, %v", name, reply.Code, o)
			}
			if serves == 0 && (reply.Code != 8 || o["error"] != "launch-failed" || o["next"] != "frostline --device d1 status" ||
				!strings.HasSuffix(str(o, "hint"), "then start the app again (relaunch keeps the old supervisor)")) {
				t.Errorf("%s: a phone that will not answer: exit %d, %v", name, reply.Code, o)
			}
		}
	}
}

// Both ways keep the words of the call once the phone answers, for a relaunch that has to start it again: a folder that was sent is kept
// as one, by the name it was filed under, and a device that starts its own copy keeps the name, whose saved options still count.
func TestUpKeepsWhetherAFolderWasSent(t *testing.T) {
	const ready = `{"ok":true,"session":"s1","device":"d1","state":"ready","app":{}}`
	for name, runtime := range map[string]*fake.Runtime{
		"answered at once": {BootFn: func(ports.RunAs, *ports.BootSpec) (ports.Launch, error) {
			return ports.Launch{Done: fake.ReportOf(ready), Device: "d1"}, nil
		}},
		"followed": {
			BootFn: func(ports.RunAs, *ports.BootSpec) (ports.Launch, error) {
				return ports.Launch{Session: "s1", Device: "d1", WaitS: 1}, nil
			},
			SettleFn: func(ports.RunAs, *ports.BootSpec, *ports.Launch, ports.Observed) (ports.Report, error) {
				return fake.ReportOf(ready), nil
			}},
	} {
		merged := ""
		h := &Up{Runtime: runtime, Sessions: keptSessions{&merged, appRecord{doc: `{"id":"s1"}`}}, Add: (&addHarness{store: &fakeStore{}}).handler(),
			Reads: Reads{WebGL: &savedWebGL{}}}
		h.Judge = func() service.Judge { return service.Judge{} }
		sent, _ := folderCall(t, 4<<20)
		sent.Args = folderArgs(t, "up", `{"app":"/x/Probe.app"}`)
		if _, err := h.Handle(t.Context(), sent); err != nil || !strings.Contains(merged, `"words":{"app":"Probe","no_recipe":true}`) {
			t.Errorf("%s, a folder: %v, kept %s", name, err, merged)
		}
		merged = ""
		own := &service.Request{Caller: service.Caller{Principal: member}, Stdout: &bytes.Buffer{}, Stderr: &bytes.Buffer{}, Output: wire.OutputJSON,
			Args: folderArgs(t, "up", `{"target":"Runner"}`)}
		if _, err := h.Handle(startingOwn(t.Context(), &mine), own); err != nil || !strings.Contains(merged, `"words":{"target":"Runner"}`) {
			t.Errorf("%s, its own copy: %v, kept %s", name, err, merged)
		}
	}
}

// Nobody looks again and again for the server: its start wakes the wait and the up at once, long before their own next look.
func TestTheServerItselfWakesWhoWaitsForIt(t *testing.T) {
	t.Parallel()
	record := readyRecord(map[string]any{"control_due": true, "ready_at": float64(time.Now().UnixNano()) / 1e9})
	for name, call := range map[string]func(live func(int, uint64) status.Liveness) bool{
		"wait": func(live func(int, uint64) status.Liveness) bool {
			r := newWaitRig(t, record, nil, nil)
			r.h.Sleep, r.h.Clock, r.h.Now = nil, nil, time.Now
			r.h.Changed = func(string) <-chan struct{} { return make(chan struct{}) }
			r.h.StatusHost = fakeHost{session: func(context.Context, string) (ports.StatusSession, error) { return statusSession(t, record), nil }, liveness: live}
			o, _, _ := r.run(t, `{"cond":["ready"]}`)
			return o.Code == 0
		},
		"up": func(live func(int, uint64) status.Liveness) bool {
			h := &Up{Sessions: &answering{record: record}}
			h.StatusHost = fakeHost{liveness: live}
			return h.awaitAnswers(t.Context(), answersGrace, "solo", "s1") == nil
		},
	} {
		up, looks := make(chan struct{}), 0
		live := func(int, uint64) status.Liveness {
			if looks++; looks == 1 {
				time.AfterFunc(30*time.Millisecond, func() { close(up) })
			}
			return status.Liveness{BootID: "b", Runs: true, Serving: up}
		}
		began := time.Now()
		if ok := call(live); !ok || looks != 2 || time.Since(began) > waitSafety {
			t.Errorf("%s: ok %v after %d looks and %v", name, ok, looks, time.Since(began))
		}
	}
}

func TestTheDeviceListSaysReadyWhenStatusDoes(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct {
		due    any
		want   string
		serves int
		alive  bool
	}{
		"on its way":            {true, "first-ui", 0, true},
		"serves":                {true, "ready", 1, true},
		"an older kit's record": {nil, "ready", 0, true},
		"its supervisor ended":  {true, "orphaned", 0, false},
	} {
		a := &answering{known: true, serves: tc.serves}
		h := &Devices{Reads: Reads{Now: func() time.Time { return time.Unix(1001, 0) }, StatusHost: fakeHost{liveness: a.liveness}}}
		if got := h.deviceRow(&stored{key: "solo", doc: readyRecord(map[string]any{"control_due": tc.due}), alive: tc.alive}, nil); got["state"] != tc.want {
			t.Errorf("%s: %v, not %s", name, got["state"], tc.want)
		}
	}
}

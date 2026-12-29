package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os/exec"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/appdata"
	"frostline/domain/lifecycle"
	"frostline/domain/status"
	"frostline/internal/events"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/private"
	"frostline/service"
)

const testKey = "made-up-key-of-a-private-device-in-a-test"

func privateCall(t *testing.T, book *private.Book, verb, args, device, key string, out *statusOut) *service.Request {
	t.Helper()
	c := memberCall(t, verb, args, "", out, wire.OutputJSON)
	c.Device = wire.DeviceID(device)
	c.SetKey(book, key)
	return c
}

func isPrivate(t *testing.T, book *private.Book, device string) bool {
	t.Helper()
	w, err := book.Word(device)
	if err != nil {
		t.Fatal(err)
	}
	return w != nil
}

// bootStub is a launch that says what it saw when it was asked to start.
type bootStub struct {
	*fake.Runtime
	boot func() error
	run  string // the session its answer names
	not  bool   // its answer is that it did not start
}

func (l *bootStub) Boot(context.Context, ports.RunAs, *ports.BootSpec) (ports.Launch, error) {
	return ports.Launch{Done: ports.Report{"ok": json.RawMessage(strconv.FormatBool(!l.not)), "device": json.RawMessage(`"mine"`), "session": json.RawMessage(`"` + l.run + `"`)}}, l.boot()
}

// The word is there before anything of the launch starts, a launch that made no run leaves none, and one that did keeps it however it
// ended: what its app saved is guarded.
func TestUpPrivateGivesItsWordBeforeTheLaunch(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct {
		err  error
		run  string
		want bool
	}{
		"started":               {run: "agent-20261203T000000-1-mine", want: true},
		"refused before a run":  {err: stepErr("usage", "no such app", nil)},
		"failed after its run":  {run: "agent-20261203T000000-1-mine", err: stepErr("launch-failed", "it crashed", nil), want: true},
		"answered, made no run": {},
	} {
		book := private.Open(t.TempDir())
		var out statusOut
		c := privateCall(t, book, "up", `{"target":"Demo","private":"/home/me/key"}`, "mine", testKey, &out)
		before := false
		h := &Up{Runtime: &bootStub{Runtime: &fake.Runtime{}, run: tc.run, boot: func() error {
			before = isPrivate(t, book, "mine")
			if tc.run != "" {
				if err := c.MarkPrivateRun("mine", tc.run); err != nil {
					t.Error(err)
				}
			}
			return tc.err
		}}}
		if _, err := h.Handle(t.Context(), c); err != nil {
			t.Fatal(err)
		}
		if !before {
			t.Errorf("%s: the launch began before the device was private", name)
		}
		if got := isPrivate(t, book, "mine"); got != tc.want {
			t.Errorf("%s: private afterwards = %v, want %v", name, got, tc.want)
		}
		if said := out.String() + fmt.Sprint(c.Stderr); strings.Contains(said, testKey) {
			t.Errorf("%s: the answer holds the key: %s", name, said)
		}
		if tc.want && tc.err == nil && jsonOut(t, &out)["private"] != true {
			t.Errorf("%s: the answer does not say that the device is private: %s", name, out.String())
		}
	}
}

// `up` tells a person that the phone is private, how the next command reaches it, how it ends and whom it does not keep out: as it becomes
// private and at each later start. Nobody else's answer has a word of it.
func TestUpTellsAPersonThatTheDeviceIsPrivate(t *testing.T) {
	t.Parallel()
	const run = "agent-20261203T000000-1-mine"
	told := []string{private.KeyEnv + "=FILE before the command", "frostline --device mine state clear --all --private", "not a program that runs as your account"}
	for name, tc := range map[string]struct {
		failed       error
		args, key    string
		word, wanted bool
		not          bool
	}{
		"it becomes private":       {args: `{"target":"Demo","private":"/home/me/key"}`, key: testKey, wanted: true},
		"it is private already":    {args: `{"target":"Demo"}`, key: testKey, word: true, wanted: true},
		"an ordinary one":          {args: `{"target":"Demo"}`},
		"an ordinary one, a key":   {args: `{"target":"Demo"}`, key: testKey},
		"a start that came to not": {args: `{"target":"Demo","private":"/home/me/key"}`, key: testKey, failed: stepErr("launch-failed", "it crashed", nil)},
		"an answer of not started": {args: `{"target":"Demo","private":"/home/me/key"}`, key: testKey, not: true},
	} {
		for _, mode := range []wire.OutputMode{wire.OutputHuman, wire.OutputJSON} {
			book := private.Open(t.TempDir())
			if tc.word {
				if _, err := book.Give("mine", testKey, time.Now()); err != nil {
					t.Fatal(err)
				}
			}
			var out statusOut
			c := privateCall(t, book, "up", tc.args, "mine", tc.key, &out)
			c.Output = mode
			h := &Up{Runtime: &bootStub{Runtime: &fake.Runtime{}, run: run, not: tc.not, boot: func() error {
				if err := c.MarkPrivateRun("mine", run); err != nil {
					t.Error(err)
				}
				return tc.failed
			}}}
			if _, err := h.Handle(t.Context(), c); err != nil {
				t.Fatal(err)
			}
			said := out.String()
			if mode == wire.OutputJSON {
				if got := jsonOut(t, &out)["private"] == true; got != tc.wanted {
					t.Errorf("%s: the answer says private = %v: %s", name, got, said)
				}
				continue
			}
			for _, line := range append([]string{"  Private "}, told...) {
				if got := strings.Count(said, line); got != map[bool]int{true: 1}[tc.wanted] {
					t.Errorf("%s: a person reads %q %d times, want it = %v:\n%s", name, line, got, tc.wanted, said)
				}
			}
		}
	}
}

func TestUpPrivateRefusesWhatCannotBePrivate(t *testing.T) {
	t.Parallel()
	pid, ino := liveProcess(t)
	running := func(state string) map[string]string {
		doc, _ := json.Marshal(map[string]any{"id": "r1", "state": state, "supervisor_pid": pid, "supervisor_ino": ino}) //nolint:errchkjson // plain values
		return map[string]string{"mine": string(doc)}
	}
	for name, tc := range map[string]struct {
		records           map[string]string
		args, device, key string
		says              string
		agent             bool
	}{
		"no name":                {device: "", key: testKey, says: "a name of its own"},
		"auto":                   {device: "auto", key: testKey, says: "a name of its own"},
		"a name auto picks":      {device: "d3", key: testKey, says: "a name of its own"},
		"a name a test picks":    {device: "t1", key: testKey, says: "a name of its own"},
		"an agent session's own": {device: "a-abc", key: testKey, says: "a name of its own"},
		"no key came":            {device: "mine", says: "came with no key"},
		"an agent's call":        {device: "mine", key: testKey, agent: true, says: "a person's to start"},
		"it runs, and is open":   {device: "mine", key: testKey, records: running("ready"), says: "becomes private as it starts"},
		"with a flow's state":    {device: "mine", key: testKey, args: `{"target":"Demo","private":"/k","state":"f00:2"}`, says: "open"},
	} {
		book := private.Open(t.TempDir())
		var out statusOut
		args := tc.args
		if args == "" {
			args = `{"target":"Demo","private":"/k"}`
		}
		c := privateCall(t, book, "up", args, tc.device, tc.key, &out)
		c.RunOwnerOnly = tc.agent
		booted := false
		h := &Up{Runtime: &bootStub{Runtime: &fake.Runtime{}, boot: func() error { booted = true; return nil }}, Sessions: recordsOf(tc.records),
			Reads: Reads{Judge: func() service.Judge { return service.Judge{Runs: events.Runs} }}}
		reply, err := h.Handle(t.Context(), c)
		if err != nil || reply.Code == 0 || booted || !strings.Contains(out.String(), tc.says) {
			t.Errorf("%s: %+v %v booted %v: %s", name, reply, err, booted, out.String())
		}
		if devices, _ := book.Devices(); len(devices) != 0 {
			t.Errorf("%s: %v became private", name, devices)
		}
	}
}

// liveProcess is a process that runs until the test ends: what a record names as its supervisor.
func liveProcess(t *testing.T) (pid int, ino uint64) {
	t.Helper()
	cmd := exec.CommandContext(t.Context(), "sleep", "60")
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = cmd.Process.Kill(); _ = cmd.Wait() })
	ino, ok := events.Inode(cmd.Process.Pid)
	if !ok {
		t.Fatal("no pidfs inode of a process that runs")
	}
	return cmd.Process.Pid, ino
}

// recordsOf is a session book of fixed records.
type recordsOf map[string]string

func (r recordsOf) Get(_ context.Context, key string) ([]byte, bool, error) {
	doc, ok := r[key]
	return []byte(doc), ok, nil
}
func (r recordsOf) Merge(context.Context, string, []byte, []string, map[string]json.RawMessage) (bool, error) {
	return false, nil
}
func (r recordsOf) Changed(string) <-chan struct{} { return nil }

// `state clear --all --private` ends the word with the data, without the key too, and says what it was; every other clear leaves it.
func TestOnlyClearAllPrivateEndsAWord(t *testing.T) {
	t.Parallel()
	mine := []appdata.Store{{Key: "mine", Bundle: "com.demo.App", Saved: true}, {Key: "mine", Bundle: "com.other.App", Saved: true},
		{Key: "mine.ios-27.2", Bundle: "com.demo.App", Saved: true}, {Key: "yours", Bundle: "com.demo.App", Saved: true}}
	for name, tc := range map[string]struct {
		args, key string
		says      string
		ends      bool
		cleared   int
	}{
		"without the key":       {args: `{"all":true,"private":true}`, says: "was private", ends: true, cleared: 3},
		"with the key":          {args: `{"all":true,"private":true}`, key: testKey, says: "was private", ends: true, cleared: 3},
		"all, with the key":     {args: `{"all":true}`, key: testKey, cleared: 3},
		"one app, with the key": {args: `{"app":"Demo"}`, key: testKey, cleared: 2},
		"without --all":         {args: `{"app":"Demo","private":true}`, key: testKey, says: "goes with --all"},
		"keeping the keychain":  {args: `{"all":true,"private":true,"keep_keychain":true}`, says: "logins"},
		"alone":                 {args: `{"private":true}`, says: "or --all"},
	} {
		book := private.Open(t.TempDir())
		if _, err := book.Give("mine", testKey, time.Now()); err != nil {
			t.Fatal(err)
		}
		saved := &fakeSaved{stores: mine}
		h := &State{Reads: savedReads(), Saved: saved}
		var out statusOut
		c := privateCall(t, book, "state clear", tc.args, "mine", tc.key, &out)
		if _, err := h.clear(t.Context(), c); err != nil {
			t.Fatal(err)
		}
		if isPrivate(t, book, "mine") == tc.ends || len(saved.cleared) != tc.cleared || !strings.Contains(out.String(), tc.says) {
			t.Errorf("%s: private %v, cleared %v: %s", name, isPrivate(t, book, "mine"), saved.cleared, out.String())
		}
		if tc.ends && slices.Contains(saved.keep, true) || tc.ends && slices.Contains(saved.forced, false) {
			t.Errorf("%s: something of it was kept: keychain %v, shared groups erased %v", name, saved.keep, saved.forced)
		}
		if tc.ends && tc.key == "" && strings.Contains(out.String(), "com.demo.App") {
			t.Errorf("%s: a call without the key was told what was on it: %s", name, out.String())
		}
	}
}

func TestAWordOutlivesAnEraseThatFailedAndAStartUnderWay(t *testing.T) {
	t.Parallel()
	book := private.Open(t.TempDir())
	if _, err := book.Give("mine", testKey, time.Now()); err != nil {
		t.Fatal(err)
	}
	call := func(h *State) string {
		var out statusOut
		c := privateCall(t, book, "state clear", `{"all":true,"private":true}`, "mine", "", &out)
		if _, err := h.clear(t.Context(), c); err != nil {
			t.Fatal(err)
		}
		return out.String()
	}
	starter := privateCall(t, book, "up", `{"target":"Demo"}`, "mine", testKey, &statusOut{})
	done, f := starter.StartsPrivate("mine")
	if f != nil {
		t.Fatal(f)
	}
	if said := call(&State{Reads: savedReads(), Saved: &fakeSaved{}}); !strings.Contains(said, "is starting") || !isPrivate(t, book, "mine") {
		t.Fatalf("a device that starts lost its word: %s", said)
	}
	done()
	pid, ino := liveProcess(t)
	reads := savedReads()
	reads.Judge = func() service.Judge { return service.Judge{Runs: events.Runs} }
	reads.Sessions = func(context.Context) (map[string]json.RawMessage, error) {
		doc, _ := json.Marshal(map[string]any{"id": "r1", "state": "ready", "device": "mine", "supervisor_pid": pid, "supervisor_ino": ino}) //nolint:errchkjson // plain values
		return map[string]json.RawMessage{"mine": doc}, nil
	}
	if said := call(&State{Reads: reads, Saved: &fakeSaved{}}); !strings.Contains(said, "is running") || !isPrivate(t, book, "mine") {
		t.Fatalf("a device that runs lost its word: %s", said)
	}
	failing := &fakeSaved{stores: []appdata.Store{{Key: "mine", Bundle: "com.demo.App"}}}
	h := &State{Reads: savedReads(), Saved: &clearFails{fakeSaved: failing}}
	if said := call(h); !isPrivate(t, book, "mine") {
		t.Fatalf("an erase that failed ended the word: %s", said)
	}
}

type clearFails struct{ *fakeSaved }

func (c *clearFails) Clear(context.Context, ports.StoreRef, bool, bool) (ports.ClearResult, error) {
	return ports.ClearResult{}, &ports.SavedError{Kind: "internal", Message: "no room"}
}

func TestStateClearPrivateRefusesAnOpenDevice(t *testing.T) {
	t.Parallel()
	saved := &fakeSaved{stores: []appdata.Store{{Key: "mine", Bundle: "com.demo.App", Saved: true}}}
	var out statusOut
	c := privateCall(t, private.Open(t.TempDir()), "state clear", `{"all":true,"private":true}`, "mine", "", &out)
	reply, err := (&State{Reads: savedReads(), Saved: saved}).clear(t.Context(), c)
	if err != nil || reply.Code == 0 || len(saved.cleared) != 0 { // else a script gives the word every time, in passing
		t.Fatalf("%+v %v cleared %v: %s", reply, err, saved.cleared, out.String())
	}
}

// A fork of a private device is private under the same key before anything is copied, and a copy that failed leaves no word behind.
func TestAForkIsAsPrivateAsItsParent(t *testing.T) {
	t.Parallel()
	for name, fails := range map[string]bool{"started": false, "the copy failed": true} {
		w := newForkWorld()
		w.records["mine"] = w.records["a-s1"]
		book := private.Open(t.TempDir())
		if _, err := book.Give("mine", testKey, time.Now()); err != nil {
			t.Fatal(err)
		}
		if _, err := book.Give("mine-f1", "another-"+testKey, time.Now()); err != nil { // no fork takes its name
			t.Fatal(err)
		}
		if fails {
			w.copyErr = errors.New("no room")
		}
		h := w.handler(t)
		watched := &watchedClone{forkSaved: h.Saved.(*forkSaved), at: func(device string) bool { return isPrivate(t, book, device) }} //nolint:forcetypeassert // the handler's own
		h.Saved = watched
		var out statusOut
		c := privateCall(t, book, "fork", `{}`, "mine", testKey, &out)
		if _, err := h.Handle(t.Context(), w.custody(c)); (err != nil) != fails {
			t.Fatal(err)
		}
		if watched.device != "mine-f2" || !watched.private {
			t.Errorf("%s: copied into %q, private before the copy %v", name, watched.device, watched.private)
		}
		if isPrivate(t, book, "mine-f2") == fails {
			t.Errorf("%s: the copy is private afterwards = %v", name, !fails)
		}
		if word, _ := book.Word("mine-f2"); !fails && !word.Opens(testKey) {
			t.Errorf("%s: the parent's key does not open the copy", name)
		}
	}
}

type watchedClone struct {
	*forkSaved
	at      func(device string) bool
	device  string
	private bool
}

func (w *watchedClone) CloneLive(ctx context.Context, req *ports.LiveClone) (ports.CloneReport, error) {
	w.device, w.private = req.Into.Key, w.at(req.Into.Key)
	return w.forkSaved.CloneLive(ctx, req)
}

// Every write of a private device's session record marks its run first: a launch's own, and a claim of a device that waited (a merge).
func TestTheRunsOfAPrivateDeviceAreMarked(t *testing.T) {
	t.Parallel()
	book := private.Open(t.TempDir())
	if _, err := book.Give("mine", testKey, time.Now()); err != nil {
		t.Fatal(err)
	}
	c := privateCall(t, book, "_session", `{"action":"list"}`, "", "", &statusOut{})
	for _, doc := range []string{`{"id":"run-1","run":7}`, `{"id":7}`, `[]`, `{`} { // else its run would stay unmarked, and open
		if err := markPrivateRun(c, "mine", doc); err == nil {
			t.Errorf("the record %s of a private device was taken", doc)
		}
		if err := markPrivateRun(c, "yours", doc); err != nil {
			t.Errorf("the record %s of an open device: %v", doc, err)
		}
	}
	for _, doc := range []string{`{"id":"run-1"}`, `{"run":"/s/runs/run-2"}`} {
		if err := markPrivateRun(c, "mine", doc); err != nil {
			t.Fatal(err)
		}
		if err := markPrivateRun(c, "yours", strings.Replace(doc, "run-", "open-", 1)); err != nil {
			t.Fatal(err)
		}
	}
	holder := privateCall(t, book, "logs", `{}`, "", testKey, &statusOut{})
	for run, open := range map[string]bool{"run-1": false, "run-2": false, "/s/runs/run-2/": false, "open-1": true, "open-2": true} {
		if c.ReachesRun(run) != open || !holder.ReachesRun(run) {
			t.Errorf("%s: without the key %v (want %v), with it %v (want true)", run, c.ReachesRun(run), open, holder.ReachesRun(run))
		}
	}
	if err := c.EndPrivate("mine"); err != nil {
		t.Fatal(err)
	}
	if _, err := book.Give("mine", testKey, time.Now()); err != nil { // the same name and key, another word
		t.Fatal(err)
	}
	if c.ReachesRun("run-1") || holder.ReachesRun("run-1") {
		t.Error("the record of an ended word opened")
	}
}

func TestAPrivateDeviceHasNoPreparedCopies(t *testing.T) {
	t.Parallel()
	book := private.Open(t.TempDir())
	if _, err := book.Give("mine", testKey, time.Now()); err != nil {
		t.Fatal(err)
	}
	c := privateCall(t, book, "_session", `{"action":"list"}`, "", "", &statusOut{})
	for action, field := range map[string]string{"prepared-take": "swapped", "prepared-refill": "refill"} {
		got, err := (&Prepared{}).handle(t.Context(), c, action, "mine", "") // a zero Prepared: anything it did would fail
		if res, _ := got.(map[string]any); err != nil || res[field] != false {
			t.Errorf("%s: %v %v", action, got, err)
		}
	}
}

// `device list` counts what the call does not reach, names it when asked for by its own word, and shows it whole to its key.
func TestDeviceListCountsPrivateDevices(t *testing.T) {
	t.Parallel()
	book := private.Open(t.TempDir())
	for _, device := range []string{"mine", "asleep"} {
		if _, err := book.Give(device, testKey, time.Now()); err != nil {
			t.Fatal(err)
		}
	}
	pid, ino := liveProcess(t)
	reads := savedReads()
	reads.HostCPUs = func() []int { return []int{0} }
	reads.Profiles = func() ([]status.Profile, error) { return nil, nil }
	reads.Judge = func() service.Judge { return service.Judge{Runs: events.Runs} }
	reads.Sessions = func(context.Context) (map[string]json.RawMessage, error) {
		docs := map[string]json.RawMessage{}
		for _, device := range []string{"mine", "yours"} {
			docs[device], _ = json.Marshal(map[string]any{"id": "r-" + device, "state": "ready", "device": device, "supervisor_pid": pid, "supervisor_ino": ino, //nolint:errchkjson // plain values
				"app": map[string]any{"app_name": "Diary-" + device + ".app"}, "t_up": float64(nowFn().Unix() - 60)})
		}
		return docs, nil
	}
	reads.BgFrozen = func() *lifecycle.BgPause { return nil }
	h := &Devices{Reads: reads}
	list := func(args, key string) (string, map[string]any) {
		var out statusOut
		if _, err := h.Handle(t.Context(), privateCall(t, book, "device list", args, "", key, &out)); err != nil {
			t.Fatal(err)
		}
		return out.String(), jsonOut(t, &out)
	}
	said, obj := list(`{}`, "")
	if strings.Contains(said, "mine") || strings.Contains(said, "asleep") || !strings.Contains(said, "Diary-yours") || obj["private"] != 1.0 {
		t.Errorf("without the key: %s", said)
	}
	said, obj = list(`{"private":true}`, "")
	if strings.Contains(said, "Diary-mine") || !strings.Contains(said, `"mine"`) || !strings.Contains(said, `"asleep"`) || len(obj["private_devices"].([]any)) != 2 { //nolint:forcetypeassert // the reply's shape
		t.Errorf("--private without the key: %s", said)
	}
	if said, obj = list(`{}`, testKey); !strings.Contains(said, "Diary-mine") || obj["private"] != nil {
		t.Errorf("with the key: %s", said)
	}
	lines := strings.Join(deviceLines(map[string]any{"devices": []map[string]any{}, "private": 1}), "\n")
	if !strings.Contains(lines, "1 private device ") || strings.Contains(lines, "No devices running") {
		t.Errorf("a person reads %q", lines)
	}
}

// A wait that runs when its device becomes private loses it: from then on it hears what a call hears of a device that is not there.
func TestAWaitLosesADeviceThatBecomesPrivate(t *testing.T) {
	t.Parallel()
	book := private.Open(t.TempDir())
	ask := func(key string, looks int) string {
		r := newWaitRig(t, map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "mine", "state": "booting", "supervisor_pid": 7,
			"t_up": 900.0, "boot_id": "b", "app": map[string]any{"app_name": "Diary.app"}}, nil, nil)
		slept := 0
		r.h.Sleep = func(_ context.Context, d time.Duration) bool {
			if slept++; slept == looks {
				if _, err := book.Give("mine", testKey, time.Now()); err != nil {
					t.Error(err)
				}
			}
			r.clock = r.clock.Add(d)
			return true
		}
		var out statusOut
		c := privateCall(t, book, "wait", `{"cond":["ready"],"timeout":60}`, "mine", key, &out)
		if _, err := r.h.Handle(t.Context(), through(&r.h.Reads, false, c)); err != nil {
			t.Fatal(err)
		}
		if looks > 0 && slept < looks {
			t.Fatalf("the wait ended before the device became private: %s", out.String())
		}
		return out.String()
	}
	if said := ask("", 2); !strings.Contains(said, `"never-started"`) || strings.Contains(said, "Diary") || strings.Contains(said, "s1") {
		t.Errorf("without the key: %s", said)
	}
	if said := ask(testKey, 0); strings.Contains(said, `"never-started"`) || !strings.Contains(said, `"timeout"`) {
		t.Errorf("with the key: %s", said)
	}
}

// `down` ends a private device for whoever needs the room, and says that it did: not which programs ran there, nor what they were
// called when some outlived it.
func TestDownSaysWhatItStoppedAndNoProgramOfAPrivateDevice(t *testing.T) {
	t.Parallel()
	const program, other = "Whisper", "Maps"
	run := func(t *testing.T, key, device, args string) string {
		t.Helper()
		h := newDown(t, map[string]string{
			"mine": `{"id":"s1","device":"mine","state":"ready","prefix":"/s/dn-a/p","t_up":1000,"supervisor_pid":4242,"supervisor_t":1099.5}`,
			"gone": `{"id":"s2","device":"gone","state":"ended","prefix":"/s/dn-b/p","t_up":1000}`,
		})
		h.stopper.finish = ans(map[string]any{"ok": true, "session": "s1", "state": "ended", "leftover": []any{},
			"execs_stopped": []any{map[string]any{"slot": "0", "pid": 7, "program": program, "released": true}}, "audio": map[string]any{"path": "/s/runs/r/" + program}})
		h.withProcs(lifecycle.DeviceProc{PID: 77, Comm: program, Folder: "/s/dn-a/p"}, lifecycle.DeviceProc{PID: 78, Comm: program, Folder: "/s/dn-b/p"},
			lifecycle.DeviceProc{PID: 79, Comm: other, Folder: "/s/other/p"})
		h.exitHook = func(_ context.Context, pid int, _ time.Duration) (bool, error) {
			h.end(pid)
			return pid == 4242, nil
		}
		t0 := time.Unix(1100, 0)
		h.clock = func() time.Time { t0 = t0.Add(time.Second); return t0 }
		book := private.Open(t.TempDir())
		for _, d := range []string{"mine", "gone"} {
			if _, err := book.Give(d, testKey, time.Now()); err != nil {
				t.Fatal(err)
			}
		}
		h.keyed = func(c *service.Request) { c.SetKey(book, key) }
		_, obj := h.call(member, device, args)
		raw, err := json.Marshal(obj)
		if err != nil {
			t.Fatal(err)
		}
		return string(raw)
	}
	for _, tc := range []struct{ device, args string }{{"mine", `{}`}, {"", `{"all":true,"wait":true,"timeout":12}`}} {
		if got := run(t, "", tc.device, tc.args); strings.Contains(got, program) {
			t.Errorf("down %q %s without the key names a program: %s", tc.device, tc.args, got)
		} else if tc.device == "" && (!strings.Contains(got, "77") || !strings.Contains(got, "78") || !strings.Contains(got, other)) {
			t.Errorf("down --all lost what is left: %s", got)
		}
		if got := run(t, testKey, tc.device, tc.args); !strings.Contains(got, program) {
			t.Errorf("down %q %s with the key hides its own: %s", tc.device, tc.args, got)
		}
	}
}

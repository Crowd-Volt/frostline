package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/appdata"
	"frostline/domain/load"
	"frostline/internal/events"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/private"
	"frostline/schema"
	"frostline/service"
)

// The edges of a private device: a start that meets another start or a clear, a name somebody else will be handed, what is left of a
// device whose word has ended, and what the handlers do by themselves for a call that lacks the key.

const wordArgs = `{"target":"Demo","private":"/home/me/key"}`

// upOf is an `up` whose launch does what boot does and answers ok for the run it names.
func upOf(run string, boot func() error) *Up {
	return &Up{Runtime: &bootStub{Runtime: &fake.Runtime{}, run: run, boot: boot}}
}

// Ctrl-C on `up --private`, then the same line again while the first still ends: the second relies on the word the first one gave.
func TestTheSameUpAgainWhileTheFirstEnds(t *testing.T) {
	t.Parallel()
	const run = "agent-20261203T000000-1-mine"
	book := private.Open(t.TempDir())
	firstRuns, firstMayEnd, secondRuns, secondMayGoOn := make(chan struct{}), make(chan struct{}), make(chan struct{}), make(chan struct{})
	firstDone, secondDone := make(chan struct{}), make(chan struct{})
	var out1, out2 statusOut
	c1, c2 := privateCall(t, book, "up", wordArgs, "mine", testKey, &out1), privateCall(t, book, "up", wordArgs, "mine", testKey, &out2)
	go func() {
		defer close(firstDone)
		_, _ = upOf("", func() error {
			close(firstRuns)
			<-firstMayEnd
			return stepErr("interrupted", "stopped before anything started", nil)
		}).Handle(t.Context(), c1)
	}()
	<-firstRuns
	go func() {
		defer close(secondDone)
		_, _ = upOf(run, func() error {
			close(secondRuns)
			<-secondMayGoOn
			return c2.MarkPrivateRun("mine", run) // what `_session put` does before the record can be read
		}).Handle(t.Context(), c2)
	}()
	<-secondRuns
	close(firstMayEnd)
	<-firstDone
	if !isPrivate(t, book, "mine") {
		t.Error("the first up took the word from under the second")
	}
	close(secondMayGoOn)
	<-secondDone
	stranger := privateCall(t, book, "look", `{}`, "mine", "", &statusOut{})
	if stranger.Reaches("mine") || stranger.ReachesRun(run) {
		t.Error("the device came up open")
	}
	if answer := jsonOut(t, &out2); answer["ok"] != true || answer["private"] != true {
		t.Errorf("%v", answer)
	}
}

// Whatever happened before: an `up --private` never says ok of a device that is not private then, and ends it.
func TestUpPrivateNeverSaysOkOfAnOpenDevice(t *testing.T) {
	t.Parallel()
	const run = "agent-20261203T000000-1-mine"
	mark := func(t *testing.T, book *private.Book) {
		t.Helper()
		if err := privateCall(t, book, "_session", `{"action":"list"}`, "", "", &statusOut{}).MarkPrivateRun("mine", run); err != nil {
			t.Error(err)
		}
	}
	for name, tc := range map[string]struct {
		boot    func(t *testing.T, book *private.Book)
		run     string
		says    string
		downBad bool
	}{
		"its word went":       {run: run, says: "it was ended", boot: func(t *testing.T, book *private.Book) { t.Helper(); mark(t, book); _ = book.Drop("mine") }},
		"its run has no mark": {run: run, says: "it was ended", boot: func(*testing.T, *private.Book) {}},
		"another word took its place": {run: run, says: "it was ended", boot: func(t *testing.T, book *private.Book) {
			t.Helper()
			mark(t, book)
			_ = book.Drop("mine")
			_, _ = book.Give("mine", testKey, time.Now())
		}},
		"it named no run":                {says: "it runs on, and any command reaches it", boot: func(*testing.T, *private.Book) {}},
		"and it could not be ended then": {run: run, downBad: true, says: "it runs on, and any command reaches it", boot: func(*testing.T, *private.Book) {}},
	} {
		book := private.Open(t.TempDir())
		var out statusOut
		c := privateCall(t, book, "up", wordArgs, "mine", testKey, &out)
		h := upOf(tc.run, func() error { tc.boot(t, book); return nil })
		var downed []string
		says := `{"ok":true}`
		if tc.downBad {
			says = `{"ok":false,"error":"timeout"}`
		}
		h.Stop, h.DecodeDown = lentDown(t, says, func(what string) { downed = append(downed, what) })
		reply, err := h.Handle(t.Context(), c)
		answer := jsonOut(t, &out)
		if err != nil || reply.Code == 0 || answer["ok"] != false || !strings.Contains(str(answer, "message"), tc.says) {
			t.Errorf("%s: exit %d %v %v", name, reply.Code, err, answer)
		}
		if want := tc.run != ""; want != slices.Equal(downed, []string{"down mine " + run}) || !want && len(downed) > 0 {
			t.Errorf("%s: ended %v", name, downed)
		}
	}
}

// A device that runs open gets no word, not for a moment: what it writes meanwhile would count as a private run. One that came up open
// between the two looks is refused too, and has no word afterwards.
func TestADeviceThatRunsOpenGetsNoWord(t *testing.T) {
	t.Parallel()
	pid, ino := liveProcess(t)
	doc, err := json.Marshal(map[string]any{"id": "r1", "state": "ready", "supervisor_pid": pid, "supervisor_ino": ino})
	if err != nil {
		t.Fatal(err)
	}
	for name, from := range map[string]int{"it runs": 1, "it came up between the looks": 2} {
		book := private.Open(t.TempDir())
		looks, given := 0, 0
		h := upOf("r2", func() error { t.Errorf("%s: it was started again", name); return nil })
		h.Judge = func() service.Judge { return service.Judge{Runs: events.Runs} }
		h.Sessions = lookedAt{func() []byte {
			if isPrivate(t, book, "mine") {
				given++
			}
			if looks++; looks < from {
				return []byte(`{"id":"r0","state":"ended"}`)
			}
			return doc
		}}
		var out statusOut
		if _, err := h.Handle(t.Context(), privateCall(t, book, "up", wordArgs, "mine", testKey, &out)); err != nil {
			t.Fatal(err)
		}
		if !strings.Contains(out.String(), "becomes private as it starts") || isPrivate(t, book, "mine") || given != from-1 {
			t.Errorf("%s: private at %d looks, afterwards %v: %s", name, given, isPrivate(t, book, "mine"), out.String())
		}
	}
}

// lookedAt is a session book whose every read is asked for.
type lookedAt struct{ read func() []byte }

func (l lookedAt) Get(context.Context, string) ([]byte, bool, error) { return l.read(), true, nil }
func (l lookedAt) Merge(context.Context, string, []byte, []string, map[string]json.RawMessage) (bool, error) {
	return false, nil
}
func (l lookedAt) Changed(string) <-chan struct{} { return nil }

// The device became private after the call was let through and before its start: the key is asked for again.
func TestAStartAsksForTheKeyAgain(t *testing.T) {
	t.Parallel()
	for key, want := range map[string]bool{"": false, "another-" + testKey: false, testKey: true} {
		book := private.Open(t.TempDir())
		if _, err := book.Give("mine", testKey, time.Now()); err != nil {
			t.Fatal(err)
		}
		started := false
		var out statusOut
		if _, err := upOf("r", func() error { started = true; return nil }).Handle(t.Context(), privateCall(t, book, "up", `{"target":"Demo"}`, "mine", key, &out)); err != nil {
			t.Fatal(err)
		}
		if started != want || strings.Contains(out.String(), "only a call with its key") == want {
			t.Errorf("with the right key = %v: started %v: %s", want, started, out.String())
		}
	}
}

// While a device starts, `state clear --all --private` waits outside, for any up of the device; while its data is erased, no up comes in.
func TestAStartAndAClearNeverMeet(t *testing.T) {
	t.Parallel()
	for name, args := range map[string]string{"up": `{"target":"Demo"}`, "up --private": wordArgs} {
		book := private.Open(t.TempDir())
		if _, err := book.Give("mine", testKey, time.Now()); err != nil {
			t.Fatal(err)
		}
		erase := func(saved ports.SavedData) string {
			var out statusOut
			if _, err := (&State{Reads: savedReads(), Saved: saved}).clear(t.Context(), privateCall(t, book, "state clear", `{"all":true,"private":true}`, "mine", "", &out)); err != nil {
				t.Fatal(err)
			}
			return out.String()
		}
		up := func(boot func() error) string {
			var out statusOut
			if _, err := upOf("agent-20261203T000000-1-mine", boot).Handle(t.Context(), privateCall(t, book, "up", args, "mine", testKey, &out)); err != nil {
				t.Fatal(err)
			}
			return out.String()
		}
		said := ""
		up(func() error {
			said = erase(&fakeSaved{})
			return stepErr("launch-failed", "it crashed", nil)
		})
		if !strings.Contains(said, "is starting") || !isPrivate(t, book, "mine") {
			t.Errorf("%s: a clear came in while it started: %s", name, said)
		}
		booted := false
		erase(&erasing{fakeSaved: &fakeSaved{stores: []appdata.Store{{Key: "mine", Bundle: "com.demo.App", Saved: true}}}, at: func() {
			said = up(func() error { booted = true; return nil })
		}})
		if booted || !strings.Contains(said, "is being erased") || isPrivate(t, book, "mine") {
			t.Errorf("%s: it started while its data was erased (%v): %s", name, booted, said)
		}
	}
}

type erasing struct {
	*fakeSaved
	at func()
}

func (e *erasing) Clear(ctx context.Context, r ports.StoreRef, keep, force bool) (ports.ClearResult, error) {
	e.at()
	return e.fakeSaved.Clear(ctx, r, keep, force)
}

// A fork of a private device takes no name the runtime hands out by itself, and none that starts already.
func TestAForkOfAPrivateDeviceHasANameOfItsOwn(t *testing.T) {
	t.Parallel()
	for name, says := range map[string]string{"d1": "a name of its own", "t1": "a name of its own", "x-p1": "a name of its own", "bgls": "a name of its own", "busy": "is starting", "copy": ""} {
		w := newForkWorld()
		w.records["mine"] = w.records["a-s1"]
		book := private.Open(t.TempDir())
		if _, err := book.Give("mine", testKey, time.Now()); err != nil {
			t.Fatal(err)
		}
		done, err := book.Starting("busy")
		if err != nil {
			t.Fatal(err)
		}
		h := w.handler(t)
		watched := &watchedClone{forkSaved: h.Saved.(*forkSaved), at: func(device string) bool { return isPrivate(t, book, device) }} //nolint:forcetypeassert // the handler's own
		h.Saved = watched
		var out statusOut
		if _, err := h.Handle(t.Context(), w.custody(privateCall(t, book, "fork", `{"name":"`+name+`"}`, "mine", testKey, &out))); err != nil {
			t.Fatal(err)
		}
		done()
		if !strings.Contains(out.String(), says) || (watched.device != "") != (says == "") || isPrivate(t, book, name) != (says == "") {
			t.Errorf("fork %s: copied into %q, private %v: %s", name, watched.device, isPrivate(t, book, name), out.String())
		}
	}
	open := private.Open(t.TempDir())
	w := newForkWorld()
	w.records["mine"] = w.records["a-s1"]
	var out statusOut
	if _, err := w.handler(t).Handle(t.Context(), w.custody(privateCall(t, open, "fork", `{"name":"d1"}`, "mine", "", &out))); err != nil || jsonOut(t, &out)["ok"] != true {
		t.Errorf("a fork of an open device lost a name: %v %s", err, out.String())
	}
}

// The word a fork gave stays while anything of the copy is saved, and while its failed launch left a run; a clear waits until it is over.
func TestTheWordOfAForkThatDidNotStart(t *testing.T) {
	t.Parallel()
	const run = "agent-20261203T000000-1-copy"
	for name, tc := range map[string]struct {
		stores []appdata.Store
		runs   bool
		stays  bool
	}{
		"nothing is left":      {},
		"its data is left":     {stores: []appdata.Store{{Key: "copy", Bundle: "org.other", Saved: true}}, stays: true},
		"its launch had a run": {runs: true, stays: true},
	} {
		w := newForkWorld()
		w.records["mine"], w.stores = w.records["a-s1"], tc.stores
		w.upFails["copy"] = true
		book := private.Open(t.TempDir())
		if _, err := book.Give("mine", testKey, time.Now()); err != nil {
			t.Fatal(err)
		}
		h, held := w.handler(t), ""
		up := h.Up
		h.Up = func(ctx context.Context, c *service.Request) (service.Reply, error) {
			var out statusOut
			if _, err := (&State{Reads: savedReads(), Saved: &fakeSaved{}}).clear(ctx, privateCall(t, book, "state clear", `{"all":true,"private":true}`, "copy", "", &out)); err != nil {
				t.Error(err)
			}
			if held = out.String(); tc.runs {
				if err := c.MarkPrivateRun("copy", run); err != nil {
					t.Error(err)
				}
			}
			return up(ctx, c)
		}
		if _, err := h.Handle(t.Context(), w.custody(privateCall(t, book, "fork", `{"name":"copy"}`, "mine", testKey, &statusOut{}))); err != nil {
			t.Fatal(err)
		}
		if isPrivate(t, book, "copy") != tc.stays {
			t.Errorf("%s: private afterwards = %v, want %v", name, !tc.stays, tc.stays)
		}
		if !strings.Contains(held, "is starting") {
			t.Errorf("%s: a clear came in while the copy started: %s", name, held)
		}
	}
}

// lentDown is the core's `down` as a handler borrows it: it tells asked which device and session it is to end, and answers the object says,
// as `down` does (one that is not ok is a refusal).
func lentDown(t *testing.T, says string, asked func(what string)) (service.Handler, service.ArgsDecoder) {
	t.Helper()
	return func(_ context.Context, sub *service.Request) (service.Reply, error) {
			args, _ := typedArgs[schema.DownArgs](sub.Args)
			asked(string(sub.Verb) + " " + string(sub.Device) + " " + deref(args.Session))
			var answer map[string]any
			if err := json.Unmarshal([]byte(says), &answer); err != nil {
				return service.Reply{}, err
			}
			return (&Down{}).answer(sub, time.Now(), answer)
		}, func(raw json.RawMessage) (service.Args, error) {
			return decoded(t, "down", string(raw)), nil
		}
}

// A supervisor that was killed may have left its app running, and only the record finds its processes: before the data and the record go,
// that session is ended as `down` ends it, whatever its record says of it. What cannot be ended keeps everything.
func TestAnAppThatOutlivedItsSupervisorEndsBeforeTheWord(t *testing.T) {
	t.Parallel()
	for name, record := range map[string]string{
		"killed, not over":           `{"id":"r1","state":"ready","device":"mine","supervisor_pid":4242,"supervisor_ino":7,"prefix":"fl-r1"}`,
		"closed by a core that came": `{"id":"r1","state":"failed","orphaned":true,"device":"mine","supervisor_pid":4242,"supervisor_ino":7,"prefix":"fl-r1"}`,
		"a down that left something": `{"id":"r1","state":"ended","leftover":[{"pid":4243}],"device":"mine","supervisor_pid":4242,"supervisor_ino":7,"prefix":"fl-r1"}`,
		"over":                       `{"id":"r1","state":"ended","device":"mine"}`,
	} {
		for says, ended := range map[string]bool{
			`{"ok":true,"already":true,"remaining_resources":[]}`: true,
			// a run from before the machine started again, or whose folder is gone: nothing says which shared cache it used, and nothing is left
			`{"ok":false,"error":"cleanup-failed","remaining_resources":[],"shutdown_resources":{"runtime_stopped":true,"private_mounts":"clean","errors":["run-receipt-or-cache-identity-unverified"]}}`: true,
			`{"ok":false,"error":"cleanup-failed","remaining_resources":[{"kind":"runtime-processes"}],"shutdown_resources":{"runtime_stopped":false,"private_mounts":"clean"}}`:                          false,
			`{"ok":false,"error":"cleanup-failed","remaining_resources":[{"kind":"private-mounts"}],"shutdown_resources":{"runtime_stopped":true,"private_mounts":"remaining"}}`:                          false,
			`{"ok":false,"error":"cleanup-failed","remaining_resources":[{"kind":"exec"}],"shutdown_resources":{"runtime_stopped":true,"private_mounts":"clean"}}`:                                        false,
			`{"ok":false,"error":"cleanup-failed","remaining_resources":[],"shutdown_resources":{"runtime_stopped":null,"private_mounts":"clean"}}`:                                                       false,
			`{"ok":false,"error":"cleanup-failed","remaining_resources":[],"shutdown_resources":{"runtime_stopped":true,"private_mounts":"unknown"}}`:                                                     false,
			`{"ok":false,"error":"cleanup-failed","shutdown_resources":{"runtime_stopped":true,"private_mounts":"clean"}}`:                                                                                false,
			`{"ok":false,"error":"timeout","stopping":true,"remaining_resources":[{"kind":"supervisor","pid":4242}]}`:                                                                                     false,
			`{"ok":false,"error":"no-session"}`: false,
		} {
			book := private.Open(t.TempDir())
			if _, err := book.Give("mine", testKey, time.Now()); err != nil {
				t.Fatal(err)
			}
			reads := savedReads()
			reads.Judge = func() service.Judge { return service.Judge{Runs: func(int, uint64) bool { return false }} }
			reads.Sessions = func(context.Context) (map[string]json.RawMessage, error) {
				return map[string]json.RawMessage{"mine": json.RawMessage(record), "yours": json.RawMessage(`{"id":"r2","state":"ready","device":"yours","supervisor_pid":5}`)}, nil
			}
			saved := &fakeSaved{stores: []appdata.Store{{Key: "mine", Bundle: "com.demo.App", Saved: true}}}
			var asked, gone []string
			stop, decode := lentDown(t, says, func(what string) {
				if len(saved.cleared) > 0 || len(gone) > 0 {
					t.Errorf("%s: %s after the data or the record went", name, what)
				}
				asked = append(asked, what)
			})
			h := &State{Reads: reads, Saved: saved, Stop: stop, DecodeDown: decode, Forget: func(_ context.Context, key string) error { gone = append(gone, key); return nil }}
			var out statusOut
			_, err := h.clear(t.Context(), privateCall(t, book, "state clear", `{"all":true,"private":true}`, "mine", "", &out))
			if answer := jsonOut(t, &out); err != nil || answer["ok"] != ended || !slices.Equal(asked, []string{"down mine r1"}) ||
				(len(saved.cleared) == 1) != ended || (len(gone) == 1) != ended || isPrivate(t, book, "mine") == ended {
				t.Errorf("%s, down says %s: asked %v, erased %v, records gone %v, private %v, %v %v", name, says, asked, saved.cleared, gone, isPrivate(t, book, "mine"), err, answer)
			}
		}
	}
}

// The end of a word takes the record of the device's last session with it, before the word goes: one that stays keeps the word.
func TestTheLastSessionGoesWithTheWord(t *testing.T) {
	t.Parallel()
	for name, fails := range map[string]error{"it went": nil, "it could not go": errors.New("the disk is full")} {
		book := private.Open(t.TempDir())
		if _, err := book.Give("mine", testKey, time.Now()); err != nil {
			t.Fatal(err)
		}
		reads := savedReads()
		reads.Sessions = func(context.Context) (map[string]json.RawMessage, error) {
			return map[string]json.RawMessage{"mine": json.RawMessage(`{"id":"r1","state":"ended","device":"mine"}`), "yours": json.RawMessage(`{"id":"r2","state":"ended","device":"yours"}`)}, nil
		}
		var gone []string
		stop, decode := lentDown(t, `{"ok":true}`, func(string) {})
		h := &State{Reads: reads, Saved: &fakeSaved{}, Stop: stop, DecodeDown: decode, Forget: func(_ context.Context, key string) error {
			if !isPrivate(t, book, "mine") {
				t.Error("the word went first: until the record is gone, anybody reads it")
			}
			gone = append(gone, key)
			return fails
		}}
		_, err := h.clear(t.Context(), privateCall(t, book, "state clear", `{"all":true,"private":true}`, "mine", "", &statusOut{}))
		if (err != nil) != (fails != nil) || !slices.Equal(gone, []string{"mine"}) || isPrivate(t, book, "mine") != (fails != nil) {
			t.Errorf("%s: %v, gone %v, private %v", name, err, gone, isPrivate(t, book, "mine"))
		}
	}
}

// A device that was private and whose last record stayed (an end that was cut short) has started nothing for whoever waits on it: not when,
// not for how long, not that it was ready.
func TestAWaitOnADeviceThatWasPrivateHearsOfNoSession(t *testing.T) {
	t.Parallel()
	for _, marked := range []bool{true, false} {
		book := private.Open(t.TempDir())
		if _, err := book.Give("mine", testKey, time.Now()); err != nil {
			t.Fatal(err)
		}
		r := newWaitRig(t, map[string]any{"id": "s1", "run": "/state/runs/s1", "device": "mine", "state": "booting", "supervisor_pid": 7,
			"t_up": 900.0, "boot_id": "b", "app": map[string]any{"app_name": "Diary.app"}}, nil, nil)
		r.h.Sleep = func(_ context.Context, d time.Duration) bool { r.clock = r.clock.Add(d); return true }
		if marked {
			if err := privateCall(t, book, "_session", `{"action":"list"}`, "", "", &statusOut{}).MarkPrivateRun("mine", "s1"); err != nil {
				t.Fatal(err)
			}
		}
		if err := book.Drop("mine"); err != nil {
			t.Fatal(err)
		}
		var out statusOut
		c := privateCall(t, book, "wait", `{"cond":["ready"],"timeout":60}`, "mine", "", &out)
		if _, err := r.h.Handle(t.Context(), through(&r.h.Reads, false, c)); err != nil {
			t.Fatal(err)
		}
		if none := strings.Contains(out.String(), "never-started"); none != marked { // unmarked is the control: an ordinary session is waited for
			t.Errorf("its run is a private device's = %v: %.400s", marked, out.String())
		}
	}
}

// The results of `test xctest` lie in a folder of their own among the runs, RUNS/NAME.test: marked before the runner starts.
func TestTheResultsOfATestOnAPrivateDeviceAreItsOwn(t *testing.T) {
	t.Parallel()
	for _, device := range []string{"mine", "yours"} {
		s := newTestStage(t)
		book := private.Open(t.TempDir())
		if _, err := book.Give("mine", testKey, time.Now()); err != nil {
			t.Fatal(err)
		}
		c, _, _ := s.request(t, `{"target":"/p/Demo.xctestrun","name":"suite"}`, nil)
		c.Device = wire.DeviceID(device)
		c.SetKey(book, testKey)
		stranger := privateCall(t, book, "logs", `{}`, "", "", &statusOut{})
		ran := false
		s.runner.run = func(_ ports.RunAs, in *ports.TestIn) (ports.StopAnswer, error) {
			if ran = true; stranger.ReachesRun("suite.test") != (device == "yours") {
				t.Errorf("%s: as the test runs, its results are open = %v", device, device != "yours")
			}
			summaryOf(t, in, passing())
			return ports.StopAnswer{"device": json.RawMessage(`"` + device + `"`), "same_paths": json.RawMessage(`[]`)}, nil
		}
		if _, err := s.handle.Handle(t.Context(), c); err != nil || !ran {
			t.Fatalf("ran %v: %v", ran, err)
		}
		if open := stranger.ReachesRun("suite.test"); open != (device == "yours") || !c.ReachesRun("suite.test") {
			t.Errorf("%s: open to a call without the key = %v, to one with it = %v", device, open, c.ReachesRun("suite.test"))
		}
	}
}

func TestNoPrivateDeviceIsAToolDevice(t *testing.T) {
	t.Parallel()
	book := private.Open(t.TempDir())
	var out statusOut
	h := upOf("r", func() error { t.Error("it was started"); return nil })
	reply, err := h.Handle(t.Context(), privateCall(t, book, "up", `{"target":"Demo","private":"/k","exec_host":true}`, "mine", testKey, &out))
	if err != nil || reply.Code == 0 || !strings.Contains(out.String(), "tool device") || isPrivate(t, book, "mine") {
		t.Fatalf("%+v %v: %s", reply, err, out.String())
	}
}

// What a call reaches when the word is there, is damaged, or cannot be read, and what the device made before it was private.
func TestWhatACallReaches(t *testing.T) {
	t.Parallel()
	book := private.Open(t.TempDir())
	if _, err := book.Give("mine", testKey, time.Date(2026, 12, 3, 12, 0, 0, 0, time.UTC)); err != nil {
		t.Fatal(err)
	}
	stranger, holder := privateCall(t, book, "logs", `{}`, "", "", &statusOut{}), privateCall(t, book, "logs", `{}`, "", testKey, &statusOut{})
	for run, open := range map[string]bool{"agent-20261203T115959-1-mine": true, "agent-20261203T120001-1-mine": false, "agent-20261203T120001-1-yours": true} {
		if stranger.ReachesRun(run) != open || !holder.ReachesRun(run) {
			t.Errorf("%s: without the key %v (want %v), with it %v", run, stranger.ReachesRun(run), open, holder.ReachesRun(run))
		}
	}
}

// The handlers that find a private device by themselves: the line of waiting starts, an app that cannot be removed, the saved data.
func TestNoListOfAHandlerNamesAPrivateDevice(t *testing.T) {
	t.Parallel()
	book := private.Open(t.TempDir())
	if _, err := book.Give("mine", testKey, time.Now()); err != nil {
		t.Fatal(err)
	}
	line := &Line{}
	for _, device := range []string{"mine", "yours"} {
		line.wait(device, &inLine{asked: nowFn(), reason: load.ReasonStarting, why: "starting", pid: 7, ino: 1})
	}
	pid, ino := liveProcess(t)
	reads := savedReads()
	reads.Judge = func() service.Judge { return service.Judge{Runs: func(int, uint64) bool { return true }} }
	reads.Sessions = func(context.Context) (map[string]json.RawMessage, error) {
		doc, _ := json.Marshal(map[string]any{"id": "r1", "state": "ready", "device": "mine", "supervisor_pid": pid, "supervisor_ino": ino, "app": map[string]any{"source": "/apps/Demo.app"}}) //nolint:errchkjson // plain values
		return map[string]json.RawMessage{"mine": doc}, nil
	}
	remove := &Remove{Reads: reads}
	saved := &State{Reads: savedReads(), Saved: &fakeSaved{stores: []appdata.Store{{Key: "mine", Bundle: "com.demo.App", Saved: true}, {Key: "yours", Bundle: "com.demo.App", Saved: true}}}}
	for _, key := range []string{"", testKey} {
		says := map[string]string{}
		c := privateCall(t, book, "device list", `{}`, "", key, &statusOut{})
		c.SetCustody(func(string, string) (string, string, bool) { return "", "", true }, nil, nil, nil)
		rows, _ := json.Marshal(line.rows(c, nowFn(), func(int, uint64) bool { return true })) //nolint:errchkjson // plain values
		says["the line"] = string(rows)
		busy, err := remove.running(t.Context(), c.Reaches, func(string) bool { return true }, "Demo")
		if err != nil || busy == nil {
			t.Fatalf("%v %v", busy, err)
		}
		says["app remove"] = busy.What + " " + busy.Step.Said("").Next
		var out statusOut
		if _, err := saved.list(t.Context(), privateCall(t, book, "state list", `{}`, "", key, &out)); err != nil {
			t.Fatal(err)
		}
		says["state list"] = out.String()
		for name, said := range says {
			if strings.Contains(said, "mine") != (key != "") || name != "app remove" && !strings.Contains(said, "yours") {
				t.Errorf("%s with the key = %v: %s", name, key != "", said)
			}
		}
	}
}

// A down of a private device starts no standby in its place: it would be nobody's, on a private name.
func TestADownOfAPrivateDeviceRefillsNothing(t *testing.T) {
	t.Parallel()
	for _, device := range []string{"mine", "yours"} {
		h := newDown(t, map[string]string{device: strings.ReplaceAll(liveDoc, "d1", device)})
		book := private.Open(t.TempDir())
		if _, err := book.Give("mine", testKey, time.Now()); err != nil {
			t.Fatal(err)
		}
		h.keyed = func(c *service.Request) { c.SetKey(book, testKey) }
		h.call(member, device, `{}`)
		if len(h.words) == 0 || h.words[0].NoRefill != (device == "mine") {
			t.Errorf("%s: %+v", device, h.words)
		}
	}
}

func TestNoNameTheRuntimeGivesIsAPrivateDevices(t *testing.T) {
	t.Parallel()
	for _, name := range []string{"d1", "t1", "t16", "auto", "default", "solo", "", "a-abc", "mine-p1", "bgcache", "bgls"} {
		c := privateCall(t, private.Open(t.TempDir()), "up", wordArgs, name, testKey, &statusOut{})
		if done, f := c.MakesPrivate(name, time.Now()); f == nil || done != nil {
			t.Errorf("%q became private: a later call would be handed it", name)
		}
	}
}

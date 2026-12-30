package lifecycleverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"maps"
	"os"
	"reflect"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/nextstep"
	"frostline/domain/status"
	"frostline/internal/events"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
)

func TestPollVerdictIsUpPollVerdict(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct {
		doc     map[string]any
		want    string
		running bool
	}{
		"booting and running":      {map[string]any{"id": "s", "state": "booting"}, "wait", true},
		"ready":                    {map[string]any{"id": "s", "state": "ready"}, "stop", true},
		"failed":                   {map[string]any{"id": "s", "state": "failed"}, "stop", true},
		"supervisor gone":          {map[string]any{"id": "s", "state": "booting"}, "stop", false},
		"gone but ready":           {map[string]any{"id": "s", "state": "ready"}, "stop", false},
		"another session's record": {map[string]any{"id": "other", "state": "ready"}, "foreign_reads", true},
		"standby with its record":  {map[string]any{"id": "s", "state": "standby", "standby": map[string]any{"idle_s": 1}}, "stop", true},
		"standby with no record":   {map[string]any{"id": "s", "state": "standby"}, "wait", true},
		"no record, running":       {map[string]any{}, "wait", true},
	} {
		if got := pollVerdict(tc.doc, "s", tc.running); got != tc.want {
			t.Errorf("%s: %s, want %s", name, got, tc.want)
		}
	}
}

func TestForceIsTheOwnerGatesUnlessClearStateTakesIt(t *testing.T) {
	t.Parallel()
	yes, demo := true, "Demo"
	alone := &schema.UpArgs{Force: &yes, Target: &demo}
	if spec := bootSpec(alone); spec.Force != nil {
		t.Fatalf("a --force with nothing to force reached the launch's own words: %v", *spec.Force)
	}
	keychain := &schema.UpArgs{Force: &yes, ClearState: &yes, Target: &demo}
	if spec := bootSpec(keychain); spec.Force == nil || !*spec.Force {
		t.Fatal("the keychain's own --force was lost")
	}
	if spec := relaunchSpec(&schema.RelaunchArgs{ClearState: &yes}); spec.ClearState == nil || !*spec.ClearState {
		t.Fatal("relaunch --clear-state was lost")
	}
}

func TestEveryLaunchClassHasAnExitAndOnlyTheStepsAreInternal(t *testing.T) {
	t.Parallel()
	for class, want := range map[string]int{"usage": 2, "permission": 2, "busy": 4, "timeout": 5, "not-found": 7, "launch-failed": 8, "stage": 125, "weird": 1} {
		if got := service.ExitFor(service.Class(class)); got != want {
			t.Errorf("%s exits %d, want %d", class, got, want)
		}
	}
	for _, v := range []string{"_runtime"} {
		if !authz.InternalStep(v) {
			t.Errorf("%s is reachable by a caller", v)
		}
	}
	if authz.InternalStep("up") || authz.InternalStep("relaunch") || authz.InternalStep("add") || !authz.InternalStep("_warm-app") {
		t.Error("InternalStep names more than the steps of the core's own verbs")
	}
}

func TestUpAndRelaunchShareTheirDevice(t *testing.T) {
	t.Parallel()
	for _, n := range []service.Native{(&Up{}).Native(), (&Relaunch{}).Native()} {
		if !n.Concurrent {
			t.Errorf("%s: concurrent %t", n.Name, n.Concurrent)
		}
	}
}

// launcherStub is a runtime whose launch answers what the test says (the rest of ports.Runtime is the fake's).
type launcherStub struct {
	*fake.Runtime
	err       error
	finish    ports.Report
	transient map[string]int
	started   ports.Launch
	running   bool
}

func (l *launcherStub) Boot(context.Context, ports.RunAs, *ports.BootSpec) (ports.Launch, error) {
	return l.started, l.err
}
func (l *launcherStub) Settle(_ context.Context, _ ports.RunAs, _ *ports.BootSpec, _ *ports.Launch, seen ports.Observed) (ports.Report, error) {
	l.running, l.transient = seen.Running, seen.Transient
	return l.finish, nil
}

func TestARefusedLaunchAnswersOneJSONObjectWithItsClassExit(t *testing.T) {
	t.Parallel()
	var out, errOut strings.Builder
	h := &Up{Runtime: &launcherStub{Runtime: &fake.Runtime{}, err: stepErr("busy", "Demo is already running on this device.", nil)}}
	c := &service.Request{Output: wire.OutputJSON, Stdout: &out, Stderr: &errOut, Args: upArgs(t)}
	reply, err := h.Handle(t.Context(), c)
	if err != nil || reply.Code != 4 {
		t.Fatalf("reply %+v, %v", reply, err)
	}
	var obj map[string]any
	if json.Unmarshal([]byte(out.String()), &obj) != nil || obj["error"] != "busy" || obj["cmd"] != "up" || obj["ok"] != false || obj["next"] == "" {
		t.Fatalf("answer %q", out.String())
	}
}

func TestAnEarlyReplyIsTheAnswerAndNothingWaits(t *testing.T) {
	t.Parallel()
	var out strings.Builder
	reply := ports.Report{"ok": json.RawMessage(`true`), "already": json.RawMessage(`true`), "state": json.RawMessage(`"ready"`)}
	h := &Up{Runtime: &launcherStub{Runtime: &fake.Runtime{}, started: ports.Launch{Done: reply}}}
	c := &service.Request{Output: wire.OutputJSON, Stdout: &out, Stderr: &strings.Builder{}, Args: upArgs(t)}
	if r, err := h.Handle(t.Context(), c); err != nil || r.Code != 0 || !strings.Contains(out.String(), `"already":true`) {
		t.Fatalf("%+v %v %q", r, err, out.String())
	}
}

func TestUpLinesSayTheLifeOfASlowedClock(t *testing.T) {
	t.Parallel()
	o := map[string]any{"app": map[string]any{"display": "Settings"}, "boot": map[string]any{"first_frame": 5.0},
		"lifetime": map[string]any{"time_scale": 6.0, "host_minutes": 240.0, "app_minutes": 40.0}}
	text := strings.Join(upLines(status.UnicodeMarks, o, wire.OriginCLI, 0), "\n")
	if !strings.Contains(text, "Lives       240 host min = 40 app min at --time-scale 6") || !strings.Contains(text, "Settings is on screen") {
		t.Fatal(text)
	}
	o["lifetime"] = map[string]any{"time_scale": 1.0}
	if strings.Contains(strings.Join(upLines(status.UnicodeMarks, o, wire.OriginCLI, 0), "\n"), "Lives") {
		t.Fatal("a plain clock has no Lives line")
	}
}

func TestTheWaitEndsAtItsDeadlineWhenNothingChanges(t *testing.T) {
	t.Parallel()
	h := &Up{Sessions: emptySessions{}}
	h.Now = time.Now
	h.Judge = func() service.Judge { return service.Judge{Now: time.Now()} }
	started := time.Now()
	running, _ := h.follow(t.Context(), "d", &ports.Launch{Session: "s", WaitS: 0.3}, nil)
	if running || time.Since(started) > 5*time.Second {
		t.Fatalf("running %t after %s", running, time.Since(started))
	}
}

type emptySessions struct{ DownSessions }

func (emptySessions) Get(context.Context, string) ([]byte, bool, error) { return nil, false, nil }

func (emptySessions) Changed(string) <-chan struct{} { return nil }

func upArgs(t *testing.T) service.Args {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.NativeDecoders(&cat)["up"](json.RawMessage(`{"target":"Demo"}`))
	if err != nil {
		t.Fatal(err)
	}
	return args
}

func TestLaunchSecretsRevalidatesTheValues(t *testing.T) {
	t.Parallel()
	if _, err := launchSecrets(map[string]string{"key": "invalid\x00value"}); err == nil {
		t.Fatal("the launch accepts a NUL value")
	}
	if in, err := launchSecrets(nil); in != nil || err != nil {
		t.Fatalf("no secrets must be none: %v %v", in, err)
	}
}

// lab 5 r19: the human text of a refused launch dropped the error's own why ("One app runs per device ..."), the other ways out
// and the log that stock's failure() printed.
func TestALaunchRefusalSaysWhyTheOtherWaysOutAndTheLog(t *testing.T) {
	t.Parallel()
	m := status.UnicodeMarks
	busy := cliFail("busy", "Demo is already running on device a1.", map[string]any{
		"why": "One app runs per device (or in the solo session) at a time.", "next_options": []string{"frostline down", "frostline --device d2 up Demo"},
		"log": "/var/lib/frostline/runs/r1/launch.log", "next": nextstep.Frostline("down").Hint("one of them has to end")})
	want := []string{m.Fail + " Demo is already running on device a1.", "  One app runs per device (or in the solo session) at a time.", "  Next:  frostline down",
		"  Or:    frostline --device d2 up Demo", "  Hint:  one of them has to end", "  Log:   /var/lib/frostline/runs/r1/launch.log"}
	if got := launchFailureLines(m, busy); !slices.Equal(got, want) {
		t.Fatalf("got %q\nwant %q", got, want)
	}
	if got := launchFailureLines(m, cliFail("busy", "Another launch.", nil)); len(got) != 2 || got[1] != "  Another launch is using this box or device." {
		t.Fatalf("a class's own why: %q", got)
	}
	if got := launchFailureLines(m, cliFail("launch-failed", "app exited", nil)); len(got) != 1 {
		t.Fatalf("a class with no why says none: %q", got)
	}
	if got := launchFailureLines(m, cliFail("busy", "Another launch is using this box or device", nil)); len(got) != 1 {
		t.Fatalf("a why the message already says is not said twice: %q", got)
	}
}

// next_options is 0.2.0's name for `or`, beside it for one release (frostline_errors.settled): a program gets both lists of the runtime's
// refusal as they are, and a reader sees each way once.
func TestARefusalKeepsTheOlderFieldOfTheOtherWays(t *testing.T) {
	t.Parallel()
	ways := []string{"frostline --device d1 wait --for cache-ready", "frostline device list"}
	fields := map[string]json.RawMessage{"next": mustRaw(ways[0]), "or": mustRaw(ways[1:]), "next_options": mustRaw(ways)}
	answer := ports.Report{"ok": mustRaw(false), "error": mustRaw("launch-failed"), "message": mustRaw("home not ready within 60 s")}
	maps.Copy(answer, fields)
	for name, runtime := range map[string]ports.Booter{
		"a start that is refused": &fake.Runtime{BootFn: func(ports.RunAs, *ports.BootSpec) (ports.Launch, error) {
			return ports.Launch{}, &ports.StopFailure{Class: "full", Message: "the box is full: no memory", Fields: fields}
		}},
		"a start that fails": &launcherStub{Runtime: &fake.Runtime{}, started: ports.Launch{Done: answer}},
	} {
		var out, text strings.Builder
		h := &Up{Runtime: runtime}
		for output, to := range map[wire.OutputMode]*strings.Builder{wire.OutputJSON: &out, wire.OutputHuman: &text} {
			c := &service.Request{Output: output, Stdout: to, Stderr: to, Args: upArgs(t), Device: "d1"}
			if r, err := h.Handle(t.Context(), c); err != nil || r.Code == 0 {
				t.Fatalf("%s: %+v %v", name, r, err)
			}
		}
		if strings.Count(text.String(), "wait --for cache-ready") != 1 || strings.Count(text.String(), "Or:    frostline device list\n") != 1 {
			t.Errorf("%s: a reader sees %q", name, text.String())
		}
		var said struct {
			Next    string   `json:"next"`
			Or      []string `json:"or"`
			Options []string `json:"next_options"`
		}
		if err := json.Unmarshal([]byte(out.String()), &said); err != nil || !slices.Equal(said.Options, ways) || !slices.Equal(append([]string{said.Next}, said.Or...), ways) {
			t.Errorf("%s: %v: %s", name, err, out.String())
		}
	}
}

// lab 5 r19: the Go `up` waited in silence (stock drew a spinner on a terminal and said where it was every 10 s off one).
func TestProgressDrawsOneLineOnATerminalAndSpeaksRarelyOffOne(t *testing.T) {
	t.Parallel()
	t0 := time.Unix(1_800_000_000, 0)
	var tty strings.Builder
	p := newLaunchProgress(&tty, true, "Demo", t0)
	p.look(t0.Add(2*time.Second), "booting", "")
	p.look(t0.Add(3*time.Second), "launching", "")
	p.done()
	want := "\r\x1b[K  ⠙ Launching Demo  Preparing the device · 2 s\r\x1b[K  ⠹ Launching Demo  Starting iOS · 3 s\r\x1b[K"
	if tty.String() != want {
		t.Fatalf("terminal: %q\nwant %q", tty.String(), want)
	}
	var plain strings.Builder
	q := newLaunchProgress(&plain, false, "Demo", t0)
	for _, sec := range []int{1, 14, 15, 20, 24, 25, 40} {
		q.look(t0.Add(time.Duration(sec)*time.Second), "launching", "")
	}
	q.look(t0.Add(65*time.Second), "", "")
	q.done()
	if want := "frostline up: starting iOS, 15 s so far\nfrostline up: starting iOS, 25 s so far\nfrostline up: starting iOS, 40 s so far\nfrostline up: checking the install, 1m 05s so far\n"; plain.String() != want {
		t.Fatalf("not a terminal: %q\nwant %q", plain.String(), want)
	}
	var none *launchProgress
	none.look(t0, "booting", "") // a call with nowhere to say it
	none.done()
	plain.Reset()
	q.turn(t0.Add(time.Minute), 48*time.Second) // it stood in line until now
	q.look(t0.Add(61*time.Second), "launching", "")
	q.look(t0.Add(75*time.Second), "launching", "")
	if got := plain.String(); !strings.Contains(got, "after 48 s in line; it starts") || !strings.Contains(got, ", 15 s so far") || strings.Count(got, "\n") != 2 {
		t.Errorf("after a wait in line: %q", got)
	}
	if newLaunchProgress(nil, true, "Demo", t0) != nil {
		t.Fatal("no stderr, no progress")
	}
}

// bootSpec copies the catalog's arguments by hand: a flag the catalog gains must reach the runtime, so the two field sets are held
// equal here (what the spec adds is the launch's own: AppPath and Secrets; what it leaves is the secrets path, which is a Secrets map).
func TestTheRuntimesSpecsCarryEveryArgumentOfTheCatalog(t *testing.T) {
	t.Parallel()
	tags := func(v any, skip ...string) map[string]bool {
		out := map[string]bool{}
		rt := reflect.TypeOf(v)
		for i := range rt.NumField() {
			if name, _, _ := strings.Cut(rt.Field(i).Tag.Get("json"), ","); name != "" && !slices.Contains(skip, name) {
				out[name] = true
			}
		}
		return out
	}
	for _, tc := range []struct {
		catalog, spec any
		catalogSkip   []string
		specSkip      []string
	}{
		// launch, recipe_read_only, stands_in and started_by: the core's own (#2089, SEC-2758 O4); requires: the core checks it before the launch (requires.go);
		// "-": Say, which no request carries; state and paused: up --state is the core's (upstate.go), never the runtime's launch;
		// private: the word of a private device is the core's alone, and the runtime is never told of it (privatedevice.go);
		// sleep_idle: the core lets the device sleep, on a record the launch made (sleepidle.go)
		{schema.UpArgs{}, ports.BootSpec{}, []string{"secrets", "requires", "state", "paused", "private", "sleep_idle"}, []string{"app_path", "app_build", "app_copy", "app_receipt", "secrets", "launch", "recipe_read_only", "stands_in", "started_by", "-"}},
		{schema.RelaunchArgs{}, ports.RelaunchSpec{}, nil, []string{"app_path", "app_build"}},
	} {
		want, got := tags(tc.catalog, tc.catalogSkip...), tags(tc.spec, tc.specSkip...)
		if !reflect.DeepEqual(want, got) {
			t.Errorf("%T and %T differ: catalog %v, spec %v", tc.catalog, tc.spec, want, got)
		}
	}
}

// changingSessions is a record that is written while the wait runs, and says so, as the core's store does.
type changingSessions struct {
	DownSessions
	changed chan struct{}
	doc     string
	mu      sync.Mutex
	reads   int
}

func (c *changingSessions) Get(context.Context, string) ([]byte, bool, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.reads++
	return []byte(c.doc), c.doc != "", nil
}

func (c *changingSessions) Changed(string) <-chan struct{} {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.changed
}

func (c *changingSessions) write(doc string) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.doc = doc
	close(c.changed)
	c.changed = make(chan struct{})
}

// The wait ends when the record says ready, not at the next look: the safety bound is two seconds and the record changes at 40 ms,
// so only the record's own change can end it in time; and it looks again only for that change, not every quarter second.
func TestTheWaitEndsWhenTheRecordSaysReadyAndNotLater(t *testing.T) {
	t.Parallel()
	tUp := float64(time.Now().UnixNano()) / 1e9 // a launch with no supervisor yet is alive for a while: the wait follows it
	ino, ok := events.Inode(os.Getpid())        // the test process stands in for the supervisor
	if !ok {
		t.Fatal("no pidfs inode for the test process")
	}
	sessions := &changingSessions{doc: fmt.Sprintf(`{"id":"s","state":"launching","t_up":%f,"supervisor_pid":%d,"supervisor_ino":%d}`, tUp, os.Getpid(), ino), changed: make(chan struct{})}
	h := &Up{Sessions: sessions}
	h.Now = time.Now
	h.Judge = func() service.Judge { return service.Judge{Now: time.Now()} }
	// began is taken before the writer starts, and the writer stamps the moment just before its write: the wait must end after
	// that stamp. The old check measured from a began taken after the writer's 40 ms had started, so a test goroutine preempted
	// between the two read a correct wait as early ("34.8 ms < 40 ms", a 12-10 gate run under -race).
	began := time.Now()
	wrote := make(chan time.Time, 1)
	go func() {
		time.Sleep(40 * time.Millisecond)
		wrote <- time.Now()
		sessions.write(fmt.Sprintf(`{"id":"s","state":"ready","t_up":%f,"supervisor_pid":%d,"supervisor_ino":%d}`, tUp, os.Getpid(), ino))
	}()
	h.follow(t.Context(), "d", &ports.Launch{Session: "s", WaitS: 30}, nil)
	ended := time.Now()
	ready := <-wrote
	sessions.mu.Lock()
	reads := sessions.reads
	sessions.mu.Unlock()
	if ended.Before(ready) {
		t.Fatalf("the wait ended %v before the record said ready", ready.Sub(ended))
	}
	if took := ended.Sub(began); took > 800*time.Millisecond {
		t.Fatalf("the wait took %v: the record said ready at %v", took, ready.Sub(began))
	}
	if reads > 4 {
		t.Fatalf("the record was read %d times: a wait on events reads when something changed", reads)
	}
}

type afterUps struct{ as []ports.RunAs }

func (a *afterUps) AfterUp(_ context.Context, as ports.RunAs) { a.as = append(a.as, as) }

func TestALaunchThatAnsweredOkStartsWhatFollowsItAndARefusalStartsNothing(t *testing.T) {
	t.Parallel()
	// go-port-lifecycle round 10: the records' retention pass is the core's to start after a launch's answer, never the launch's
	reply := ports.Report{"ok": json.RawMessage(`true`), "state": json.RawMessage(`"ready"`), "session": json.RawMessage(`"s1"`),
		"device": json.RawMessage(`"d1"`)}
	after := &afterUps{}
	h := &Up{Sessions: emptySessions{}, After: after, Runtime: &launcherStub{Runtime: &fake.Runtime{}, started: ports.Launch{Done: reply}}}
	c := &service.Request{Output: wire.OutputJSON, Stdout: &strings.Builder{}, Stderr: &strings.Builder{}, Args: upArgs(t),
		Env: map[string]string{"HOME": "/home/u"}}
	if r, err := h.Handle(t.Context(), c); err != nil || r.Code != 0 {
		t.Fatalf("%+v %v", r, err)
	}
	if len(after.as) != 1 || after.as[0].Env["HOME"] != "/home/u" {
		t.Fatalf("after an ok launch: %+v", after.as)
	}
	tUp := float64(time.Now().UnixNano()) / 1e9 // the launch the core follows to its record's ready, then settles
	sessions := &changingSessions{doc: fmt.Sprintf(`{"id":"s","state":"ready","t_up":%f,"supervisor_pid":%d,"supervisor_t":%f}`, tUp, os.Getpid(), tUp),
		changed: make(chan struct{})}
	followed := &afterUps{}
	h = &Up{Sessions: sessions, After: followed, Runtime: &launcherStub{Runtime: &fake.Runtime{}, started: ports.Launch{Session: "s", WaitS: 5}, finish: reply}}
	h.Now = time.Now
	h.Judge = func() service.Judge {
		return service.Judge{Runs: func(pid int, _ uint64) bool { return pid == os.Getpid() }, Now: time.Now()}
	}
	c = &service.Request{Output: wire.OutputJSON, Stdout: &strings.Builder{}, Stderr: &strings.Builder{}, Args: upArgs(t), Env: c.Env}
	if r, err := h.Handle(t.Context(), c); err != nil || r.Code != 0 {
		t.Fatalf("%+v %v", r, err)
	}
	if len(followed.as) != 1 {
		t.Fatalf("after a followed launch: %+v", followed.as)
	}
	refused := &afterUps{}
	h = &Up{After: refused, Runtime: &launcherStub{Runtime: &fake.Runtime{}, err: stepErr("busy", "Demo is already running on this device.", nil)}}
	c = &service.Request{Output: wire.OutputJSON, Stdout: &strings.Builder{}, Stderr: &strings.Builder{}, Args: upArgs(t)}
	if r, err := h.Handle(t.Context(), c); err != nil || r.Code != 4 {
		t.Fatalf("%+v %v", r, err)
	}
	if len(refused.as) != 0 {
		t.Fatalf("a refused launch started %+v", refused.as)
	}
}

// dogfood 12-14: the first launch on a fresh box spent 105 s at "Starting iOS" with nothing said; an uncached launch says why.
func TestProgressSaysAnUncachedLaunchIsSlow(t *testing.T) {
	t.Parallel()
	t0 := time.Unix(1_800_000_000, 0)
	var tty strings.Builder
	p := newLaunchProgress(&tty, true, "settings", t0)
	if p == nil {
		t.Fatal("no progress for a terminal")
	}
	p.uncached = true
	p.look(t0.Add(40*time.Second), "launching", "")
	if want := "Launching settings  Starting iOS without the shared cache (slower; often 2 min on a first launch) · 40 s"; !strings.Contains(tty.String(), want) {
		t.Fatalf("terminal: %q\nwant it to hold %q", tty.String(), want)
	}
	var plain strings.Builder
	q := newLaunchProgress(&plain, false, "settings", t0)
	if q == nil {
		t.Fatal("no progress off a terminal")
	}
	q.uncached = true
	q.look(t0.Add(20*time.Second), "launching", "")
	if want := "frostline up: starting iOS without the shared cache (slower; often 2 min on a first launch), 20 s so far\n"; plain.String() != want {
		t.Fatalf("not a terminal: %q\nwant %q", plain.String(), want)
	}
}

// An up that waits in line shows that it lives: at a terminal its line counts the seconds, elsewhere a line comes every ten seconds. The
// sentence alone stood unchanged for ten minutes. When its turn comes, or the runtime says something, the count ends.
func TestAnUpInLineShowsThatItLives(t *testing.T) {
	t.Parallel()
	t0 := time.Unix(1_700_000_000, 0)
	var tty, plain strings.Builder
	p, q := newLaunchProgress(&tty, true, "Demo", t0), newLaunchProgress(&plain, false, "Demo", t0)
	if p == nil || q == nil {
		t.Fatal("no progress")
	}
	for _, x := range []*launchProgress{p, q} {
		x.waits(t0, "frostline up: waits in line")
		for s := range 31 {
			x.stepLook(t0.Add(time.Duration(s) * time.Second))
		}
		x.turn(t0.Add(31*time.Second), 31*time.Second)
	}
	if said := tty.String(); !strings.Contains(said, "Waiting in line for the machine · 7") || !strings.Contains(said, "Waiting in line for the machine · 30") {
		t.Errorf("at a terminal: %q", said)
	}
	want := "frostline up: waits in line\n"
	for _, s := range []string{"15", "25"} {
		want += "frostline up: waiting in line for the machine, " + s + " s so far\n"
	}
	want += "frostline up: the machine is free after 31 s in line; it starts\n"
	if plain.String() != want {
		t.Errorf("elsewhere:\n%s\nwant\n%s", plain.String(), want)
	}
	before := tty.Len()
	p.stepLook(t0.Add(40 * time.Second))
	if tty.Len() != before {
		t.Errorf("it goes on counting after its turn: %q", tty.String()[before:])
	}
}

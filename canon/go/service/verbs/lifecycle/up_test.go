package lifecycleverbs

import (
	"context"
	"encoding/json"
	"reflect"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/status"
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
	owner := &schema.UpArgs{Force: &yes, Target: &demo}
	if spec := bootSpec(owner, nil); spec.Force != nil {
		t.Fatalf("the owner gate's --force reached the launch's own words: %v", *spec.Force)
	}
	keychain := &schema.UpArgs{Force: &yes, ClearState: &yes, Target: &demo}
	if spec := bootSpec(keychain, nil); spec.Force == nil || !*spec.Force {
		t.Fatal("the keychain's own --force was lost")
	}
	if spec := relaunchSpec(&schema.RelaunchArgs{Force: &yes}); spec.Force != nil {
		t.Fatal("a relaunch's owner gate reached its words")
	}
}

func TestEveryLaunchClassHasAnExitAndOnlyTheStepsAreInternal(t *testing.T) {
	t.Parallel()
	for class, want := range map[string]int{"usage": 2, "permission": 2, "busy": 4, "timeout": 5, "not-found": 7, "launch-failed": 8, "stage": 125, "weird": 1} {
		if got, _ := launchExit(class); got != want {
			t.Errorf("%s exits %d, want %d", class, got, want)
		}
	}
	for _, v := range []string{"_runtime"} {
		if !authz.InternalStep(v) {
			t.Errorf("%s is reachable by a caller", v)
		}
		if d := authz.Hidden(authz.Caller{Account: "alice", Team: true}, v, nil); d == nil {
			t.Errorf("a member may call %s", v)
		}
	}
	if authz.InternalStep("up") || authz.InternalStep("relaunch") || authz.InternalStep("add") || !authz.InternalStep("_warm-app") {
		t.Error("InternalStep names more than the steps of the core's own verbs")
	}
}

func TestUpAndRelaunchAreLateWriteNativesThatShareTheirDevice(t *testing.T) {
	t.Parallel()
	for _, n := range []service.Native{(&Up{}).Native(), (&Relaunch{}).Native()} {
		if n.Gate != service.LateWrite || !n.Concurrent {
			t.Errorf("%s: gate %s concurrent %t", n.Name, n.Gate, n.Concurrent)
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
	h := &Up{Runtime: &launcherStub{Runtime: &fake.Runtime{}, err: stopFailure("busy", "Demo is already running on this device.", nil)}}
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
	text := strings.Join(upLines(status.UnicodeMarks, o), "\n")
	if !strings.Contains(text, "Lives       240 host min = 40 app min at --time-scale 6") || !strings.Contains(text, "Settings is on screen") {
		t.Fatal(text)
	}
	o["lifetime"] = map[string]any{"time_scale": 1.0}
	if strings.Contains(strings.Join(upLines(status.UnicodeMarks, o), "\n"), "Lives") {
		t.Fatal("a plain clock has no Lives line")
	}
}

func TestTheWaitEndsAtItsDeadlineWhenNothingChanges(t *testing.T) {
	t.Parallel()
	h := &Up{Sessions: emptySessions{}}
	h.Now = time.Now
	h.Judge = func() service.Judge { return service.Judge{Procfs: "/proc", Now: time.Now()} }
	started := time.Now()
	running, _ := h.wait(t.Context(), "d", &ports.Launch{Session: "s", WaitS: 0.3}, nil)
	if running || time.Since(started) > 5*time.Second {
		t.Fatalf("running %t after %s", running, time.Since(started))
	}
}

type emptySessions struct{ DownSessions }

func (emptySessions) Get(context.Context, string) ([]byte, bool, error) { return nil, false, nil }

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
	busy := stopFailure("busy", "Demo is already running on device a1.", map[string]any{
		"why": "One app runs per device (or in the solo session) at a time.", "next_options": []string{"frostline down", "frostline --device d2 up Demo"},
		"log": "/var/lib/frostline/runs/r1/launch.log"})
	want := []string{m.Fail + " Demo is already running on device a1.", "  One app runs per device (or in the solo session) at a time.", "  Next:  frostline down",
		"  Or:    frostline --device d2 up Demo", "  Log:   /var/lib/frostline/runs/r1/launch.log"}
	if got := launchFailureLines(m, busy, "frostline down"); !slices.Equal(got, want) {
		t.Fatalf("got %q\nwant %q", got, want)
	}
	if got := launchFailureLines(m, stopFailure("busy", "Another launch.", nil), "frostline devices"); len(got) != 3 || got[1] != "  Another launch is using this box or device." {
		t.Fatalf("a class's own why: %q", got)
	}
	if got := launchFailureLines(m, stopFailure("launch-failed", "app exited", nil), "frostline doctor --last"); len(got) != 2 {
		t.Fatalf("a class with no why says none: %q", got)
	}
	if got := launchFailureLines(m, stopFailure("busy", "Another launch is using this box or device", nil), "x"); len(got) != 2 {
		t.Fatalf("a why the message already says is not said twice: %q", got)
	}
}

// lab 5 r19: the Go `up` waited in silence (stock drew a spinner on a terminal and said where it was every 10 s off one).
func TestProgressDrawsOneLineOnATerminalAndSpeaksRarelyOffOne(t *testing.T) {
	t.Parallel()
	t0 := time.Unix(1_800_000_000, 0)
	var tty strings.Builder
	p := newLaunchProgress(&tty, true, "Demo", t0)
	p.look(t0.Add(2*time.Second), "booting")
	p.look(t0.Add(3*time.Second), "launching")
	p.done()
	want := "\r\x1b[K  ⠙ Launching Demo  Preparing the runtime · 2 s\r\x1b[K  ⠹ Launching Demo  Starting iOS · 3 s\r\x1b[K"
	if tty.String() != want {
		t.Fatalf("terminal: %q\nwant %q", tty.String(), want)
	}
	var plain strings.Builder
	q := newLaunchProgress(&plain, false, "Demo", t0)
	for _, sec := range []int{1, 14, 15, 20, 24, 25, 40} {
		q.look(t0.Add(time.Duration(sec)*time.Second), "launching")
	}
	q.done()
	if want := "frostline up: starting ios, 15 s so far\nfrostline up: starting ios, 25 s so far\nfrostline up: starting ios, 40 s so far\n"; plain.String() != want {
		t.Fatalf("not a terminal: %q\nwant %q", plain.String(), want)
	}
	var none *launchProgress
	none.look(t0, "booting") // a call with nowhere to say it
	none.done()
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
		{schema.UpArgs{}, ports.BootSpec{}, []string{"secrets"}, []string{"app_path", "secrets"}},
		{schema.RelaunchArgs{}, ports.RelaunchSpec{}, nil, []string{"app_path"}},
	} {
		want, got := tags(tc.catalog, tc.catalogSkip...), tags(tc.spec, tc.specSkip...)
		if !reflect.DeepEqual(want, got) {
			t.Errorf("%T and %T differ: catalog %v, spec %v", tc.catalog, tc.spec, want, got)
		}
	}
}
